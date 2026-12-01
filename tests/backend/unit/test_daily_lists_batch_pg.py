"""Exercise the daily list outbox, shared egress and acceptance on isolated PostgreSQL."""

# ruff: noqa: S101, ANN401, PT018
from __future__ import annotations

import ast
import datetime as dt
import multiprocessing
import os
import uuid
from argparse import Namespace
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Engine, create_engine, func, insert, select, update
from sqlalchemy.engine import URL, make_url

from app.config import load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    master_runs,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.users import users
from app.db.tables.vendor import master_vendor_batches as batches
from app.db.tables.vendor import master_vendor_list_rows as rows
from app.ingest import daily_lists, runtime
from app.ingest.bucket import TokenBucket
from app.ingest.core import IngestCore
from app.master import daily_delivery as daily
from app.master.mairui_snapshot import (
    DATASETS,
    DailyNames,
    apply_delivery,
    latest_visible_flags,
    read_flags,
)
from app.master.sync import BEIJING
from app.schemas.enums import DataLicenceTier
from app.strategy.horizon import inputs as horizon_inputs

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2030, 4, 9)
AT = dt.datetime.combine(DAY, dt.time(18, 5), BEIJING)
PREVIOUS = DAY - dt.timedelta(days=1)
FOLLOWING = DAY + dt.timedelta(days=1)
CODES = ("699991.SH", "889992.BJ", "689993.SH")
POSITIONS = tuple(zip(daily.LISTS, CODES, strict=True))
VALUE = "fixture-only-list-value"


def _isolated_db() -> URL:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("Isolated AIA_TEST_DATABASE_URL required for the lists batch suite")
    url = make_url(preset).set(drivername="postgresql+psycopg")
    assert url.host in {"127.0.0.1", "localhost", "::1"} and not url.query
    assert url.database and ("test" in url.database or url.database == "gapfill_base")
    return url


def _admin(url: URL) -> Any:
    raw = url.set(drivername="postgresql", database="postgres")
    return psycopg.connect(raw.render_as_string(hide_password=False), autocommit=True)


@pytest.fixture(scope="module")
def migrated_database() -> Iterator[URL]:
    url = _isolated_db()
    name = "gapfill_lists_test_" + uuid.uuid4().hex
    with _admin(url) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            scoped = url.set(database=name)
            config = Config()
            config.set_main_option("script_location", str(ROOT / "src/backend/migrations"))
            config.cmd_opts = Namespace(x=["url=" + scoped.render_as_string(hide_password=False)])
            command.upgrade(config, "head")
            admin.execute(
                sql.SQL("ALTER DATABASE {} WITH ALLOW_CONNECTIONS false").format(
                    sql.Identifier(name)
                )
            )
            # The test owns this database, including its background sessions.
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s", (name,)
            )
            yield scoped
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def engine(migrated_database: URL) -> Iterator[Engine]:
    name = "gapfill_lists_test_" + uuid.uuid4().hex
    with _admin(migrated_database) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(name), sql.Identifier(migrated_database.database or "")
            )
        )
        target = create_engine(migrated_database.set(database=name), hide_parameters=True)
        try:
            yield target
        finally:
            target.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


class Queue:
    def __init__(self) -> None:
        self.messages: list[tuple[bytes, dict[bytes, bytes]]] = []
        self.worker: list[str] = []
        self.sequence = 0

    def xadd(self, stream: str, payload: dict[str, str]) -> None:
        assert stream == daily.STREAM
        self.sequence += 1
        self.messages.append(
            (str(self.sequence).encode(), {k.encode(): v.encode() for k, v in payload.items()})
        )

    def lpush(self, key: str, value: str) -> None:
        assert key == "jobs:worker"
        self.worker.append(value)

    def xgroup_create(self, *_args: object, **_kwargs: object) -> None:
        pass

    def xautoclaim(self, *_args: object, **_kwargs: object) -> tuple[None, list[object]]:
        return None, []

    def xreadgroup(self, *_args: object, **_kwargs: object) -> list[Any]:
        return [(daily.STREAM, self.messages[:1])]

    def xack(self, stream: str, group: str, mid: bytes) -> None:
        assert stream == daily.STREAM and group == daily_lists.GROUP
        assert self.messages.pop(0)[0] == mid


class World:
    def __init__(self, engine: Engine, tmp_path: Path) -> None:
        self.engine = engine
        self.root = tmp_path
        self.clock = AT
        self.config = BusinessConfig.model_validate(load_yaml_dir(ROOT / "config"))
        self.queue = Queue()
        self.grant = daily.Grant(
            uuid.uuid4(),
            uuid.uuid4(),
            uuid.uuid4(),
            AT - dt.timedelta(days=1),
            AT + dt.timedelta(days=1),
            "fictional-approval",
            daily.DailyQuota(DAY, 3, 3, "synthetic-n0"),
        )
        self.core = IngestCore(self.config.ingest.licences, engine=engine)
        self.wire: list[str] = []
        self.pacing: list[float] = []
        with engine.begin() as conn:
            conn.execute(
                insert(trading_calendar),
                [{"date": day, "is_open": True} for day in (PREVIOUS, DAY, FOLLOWING)],
            )
            conn.execute(
                insert(users).values(
                    id=self.grant.user_id,
                    username="list_fixture",
                    role="user",
                    status="approved",
                    password_hash=uuid.uuid4().hex,
                )
            )
            conn.execute(
                insert(user_data_licences).values(
                    id=self.grant.licence_id,
                    user_id=self.grant.user_id,
                    ciphertext=b"synthetic",
                    licence_hmac=b"synthetic",
                    seal_key_version=1,
                    tier="free",
                    status="active",
                )
            )
            conn.execute(
                insert(securities),
                [
                    {
                        "code": code,
                        "name": "合成证券",
                        "exchange": code[-2:],
                        "board": "bse" if code.endswith("BJ") else "main",
                        "type": "stock",
                        "listing_status": "listed",
                    }
                    for code in CODES
                ],
            )

    def open_batch(self) -> uuid.UUID:
        with self.engine.begin() as conn:
            bid = daily.request(conn, self.grant, self.clock)
        assert bid is not None
        return bid

    def publish(self) -> int:
        return daily.publish_pending(
            self.engine, self.queue, licences=self.config.ingest.licences, now=self.clock
        )

    def read_batch(self, bid: uuid.UUID) -> tuple[Any, Any]:
        with self.engine.connect() as conn:
            batch = conn.execute(select(batches).where(batches.c.id == bid)).one()
            parent = conn.execute(
                select(master_runs).where(master_runs.c.id == batch.master_run_id)
            ).one()
        return batch, parent

    def source(self, bid: uuid.UUID, path: str, value: str) -> tuple[int, object]:
        assert value == VALUE
        by_path = {daily_lists.PATHS[dataset]: (dataset, code) for dataset, code in POSITIONS}
        dataset, code = by_path[path]
        self.wire.append(dataset)
        _, parent = self.read_batch(bid)
        assert parent.stats["attempted"] == self.wire
        return 200, [{"dm": code, "mc": "合成证券"}]

    def collect(self, bid: uuid.UUID, upstream: Any = None) -> str:
        return daily_lists.process(
            self.engine,
            bid,
            self.grant,
            clock=lambda: self.clock,
            upstream=upstream or (lambda path, value: self.source(bid, path, value)),
            secret_loader=lambda *_: VALUE,
            temp=self.root / "temporary",
            stop=self.root / "STOP",
            halt=self.root / "HALT",
            pause=self.pacing.append,
        )

    def apply(self, bid: uuid.UUID) -> int:
        with self.engine.begin() as conn:
            return daily.apply_batch(
                conn,
                bid,
                now=self.clock,
                cfg=self.config.securities.master,
                root=self.root,
            )


@pytest.fixture
def world(engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    instance = World(engine, tmp_path)
    monkeypatch.setattr(daily, "read_grant", lambda: instance.grant)
    monkeypatch.setattr(daily_lists, "read_grant", lambda: instance.grant)
    runtime.set_ingest_core(instance.core)
    try:
        yield instance
    finally:
        runtime.set_ingest_core(None)


def _request_child(url: URL, grant: daily.Grant, barrier: Any, sender: Any) -> None:
    own = create_engine(url, hide_parameters=True)
    with sender:
        try:
            barrier.wait(timeout=20)
            with own.begin() as conn:
                bid = daily.request(conn, grant, AT)
            sender.send((os.getpid(), str(bid)))
        finally:
            own.dispose()


def test_concurrent_request_reuses_the_same_batch_and_parent(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tests"))
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(3)
    pipes = [context.Pipe(duplex=False) for _ in range(2)]
    children = [
        context.Process(
            target=_request_child, args=(world.engine.url, world.grant, barrier, sender)
        )
        for _, sender in pipes
    ]
    try:
        for child in children:
            child.start()
        for _, sender in pipes:
            sender.close()
        barrier.wait(timeout=20)
        results = []
        for receiver, _ in pipes:
            assert receiver.poll(25), "request child timed out"
            results.append(receiver.recv())
        for child in children:
            child.join(10)
            assert child.exitcode == 0
        assert {pid for pid, _ in results} == {child.pid for child in children}
        assert len({bid for _, bid in results}) == 1
        batch, parent = world.read_batch(uuid.UUID(results[0][1]))
        assert batch.attempt == 1 and batch.deadline_at == dt.datetime.combine(
            DAY, dt.time(23, 59, 59), BEIJING
        )
        assert parent.stats["trade_date"] == DAY.isoformat()
        print(f"request processes {[pid for pid, _ in results]} reused one batch")
        with world.engine.connect() as conn:
            assert conn.scalar(select(func.count()).select_from(batches)) == 1
            assert conn.scalar(select(func.count()).select_from(master_runs)) == 1
    finally:
        for child in children:
            if child.is_alive():
                child.terminate()
                child.join()
        for pair in pipes:
            for connection in pair:
                connection.close()


@pytest.mark.parametrize(
    ("allowance", "remaining", "expected"), [(1, 3, 1), (3, 2, 2), (None, 2, 0), (None, None, 0)]
)
@pytest.mark.parametrize("entry", ["outbox", "collector"])
def test_insufficient_cap_records_reason_and_never_calls_upstream(
    world: World,
    allowance: int | None,
    remaining: int | None,
    expected: int,
    entry: str,
) -> None:
    quota = (
        None
        if allowance is None and remaining is None
        else daily.DailyQuota(DAY, allowance, remaining, "synthetic-n0")
    )
    world.grant = replace(world.grant, daily_quota=quota)
    bid = world.open_batch()
    if entry == "outbox":
        assert world.publish() == 1
        assert not world.queue.messages and len(world.queue.worker) == 1
    assert world.collect(bid) in {"failed", "noop"}
    batch, parent = world.read_batch(bid)
    assert batch.status == "failed" and batch.error_code == "daily_list_budget_below_complete"
    assert parent.stats["cap"] == expected and parent.stats["attempted"] == []
    assert bool(parent.stats["budget_unverified"]) == (expected == 0)
    assert world.wire == []
    assert world.apply(bid) == world.apply(bid)
    batch, parent = world.read_batch(bid)
    assert parent.stats["missing_sources"] == list(daily.LISTS)
    assert all(item["cap"] == expected for item in batch.datasets)


@pytest.mark.parametrize(
    ("allowance", "remaining", "frequency_only", "unknown"),
    [
        pytest.param(None, 3, False, "upstream_day_allowance", id="missing-day-allowance"),
        pytest.param(3, None, False, "remaining", id="missing-remaining"),
        pytest.param(None, None, True, "verified_tier_frequency", id="frequency-config-only"),
    ],
)
@pytest.mark.parametrize("entry", ["outbox", "collector"])
def test_missing_budget_evidence_never_calls_upstream(
    world: World,
    allowance: int | None,
    remaining: int | None,
    frequency_only: bool,
    unknown: str,
    entry: str,
) -> None:
    world.grant = replace(
        world.grant,
        daily_quota=daily.DailyQuota(
            DAY, allowance, remaining, "synthetic-n0", frequency_only=frequency_only
        ),
    )
    bid = world.open_batch()
    if entry == "outbox":
        assert world.publish() == 1
    result = world.collect(bid)
    batch, parent = world.read_batch(bid)
    assert world.wire == [], (parent.stats.get("cap"), parent.stats.get("budget_unverified"))
    assert result == ("noop" if entry == "outbox" else "failed")
    assert not world.queue.messages
    assert batch.status == "failed" and batch.error_code == "daily_list_budget_below_complete"
    assert parent.stats["cap"] == 0
    assert parent.stats["budget_unverified"] == [unknown]
    assert parent.stats["attempted"] == []


@pytest.mark.parametrize("has_tier", [True, False], ids=["tier-present", "tier-absent"])
@pytest.mark.parametrize(
    ("mode", "allowance", "remaining", "unknown_with_tier"),
    [
        pytest.param("daily", None, None, {"upstream_day_allowance", "remaining"}, id="D00"),
        pytest.param("daily", None, 3, {"upstream_day_allowance"}, id="D01"),
        pytest.param("daily", 3, None, {"remaining"}, id="D10"),
        pytest.param("daily", 3, 3, set(), id="D11"),
        pytest.param("default", None, None, {"verified_tier_frequency"}, id="F00"),
        pytest.param(
            "default", None, 3, {"verified_tier_frequency", "upstream_daily_terms"}, id="F01"
        ),
        pytest.param(
            "default", 3, None, {"verified_tier_frequency", "upstream_daily_terms"}, id="F10"
        ),
        pytest.param(
            "default", 3, 3, {"verified_tier_frequency", "upstream_daily_terms"}, id="F11"
        ),
        pytest.param("verified", None, None, set(), id="V00"),
        pytest.param("verified", None, 3, {"upstream_daily_terms"}, id="V01"),
        pytest.param("verified", 3, None, {"upstream_daily_terms"}, id="V10"),
        pytest.param("verified", 3, 3, {"upstream_daily_terms"}, id="V11"),
    ],
)
def test_budget_evidence_matrix(
    world: World,
    mode: str,
    allowance: int | None,
    remaining: int | None,
    unknown_with_tier: set[str],
    has_tier: bool,
) -> None:
    frequency = daily.VerifiedTierFrequency(DataLicenceTier.FREE, 3) if mode == "verified" else None
    world.grant = replace(
        world.grant,
        daily_quota=daily.DailyQuota(
            DAY,
            allowance,
            remaining,
            "synthetic-n0",
            frequency_only=(mode != "daily"),
            verified_frequency=frequency,
        ),
    )
    bid = world.open_batch()
    expected_unknown = set(unknown_with_tier)
    if not has_tier:
        # Lose the eligible tier after request, before the outbox makes its budget decision.
        with world.engine.begin() as conn:
            conn.execute(
                update(user_data_licences)
                .where(user_data_licences.c.id == world.grant.licence_id)
                .values(deleted_at=AT, ciphertext=None, licence_hmac=None)
            )
        expected_unknown.add("licence_tier")
        if mode != "daily":
            expected_unknown.add("verified_tier_frequency")

    assert world.publish() == 1
    assert len(world.queue.messages) == (0 if expected_unknown else 1)
    result = world.collect(bid)
    batch, parent = world.read_batch(bid)
    assert set(parent.stats["budget_unverified"]) == expected_unknown
    if expected_unknown:
        assert result == "noop"
        assert batch.status == "failed" and batch.error_code == "daily_list_budget_below_complete"
        assert parent.stats["cap"] == 0 and parent.stats["attempted"] == []
        assert world.wire == []
    else:
        assert result == batch.status == "fetched"
        assert parent.stats["cap"] == 3 and parent.stats["budget_reference"] == "synthetic-n0"
        assert world.wire == parent.stats["attempted"] == list(daily.LISTS)


@pytest.mark.parametrize(
    ("tier", "verified_limit", "local_limit", "day", "reference", "expected_cap"),
    [
        pytest.param(None, None, 10, DAY, "synthetic-n0", 0, id="override-is-not-evidence"),
        pytest.param(DataLicenceTier.TRIAL, 10, 10, DAY, "synthetic-n0", 0, id="wrong-tier"),
        pytest.param(DataLicenceTier.FREE, 10, 10, DAY, " ", 0, id="blank-reference"),
        pytest.param(DataLicenceTier.FREE, 10, 10, PREVIOUS, "synthetic-n0", 0, id="stale-proof"),
        pytest.param(
            DataLicenceTier.FREE, 2, 10, DAY, "synthetic-n0", 2, id="verified-limit-lower"
        ),
        pytest.param(DataLicenceTier.FREE, 10, 2, DAY, "synthetic-n0", 2, id="local-limit-lower"),
    ],
)
def test_frequency_only_requires_matching_supplier_rate(
    world: World,
    tier: DataLicenceTier | None,
    verified_limit: int | None,
    local_limit: int,
    day: dt.date,
    reference: str,
    expected_cap: int,
) -> None:
    frequency = (
        daily.VerifiedTierFrequency(tier, verified_limit)
        if tier is not None and verified_limit is not None
        else None
    )
    world.grant = replace(
        world.grant,
        daily_quota=daily.DailyQuota(
            day, None, None, reference, frequency_only=True, verified_frequency=frequency
        ),
    )
    with world.engine.begin() as conn:
        conn.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == world.grant.licence_id)
            .values(per_minute_limit_override=local_limit)
        )
    bid = world.open_batch()
    assert world.publish() == 1
    assert world.collect(bid) == "noop"
    batch, parent = world.read_batch(bid)
    assert batch.error_code == "daily_list_budget_below_complete"
    assert parent.stats["cap"] == expected_cap
    expected_unknown = [] if expected_cap else ["verified_tier_frequency"]
    assert parent.stats["budget_unverified"] == expected_unknown
    assert world.wire == [] and not world.queue.messages


def test_local_licence_rate_is_also_a_cap(world: World) -> None:
    with world.engine.begin() as conn:
        conn.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == world.grant.licence_id)
            .values(per_minute_limit_override=2)
        )
    bid = world.open_batch()
    assert world.publish() == 1
    assert not world.queue.messages
    batch, parent = world.read_batch(bid)
    assert batch.error_code == "daily_list_budget_below_complete"
    assert parent.stats["cap"] == 2
    assert parent.stats["budget_unverified"] == []
    assert world.collect(bid) == "noop" and not world.wire


@pytest.mark.parametrize("frequency_only", [False, True], ids=["daily", "frequency-only"])
def test_tick_three_calls_share_one_bucket_and_replayed_messages_do_not_send(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    frequency_only: bool,
) -> None:
    if frequency_only:
        world.grant = replace(
            world.grant,
            daily_quota=daily.DailyQuota(
                DAY,
                None,
                None,
                "synthetic-n0",
                frequency_only=True,
                verified_frequency=daily.VerifiedTierFrequency(DataLicenceTier.FREE, 3),
            ),
        )

    real = daily_lists.process
    takes: list[TokenBucket] = []
    original_take = TokenBucket.try_take

    def take(bucket: TokenBucket, stamp: float, n: float = 1) -> bool:
        result = original_take(bucket, stamp, n)
        assert n == 1 and result
        takes.append(bucket)
        return result

    def process(_engine: Engine, bid: uuid.UUID, _grant: daily.Grant, **_: Any) -> str:
        return real(
            world.engine,
            bid,
            world.grant,
            clock=lambda: world.clock,
            upstream=lambda path, value: world.source(bid, path, value),
            secret_loader=lambda *_: VALUE,
            temp=world.root / "temporary",
            stop=world.root / "STOP",
            halt=world.root / "HALT",
            pause=world.pacing.append,
        )

    monkeypatch.setattr(TokenBucket, "try_take", take)
    monkeypatch.setattr(daily_lists, "process", process)
    bid = world.open_batch()
    assert world.publish() == world.publish() == 1
    assert [
        daily_lists.tick(world.engine, world.queue, clock=lambda: world.clock, grant=world.grant)
        for _ in range(2)
    ] == [1, 1]
    assert world.wire == list(daily.LISTS)
    assert world.pacing == [60, 60]
    assert len(takes) == 3 and all(x is takes[0] for x in takes)
    assert list(world.core.licences) == [world.grant.licence_id]
    assert takes[0] is world.core.licences[world.grant.licence_id].bucket
    batch, parent = world.read_batch(bid)
    assert batch.status == "fetched"
    assert parent.stats["budget_reference"] == "synthetic-n0"
    assert parent.stats["budget_mode"] == ("frequency_only" if frequency_only else "daily")
    assert world.open_batch() == bid
    assert world.publish() == 1 and not world.queue.messages
    assert world.apply(bid) == world.apply(bid)
    assert len(world.wire) == 3
    print(f"fake HTTP calls={len(world.wire)}; shared token charges={len(takes)}")


def test_second_response_103_stops_before_third_source(world: World) -> None:
    bid = world.open_batch()

    def wire(path: str, value: str) -> tuple[int, object]:
        ok = world.source(bid, path, value)
        return (200, {"error_code": 103}) if len(world.wire) == 2 else ok

    assert world.collect(bid, wire) == "failed"
    batch, parent = world.read_batch(bid)
    assert world.wire == list(daily.LISTS[:2])
    assert batch.status == "failed" and parent.stats["stop_reason"] == "ip_limited"
    assert [x["dataset"] for x in batch.datasets] == [daily.LISTS[0]]
    with world.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(rows)) == 0


def _exit_after_wire(url: URL, grant: daily.Grant, bid: uuid.UUID, root: Path) -> None:
    engine = create_engine(url, hide_parameters=True)
    business = BusinessConfig.model_validate(load_yaml_dir(ROOT / "config"))
    runtime.set_ingest_core(IngestCore(business.ingest.licences, engine=engine))

    def interrupted_wire(path: str, value: str) -> tuple[int, object]:
        assert path == daily_lists.PATHS["hslt_list"]
        assert value == VALUE
        (root / "attempted-wire").write_text("hslt_list\n")
        os._exit(73)

    with pytest.MonkeyPatch.context() as fixture:
        fixture.setattr(daily_lists, "read_grant", lambda: grant)
        daily_lists.process(
            engine,
            bid,
            grant,
            clock=lambda: AT,
            upstream=interrupted_wire,
            secret_loader=lambda *_: VALUE,
            temp=root / "temporary",
            stop=root / "STOP",
            halt=root / "HALT",
            pause=lambda _: None,
        )


def test_new_process_after_interrupted_send_does_not_repeat_attempt(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bid = world.open_batch()
    monkeypatch.syspath_prepend(str(ROOT / "tests"))
    context = multiprocessing.get_context("spawn")
    child = context.Process(
        target=_exit_after_wire, args=(world.engine.url, world.grant, bid, world.root)
    )
    child.start()
    try:
        child.join(25)
        assert child.exitcode == 73
    finally:
        if child.is_alive():
            child.terminate()
            child.join()
    assert world.read_batch(bid)[0].status == "requested"
    runtime.set_ingest_core(IngestCore(world.config.ingest.licences, engine=world.engine))
    assert world.publish() == 1
    assert world.collect(bid) == "failed"
    batch, parent = world.read_batch(bid)
    assert batch.error_code == "uncertain_prior_attempt_no_retry"
    assert parent.stats["attempted"] == ["hslt_list"]
    assert (world.root / "attempted-wire").read_text() == "hslt_list\n"
    assert world.wire == []
    print(f"request worker {child.pid} exited after one simulated send; restart sent zero")


def test_missing_source_retains_version_but_never_fills_missing_flags(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous_at = AT - dt.timedelta(days=1)
    with world.engine.begin() as conn:
        apply_delivery(
            conn,
            DailyNames(dict.fromkeys(CODES, "合成证券"), previous_at, DATASETS),
            now=previous_at,
            cfg=world.config.securities.master,
            root=world.root,
            snapshot_day=PREVIOUS,
        )

    def state() -> list[list[Any]]:
        with world.engine.connect() as conn:
            return [
                [tuple(x) for x in conn.execute(select(table).order_by(table.c.code))]
                for table in (
                    securities,
                    security_listing_status_history,
                    security_risk_flag_history,
                )
            ]

    before = state()
    bid = world.open_batch()

    def wire(path: str, value: str) -> tuple[int, object]:
        ok = world.source(bid, path, value)
        return (403, {"error": "synthetic denial"}) if len(world.wire) == 3 else ok

    assert world.collect(bid, wire) == "failed"
    applied = world.apply(bid)
    assert applied == world.apply(bid)
    assert state() == before
    batch, parent = world.read_batch(bid)
    assert parent.stats["missing_sources"] == ["kc_list"]
    assert parent.stats["retained_version_date"] == PREVIOUS.isoformat()
    assert batch.datasets[-1] == {
        "dataset": "kc_list",
        "status": "missing",
        "retained_version_date": PREVIOUS.isoformat(),
    }
    as_of = dt.datetime.combine(FOLLOWING, dt.time(9), BEIJING)
    with world.engine.connect() as conn:
        direct = read_flags(conn, CODES[0], DAY, as_of=as_of)
        latest = latest_visible_flags(conn, CODES[0], as_of=as_of)
        old = read_flags(conn, CODES[0], PREVIOUS, as_of=as_of)
        monkeypatch.setattr(
            horizon_inputs,
            "select_day",
            lambda *_args, **_kw: SimpleNamespace(d=DAY, gaps=()),
        )
        result = horizon_inputs.collect(
            conn,
            world.grant.user_id,
            CODES[0],
            ["f.is_st", "f.is_delisting_period"],
            as_of=as_of,
            evidence_provider=SimpleNamespace(read_basis=lambda **_: None),
        )
    assert latest == direct and latest["version_date"] == PREVIOUS
    assert latest["f.is_st"] is None and latest["f.is_delisting_period"] is None and latest["gap"]
    assert old["version_date"] == PREVIOUS and old["f.is_st"] is False
    assert result.mairui_list_version_date == PREVIOUS and result.gaps == (
        "f.is_st",
        "f.is_delisting_period",
    )
    assert result.values == {"f.is_st": None, "f.is_delisting_period": None}


def test_vendor_request_batches_has_no_http_call() -> None:
    source = (ROOT / "src/backend/app/master/vendor.py").read_text()
    functions = ast.parse(source).body
    selected = next(
        x for x in functions if isinstance(x, ast.FunctionDef) and x.name == "request_batches"
    )
    forbidden = {"mairui_get", "single_egress", "urlopen", "fetch", "request"}
    for node in ast.walk(selected):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                assert node.func.id not in forbidden
            if isinstance(node.func, ast.Attribute):
                assert node.func.attr not in forbidden
                if isinstance(node.func.value, ast.Name):
                    assert node.func.value.id not in {
                        "http",
                        "https",
                        "requests",
                        "httpx",
                        "urllib",
                    }
