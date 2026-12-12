"""Isolated PostgreSQL and Redis proof of the default-closed post-close phase."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import uuid
from argparse import Namespace
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from app.config import Settings
from app.db.tables.accounts import accounts
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import (
    daily_reports,
    pipeline_runs,
    suggestion_threads,
    suggestions,
)
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import candidate_signals
from app.db.tables.strategy import (
    feature_catalog,
    strategies,
    strategy_card_versions,
    strategy_cards,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.engine_policies import latest as latest_policy
from app.engine_policies import load, seed
from app.ingest.horizon_vendor_daily import produce_vendor_close
from app.ingest.horizon_vendor_inputs import persist_hfq, persist_jnfh
from app.marketdata.daily_snapshot import OWNED_VERSION, prepare_owned_snapshot
from app.replay.baseline import VERSION, manifest_hash
from app.workers import daily, jobs
from pydantic import SecretStr
from redis import Redis
from selfchecks.unix_test_resources import from_env
from sqlalchemy import (
    Connection,
    Engine,
    create_engine,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.daily_bars_t70_support import no_egress  # noqa: F401
from tests.backend.unit.test_horizon_vendor_c2_pg import _bar, _clock, _event, _json

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2026, 12, 9)
CLOSE = dt.datetime.combine(DAY, dt.time(17, 30), daily.BEIJING)
SLOT = CLOSE + dt.timedelta(minutes=30)
TASK = daily.STRATEGY_EVAL
USER_STEP = daily.STRATEGY_EVAL_USER
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH")
RESOURCES = from_env(
    "AIA_TEST_TB70",
    pg_socket="/tmp/tb70-pg-socket",
    redis_url="unix:///tmp/tb70-redis-socket/redis.sock?db=0",
)


def _database(
    conn: Connection, name: str, *, create: bool, template: str = "template1"
) -> None:
    # The names are generated locally, never taken from the environment or a DSN.
    assert (
        name.startswith("tb70_a2a_") and name.isidentifier() and template.isidentifier()
    )
    statement = (
        f'CREATE DATABASE "{name}" TEMPLATE "{template}"'
        if create
        else f'DROP DATABASE "{name}"'
    )
    conn.execute(text(statement))


@pytest.fixture(scope="module")
def template() -> Iterator[str]:
    if not (Path(RESOURCES.pg_socket) / ".s.PGSQL.5432").is_socket():
        pytest.skip("dedicated A2A Unix test PostgreSQL not provisioned")
    name = "tb70_a2a_" + uuid.uuid4().hex
    server = create_engine(
        RESOURCES.database_url("postgres"), isolation_level="AUTOCOMMIT"
    )
    with server.connect() as conn:
        _database(conn, name, create=True)
    try:
        cfg = Config(str(ROOT / "src/backend/alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "src/backend/migrations"))
        cfg.cmd_opts = Namespace(x=["url=" + RESOURCES.database_url(name)])
        command.upgrade(cfg, "head")
        yield name
    finally:
        with server.connect() as conn:
            _database(conn, name, create=False)
        server.dispose()


@dataclass
class World:
    engine: Engine
    settings: Settings
    redis: Redis
    monkeypatch: pytest.MonkeyPatch

    def now(self, instant: dt.datetime) -> None:
        self.monkeypatch.setattr(daily, "_phase_now", lambda: instant)


@pytest.fixture
def world(
    template: str,
    monkeypatch: pytest.MonkeyPatch,
    no_egress: Any,  # noqa: F811
) -> Iterator[World]:
    name = "tb70_a2a_" + uuid.uuid4().hex
    server = create_engine(
        RESOURCES.database_url("postgres"), isolation_level="AUTOCOMMIT"
    )
    with server.connect() as conn:
        _database(conn, name, create=True, template=template)
    engine = create_engine(RESOURCES.database_url(name))
    settings = Settings(
        _env_file=None,
        app_env="test",
        daily_bars_source="off",
        post_close_strategy_eval_enabled=True,
    )
    namespace = "a2a:" + uuid.uuid4().hex + ":"
    r = Redis.from_url(RESOURCES.redis_url)
    for attr in ("QUEUE_KEY", "DELAYED_KEY", "LOCK_PREFIX", "DUE_PREFIX", "SLOT_PREFIX"):
        monkeypatch.setattr(jobs, attr, namespace + getattr(jobs, attr))
    monkeypatch.setattr(jobs, "_engine", lambda _: engine)
    monkeypatch.setattr(jobs, "_redis", lambda _: Redis.from_url(RESOURCES.redis_url))
    monkeypatch.setattr(jobs, "_roster_slots", lambda *_: [])
    state = World(engine, settings, r, monkeypatch)
    state.now(SLOT)
    try:
        with engine.begin() as conn:
            conn.execute(
                insert(trading_calendar),
                [
                    {"date": DAY - dt.timedelta(days=1), "is_open": True},
                    {"date": DAY, "is_open": True},
                    {"date": DAY + dt.timedelta(days=1), "is_open": False},
                    {"date": DAY + dt.timedelta(days=2), "is_open": True},
                ],
            )
            conn.execute(
                insert(securities),
                [
                    {
                        "code": code,
                        "name": "合成证券",
                        "exchange": "SH",
                        "board": "main",
                        "type": "stock",
                        "listing_status": "listed",
                    }
                    for code in CODES
                ],
            )
            conn.execute(
                pg_insert(feature_catalog)
                .values(
                    feature_key="f.close_qfq",
                    unit="CNY/share",
                    adjust="qfq",
                    frequency="daily",
                    pit_rule={},
                    status="declared",
                    source={},
                )
                .on_conflict_do_nothing()
            )
            seed(conn, load(ROOT / "config"))
        yield state
    finally:
        for key in r.scan_iter(namespace + "*"):
            r.delete(key)
        r.close()
        engine.dispose()
        with server.connect() as conn:
            _database(conn, name, create=False)
        server.dispose()


def _owner(
    conn: Connection, *, role: str = "user", report: bool = True
) -> tuple[uuid.UUID, uuid.UUID]:
    owner, account = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        insert(users).values(
            id=owner,
            username="a2a_" + owner.hex[:12],
            password_hash="unused",
            role=role,
            status="approved",
        )
    )
    conn.execute(insert(accounts).values(id=account, user_id=owner, name="合成账户"))
    conn.execute(
        insert(watchlist_items),
        [{"user_id": owner, "security_code": code} for code in CODES],
    )
    if report:
        conn.execute(
            insert(daily_reports).values(
                user_id=owner,
                account_id=account,
                trade_date=DAY,
                status="ready",
                body={"stocks": []},
                gaps=[],
                generated_at=CLOSE,
            )
        )
    return owner, account


def _snapshot(
    conn: Connection, owner: uuid.UUID, *, no_factor: str | None = None
) -> uuid.UUID:
    sessions = [DAY - dt.timedelta(days=offset) for offset in range(89, -1, -1)]
    values = []
    for code in CODES:
        values.append(
            {
                "security_code": code,
                "board": "main",
                "normal_limit_pct": "10",
                "adjust": "none",
                "currency": "CNY",
                "price_unit": "CNY/share",
                "volume_unit": "share",
                "amount_unit": "CNY",
                "limit_exception": None,
                "gaps": [],
                "factors": []
                if code == no_factor
                else [
                    {
                        "date": str(sessions[0]),
                        "value": "1",
                        "available_at": f"{sessions[0]}T07:00:00+00:00",
                    }
                ],
                "bars": [
                    {
                        "trade_date": str(day),
                        "open": "12",
                        "high": "12.1",
                        "low": "11.9",
                        "close": "12",
                        "pre_close": "12",
                        "volume": "12000",
                        "amount": str(12 * 12_000),
                        "is_final": True,
                        "first_seen_at": f"{day}T08:00:00+00:00",
                    }
                    for day in sessions
                ],
            }
        )
    items = {
        "schema_version": VERSION,
        "simulation": True,
        "sessions": list(map(str, sessions)),
        "instruments": values,
        "data_as_of": CLOSE.isoformat(),
    }
    snapshot_id = uuid.uuid4()
    conn.execute(
        insert(data_snapshots).values(
            id=snapshot_id,
            user_id=owner,
            purpose="report",
            items=items,
            hash=manifest_hash(items),
            created_at=CLOSE,
        )
    )
    return snapshot_id


def _mount(
    conn: Connection,
    owner: uuid.UUID,
    account: uuid.UUID,
    code: str,
    *,
    lifecycle: str = "published",
    entry: str = "f.close_qfq > 0",
    scope: str = "security",
    pool: str = "持仓 ∪ 自选",
    source_gate: bool = False,
) -> uuid.UUID:
    card, card_version, strategy, version = (uuid.uuid4() for _ in range(4))
    spec = {
        "params_schema": {},
        "rules": [
            {
                "id": label,
                "dimension": "technical",
                "role": role,
                "expr": expr,
                "eval_time": "daily_close",
                "weight": 1,
            }
            for label, role, expr in [
                ("E", "entry", entry),
                ("X", "exit", "f.close_qfq > 0"),
                ("C", "counter", "f.close_qfq < 0"),
                ("I", "invalidation", "f.close_qfq < 0"),
            ]
        ],
        "action_map": {
            "entry_all_core_pass": "buy",
            "held_hold": "hold",
            "exit": "sell",
            "else": "wait",
        },
        "dimension_view_thresholds": {"bullish": 0.67, "bearish": 0.33},
        "stops": {"stop_loss": None, "take_profit": None, "time_stop_days": 5},
    }
    if source_gate:
        spec["rules"][0]["required_features"] = ["f.fictional_unverified"]
    conn.execute(
        insert(strategy_cards).values(
            id=card,
            key="a2a_" + card.hex,
            title="合成卡",
            source_kind="user",
            owner_user_id=owner,
        )
    )
    conn.execute(
        insert(strategy_card_versions).values(
            id=card_version,
            card_id=card,
            version_no=1,
            fields={
                "mount_policy": "user",
                "universe": {
                    "pool": pool,
                    "boards": {"main": True},
                    "security_types": ["stock"],
                },
            },
        )
    )
    conn.execute(
        insert(strategies).values(
            id=strategy,
            key="a2a_" + strategy.hex,
            name="合成模板",
            owner_user_id=owner,
            horizons=["swing"],
        )
    )
    conn.execute(
        insert(strategy_versions).values(
            id=version,
            strategy_id=strategy,
            card_version_id=card_version,
            version_no=1,
            config={"spec": spec, "source_hash": "fictional"} if source_gate else spec,
            config_hash=version.hex,
            param_hash=version.hex,
            lifecycle=lifecycle,
        )
    )
    conn.execute(
        insert(strategy_instances).values(
            user_id=owner,
            account_id=account,
            strategy_version_id=version,
            scope=scope,
            security_code=code if scope == "security" else None,
            status="active",
            origin="user",
            horizon="swing",
        )
    )
    return version


def _runs(conn: Connection, step: str | None = None) -> list[Any]:
    stmt = select(pipeline_runs).order_by(
        pipeline_runs.c.finished_at, pipeline_runs.c.id
    )
    return list(
        conn.execute(stmt.where(pipeline_runs.c.step == step) if step else stmt)
    )


def _business(conn: Connection) -> tuple[int, ...]:
    return tuple(
        conn.scalar(select(func.count()).select_from(table).where(*conditions))
        for table, conditions in [
            (candidate_signals, ()),
            (suggestions, ()),
            (data_snapshots, (data_snapshots.c.purpose == "signal",)),
        ]
    )


def _intent(world: World, day: dt.date, *, owner: uuid.UUID | None = None) -> uuid.UUID:
    with world.engine.begin() as conn:
        return conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                run_date=day,
                step="tb76.intent." + TASK,
                status="running",
                started_at=SLOT - dt.timedelta(hours=3),
                stats={"user_id": str(owner) if owner else None},
            )
            .returning(pipeline_runs.c.id)
        ).scalar_one()


def _replay(world: World, owner: uuid.UUID, role: str = "user") -> dict[str, Any]:
    with world.engine.begin() as conn:
        return daily.replay_strategy_eval(conn, world.settings, owner, DAY, role)


def _receipt_by_code(outcome: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["security_code"]: row for row in outcome["receipts"]}


def _owned_licence(conn: Connection, owner: uuid.UUID) -> uuid.UUID:
    licence = uuid.uuid4()
    conn.execute(insert(user_data_licences).values(
        id=licence, user_id=owner, seal_key_version=1, ciphertext=b"fictional-fixture",
        licence_hmac=licence.bytes, tier="diamond", status="active",
    ))
    return licence


@pytest.mark.parametrize("proof", ["valid", "missing", "expired", "switched"])
def test_t3_owned_adjustment_proof_is_required_for_archive(world: World, proof: str) -> None:
    code = CODES[0]
    first_day = DAY - dt.timedelta(days=2)
    anchor = DAY - dt.timedelta(days=1) if proof == "expired" else DAY
    _clock(world.monkeypatch, anchor)
    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        _mount(conn, owner, account, code, entry="f.close_qfq == 12")
        licence = _owned_licence(conn, owner)
        conn.execute(insert(trading_calendar).values(date=first_day, is_open=True))
        calendar = [first_day + dt.timedelta(days=offset) for offset in range(3)]
        # Only the isolated database receives these fictional final closes.
        for day in calendar:
            price = 24 if day < anchor else 12
            conn.execute(insert(daily_bars).values(
                code=code, trade_date=day, adj_type="none", source="mairui",
                source_licence_id=licence, is_suspended=False,
                open=price, high=price, low=price, close=price,
                fetched_at=dt.datetime.combine(day, dt.time(17, 15), daily.BEIJING),
            ))
        conn.execute(insert(pipeline_runs).values(
            kind="daily_batch", step="daily_bars.fetch", run_date=DAY, status="ok",
            started_at=CLOSE - dt.timedelta(minutes=15), finished_at=CLOSE,
            stats={"user_id": str(owner)},
        ))
        if proof != "missing":
            seen = dt.datetime.combine(anchor, dt.time(17, 16), daily.BEIJING)
            package = persist_jnfh(
                conn, owner, licence, code, anchor,
                _json([_event(anchor, first_day, give=10, send=0)]), seen,
            )
            assert persist_hfq(conn, owner, licence, code, anchor, first_day, _json([
                _bar(day, "24", code) for day in calendar if day <= anchor
            ]), seen)
    if proof != "missing":
        version = produce_vendor_close(
            world.engine, owner=owner, licence=licence, code=code,
            start=first_day, anchor=anchor, package=package,
        )

    with world.engine.begin() as conn:
        source, _ = prepare_owned_snapshot(conn, owner, DAY, now=CLOSE)
        assert source is not None
        (instrument,) = source.items["instruments"]
        assert source.items["schema_version"] == OWNED_VERSION
        assert "factors" not in instrument
        if proof == "expired":
            previous_close = dt.datetime.combine(anchor, dt.time(17, 30), daily.BEIJING)
            previous, _ = prepare_owned_snapshot(conn, owner, anchor, now=previous_close)
            assert previous is not None
            assert previous.items["instruments"][0]["report_adjustment"]["version_id"] == str(version)
        if proof in {"valid", "switched"}:
            assert instrument["report_adjustment"]["version_id"] == str(version)
        else:
            assert "report_adjustment" not in instrument
        if proof == "switched":
            conn.execute(update(user_data_licences).where(user_data_licences.c.id == licence).values(
                status="invalid", deleted_at=SLOT, ciphertext=None, licence_hmac=None,
            ))
            _owned_licence(conn, owner)
            # Deliver the real, previously built snapshot across a licence change.
            world.monkeypatch.setattr(daily, "prepare_owned_snapshot", lambda *a, **k: (source, ()))

    settings = world.settings.model_copy(update={"daily_bars_source": "mairui"})
    assert jobs.beat_slots(settings, client=world.redis, now=SLOT) == [TASK]
    assert jobs.worker_tick(settings, client=world.redis) == [(TASK, "ok")]
    with world.engine.connect() as conn:
        (run,) = _runs(conn, USER_STEP)
        receipt = _receipt_by_code(run.stats)[code]
        if proof == "valid":
            assert receipt["state"] == "archived"
            assert receipt["action"] == "buy"
            assert _business(conn) == (1, 1, 2)
            assert conn.scalar(
                select(data_snapshots.c.hash).where(data_snapshots.c.id == source.id)
            ) == source.hash
        else:
            assert receipt["state"] == "missing_input"
            assert receipt["reason"] == "evaluation_inputs_incomplete"
            assert _business(conn) == (0, 0, 0)


def test_t1_default_off_closes_all_inputs_before_intents_locks_and_writes(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POST_CLOSE_STRATEGY_EVAL_ENABLED", raising=False)
    settings = Settings(
        _env_file=None,
        app_env="production",
        app_master_key=SecretStr(secrets.token_urlsafe(32)),
    )
    assert settings.post_close_strategy_eval_enabled is False
    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        _mount(conn, owner, account, CODES[0])
        instances = conn.execute(select(strategy_instances)).all()
    orphan = _intent(world, DAY - dt.timedelta(days=1), owner=owner)
    raw = json.dumps({"task": TASK, "args": {"trade_date": str(DAY)}})
    world.redis.zadd(jobs.DELAYED_KEY, {raw: SLOT.timestamp() - 1})
    world.redis.lpush(jobs.QUEUE_KEY, raw, json.dumps({"task": TASK, "args": "forged"}))
    lock_calls: list[str] = []
    original = world.redis.set

    def observe(key: str, *args: Any, **kwargs: Any) -> Any:
        lock_calls.append(key)
        return original(key, *args, **kwargs)

    monkeypatch.setattr(world.redis, "set", observe)
    assert TASK not in {task for task, *_ in jobs.slot_jobs(settings, SLOT)}
    assert jobs.beat_slots(settings, client=world.redis, now=SLOT) == []
    assert jobs.worker_tick(settings, client=world.redis) == [(TASK, "disabled")] * 2
    assert jobs.recover_task(settings) == 0
    assert lock_calls == []
    assert world.redis.zscore(jobs.DELAYED_KEY, raw) == SLOT.timestamp() - 1
    assert not world.redis.exists("tb76:recover:" + str(orphan))
    assert world.redis.llen(jobs.QUEUE_KEY) == 0

    def access(*_: object) -> None:
        pytest.fail("disabled entry accessed its database or owner lock")

    with monkeypatch.context() as guard:
        guard.setattr(jobs, "_engine", access)
        guard.setattr(daily, "lock_risk", access)
        daily.record_intent(settings, TASK, "bad date")
        assert daily.phase(settings, TASK, "bad date") == 0
        assert daily.strategy_eval_task(settings, "bad date") == 0
        with world.engine.connect() as conn:
            assert daily.strategy_eval(conn, settings, owner, DAY, "user") == 0
            with pytest.raises(ValueError, match="strategy_eval_disabled"):
                daily.replay_strategy_eval(conn, settings, owner, DAY, "user")
        with pytest.raises(ValueError, match="strategy_eval_disabled"):
            jobs.enqueue_daily_task(
                world.redis, TASK, trade_date=str(DAY), settings=settings
            )
    with world.engine.connect() as conn:
        assert [(r.id, r.status) for r in _runs(conn)] == [(orphan, "running")]
        assert _business(conn) == (0, 0, 0)
        assert conn.execute(select(strategy_instances)).all() == instances
    assert {daily.ANALYZE, daily.REPORT} <= {
        task for task, *_ in jobs.slot_jobs(settings, CLOSE)
    }
    monkeypatch.setenv("POST_CLOSE_STRATEGY_EVAL_ENABLED", "true")
    assert Settings(_env_file=None).post_close_strategy_eval_enabled is True


def test_t2_slot_time_report_isolation_and_strict_queue_arguments(world: World) -> None:
    with world.engine.begin() as conn:
        owner, account = _owner(conn, report=False)
        _mount(conn, owner, account, CODES[0])
        _snapshot(conn, owner)
        existing, existing_account = _owner(conn)
        _mount(conn, existing, existing_account, CODES[0])
        _snapshot(conn, existing)
    world.now(SLOT - dt.timedelta(minutes=15))
    assert daily.strategy_eval_task(world.settings, str(DAY), str(existing)) == 0
    with world.engine.connect() as conn:
        assert _runs(conn) == []
        for env in ("local", "production"):
            with pytest.raises(ValueError, match="dedicated tb70_"):
                daily.replay_strategy_eval(
                    conn,
                    world.settings.model_copy(update={"app_env": env}),
                    owner,
                    DAY,
                    "user",
                )
    wrong = create_engine(RESOURCES.database_url("postgres"))
    try:
        with (
            wrong.connect() as conn,
            pytest.raises(ValueError, match="dedicated tb70_"),
        ):
            daily.replay_strategy_eval(conn, world.settings, owner, DAY, "user")
    finally:
        wrong.dispose()

    for args in ({"require_report": False}, {"post_close_bar_recovery": True}):
        with pytest.raises(TypeError, match="unexpected keyword"):
            daily.strategy_eval_task(world.settings, str(DAY), **args)
        jobs._push(world.redis, TASK, {"trade_date": str(DAY), **args})
    jobs._push(world.redis, TASK, {"trade_date": [], "user_id": "bogus"})
    assert (
        jobs.worker_tick(world.settings, client=world.redis)
        == [(TASK, "bad_payload")] * 3
    )
    with pytest.raises(ValueError, match="strategy_eval_recovery_not_supported"):
        jobs.enqueue_daily_task(
            world.redis,
            TASK,
            trade_date=str(DAY),
            settings=world.settings,
            post_close_bar_recovery=True,
        )
    for timestamp in (SLOT, SLOT.astimezone(dt.UTC), SLOT + dt.timedelta(minutes=14)):
        assert TASK in {task for task, *_ in jobs.slot_jobs(world.settings, timestamp)}
    for timestamp in (
        SLOT - dt.timedelta(seconds=1),
        SLOT + dt.timedelta(minutes=15),
        SLOT + dt.timedelta(days=1),
    ):
        assert TASK not in {
            task for task, *_ in jobs.slot_jobs(world.settings, timestamp)
        }

    world.now(SLOT.astimezone(dt.UTC))
    assert (
        daily.strategy_eval_task(world.settings, str(DAY + dt.timedelta(days=1))) == 0
    )
    yesterday = DAY - dt.timedelta(days=1)
    orphan = _intent(world, yesterday)
    assert daily.strategy_eval_task(world.settings, str(yesterday)) == 0
    assert daily.strategy_eval_task(world.settings, str(DAY), str(owner)) == 1
    with world.engine.connect() as conn:
        assert (
            conn.execute(
                select(pipeline_runs.c.error).where(
                    pipeline_runs.c.id == orphan,
                )
            ).scalar_one()
            == "daily_date_expired"
        )
        (receipt,) = _runs(conn, USER_STEP)
        assert receipt.stats["receipts"][0]["reason"] == "daily_report_not_ready"
        assert _business(conn) == (0, 0, 0)
    world.now(SLOT + dt.timedelta(days=1))
    assert (
        daily.strategy_eval_task(world.settings, str(DAY + dt.timedelta(days=1))) == 0
    )


def test_t2_concurrent_beat_two_workers_and_recover_do_not_chain_jobs(
    world: World,
) -> None:
    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        _mount(conn, owner, account, CODES[0])
        _snapshot(conn, owner)
    orphan = _intent(world, DAY)
    start = Barrier(4)

    def beat() -> list[str]:
        start.wait(timeout=8)
        return jobs.beat_slots(world.settings, client=world.redis, now=SLOT)

    def worker() -> list[tuple[str, str]]:
        start.wait(timeout=8)
        return jobs.worker_tick(world.settings, client=world.redis)

    def recover() -> int:
        start.wait(timeout=8)
        return daily.recover_task(world.settings)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fn) for fn in (beat, worker, worker, recover)]
        results = [f.result(timeout=20) for f in futures]
    assert results[0] == [TASK]
    drained = [
        *results[1],
        *results[2],
        *jobs.worker_tick(world.settings, client=world.redis),
    ]
    assert drained and {task for task, _ in drained} == {TASK}
    assert {status for _, status in drained} <= {"ok", "locked"}
    with world.engine.connect() as conn:
        assert len(_runs(conn, USER_STEP)) == 1
        assert _business(conn) == (1, 1, 2)
    assert not world.redis.llen(jobs.QUEUE_KEY)
    world.redis.delete("tb76:recover:" + str(orphan))


def test_t3_four_states_and_administrator_simulation(world: World) -> None:
    with world.engine.begin() as conn:
        admin, account = _owner(conn, role="admin")
        _mount(conn, admin, account, CODES[0], lifecycle="simulating")
        _mount(conn, admin, account, CODES[1], entry="f.close_qfq < 0")
        _mount(conn, admin, account, CODES[2])
        _mount(conn, admin, account, CODES[3], pool="持仓")
        _mount(conn, admin, account, CODES[4], scope="watch_group")
        normal, other_account = _owner(conn)
        _mount(conn, normal, other_account, CODES[0], lifecycle="simulating")
        _mount(conn, normal, other_account, CODES[1], source_gate=True)
        _snapshot(conn, normal)
        _snapshot(conn, admin, no_factor=CODES[2])
    original_eval = daily.evaluate_payload
    unknown: list[bool] = []

    def observe(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = original_eval(*args, **kwargs)
        if kwargs["security_code"] == CODES[2]:
            unknown.append(any(r["passed"] is None for r in result["rule_refs"]))
        return result

    world.monkeypatch.setattr(daily, "evaluate_payload", observe)
    refused = _replay(world, normal)
    assert any(
        (r["reason"] or "").startswith("runtime_lifecycle_blocked:")
        for r in refused["receipts"]
    )
    assert any(
        (r["reason"] or "").startswith("runtime_source_gate:")
        for r in refused["receipts"]
    )
    with world.engine.connect() as conn:
        assert _business(conn) == (0, 0, 0)

    outcomes = _replay(world, admin, "admin")["receipts"]
    by_code = {r["security_code"]: r for r in outcomes}
    assert by_code[CODES[0]]["state"] == "archived"
    assert by_code[CODES[1]]["state"] == "zero_hit"
    assert by_code[CODES[2]]["state"] == "missing_input"
    assert unknown and all(unknown)
    assert by_code[CODES[3]]["reason"] == "outside_universe"
    assert any(r["reason"] == "scope_deferred" for r in outcomes)
    with world.engine.connect() as conn:
        assert _business(conn) == (1, 1, 2)
        assert conn.scalars(select(candidate_signals.c.security_code)).all() == [
            CODES[0]
        ]
        (suggestion,) = conn.execute(select(suggestions)).all()
        assert suggestion.security_code == CODES[0]
        assert suggestion.holding_context["suggestion_view"]["explanation"][
            "text"
        ].startswith("模拟中；不生成计划草案。")
        assert (
            conn.scalar(
                select(func.count())
                .select_from(data_snapshots)
                .where(
                    data_snapshots.c.purpose == "report",
                )
            )
            == 2
        )


def test_t4_committed_user_resumes_after_crash_and_midnight_discards_both_writes(
    world: World,
) -> None:
    with world.engine.begin() as conn:
        owners = sorted([_owner(conn), _owner(conn)], key=lambda pair: pair[0])
        for owner, account in owners:
            _mount(conn, owner, account, CODES[0])
            _snapshot(conn, owner)
    original = daily.strategy_eval

    def crash(
        conn: Connection,
        settings: Settings,
        owner: uuid.UUID,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if owner == owners[1][0]:
            raise RuntimeError("synthetic process exit")
        return original(conn, settings, owner, *args, **kwargs)

    with world.monkeypatch.context() as m:
        m.setattr(daily, "strategy_eval", crash)
        with pytest.raises(RuntimeError, match="synthetic process exit"):
            daily.strategy_eval_task(world.settings, str(DAY))
    with world.engine.connect() as conn:
        (first,) = _runs(conn, USER_STEP)
        assert first.stats["user_id"] == str(owners[0][0])
        assert _business(conn) == (1, 1, 2)
    assert daily.strategy_eval_task(world.settings, str(DAY)) == 2
    with world.engine.connect() as conn:
        assert len(_runs(conn, USER_STEP)) == 2
        assert _business(conn) == (2, 2, 4)
        assert any(
            run.stats.get("users", {}).get(str(owners[0][0]), {}).get("deduped")
            for run in _runs(conn, "tb76." + TASK)
        )

    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        _mount(conn, owner, account, CODES[0])
        _snapshot(conn, owner)

    def crosses_midnight(*args: Any, **kwargs: Any) -> Any:
        value = original(*args, **kwargs)
        world.now(SLOT + dt.timedelta(hours=6))
        return value

    world.monkeypatch.setattr(daily, "strategy_eval", crosses_midnight)
    assert daily.strategy_eval_task(world.settings, str(DAY), str(owner)) == 0
    with world.engine.connect() as conn:
        assert len(_runs(conn, USER_STEP)) == 2
        assert _business(conn) == (2, 2, 4)


def test_t5_expanded_version_set_aggregates_and_daily_analysis_does_not_duplicate(
    world: World,
) -> None:
    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        old = _mount(conn, owner, account, CODES[0])
        _snapshot(conn, owner)
        daily.analyze(conn, world.settings, owner, DAY, "user", latest_policy(conn))
    with world.engine.connect() as conn:
        assert _business(conn) == (1, 1, 2)
    first = _replay(world, owner)
    assert first["deduped"] is False
    with world.engine.connect() as conn:
        assert _business(conn) == (1, 1, 2)

    def unexpected(*_: object, **__: object) -> None:
        pytest.fail(
            "identical active set re-evaluated instead of reading its committed receipt"
        )

    with world.monkeypatch.context() as m:
        m.setattr(daily, "evaluate_payload", unexpected)
        assert _replay(world, owner)["deduped"] is True

    with world.engine.begin() as conn:
        new = _mount(conn, owner, account, CODES[0])
    expanded = _replay(world, owner)
    assert expanded["deduped"] is False
    assert expanded["active_versions_hash"] != first["active_versions_hash"]
    assert {r["key"][2] for r in expanded["receipts"]} == {str(old), str(new)}
    with world.engine.connect() as conn:
        assert _business(conn) == (2, 2, 4)
        current = conn.scalar(
            select(suggestions.c.snapshot_id).join(
                suggestion_threads,
                suggestion_threads.c.current_suggestion_id == suggestions.c.id,
            )
        )
        payload = conn.scalar(
            select(data_snapshots.c["items"]).where(data_snapshots.c.id == current)
        )
        assert {x["strategy_version_id"] for x in payload["input"]["conclusions"]} == {
            str(old),
            str(new),
        }
    with world.engine.begin() as conn:
        conn.execute(
            update(strategy_versions)
            .where(strategy_versions.c.id == new)
            .values(lifecycle="draft")
        )
    downgraded = _replay(world, owner)
    assert downgraded["deduped"] is False
    assert any(
        r["state"] == "gate_rejected" and r["key"][2] == str(new)
        for r in downgraded["receipts"]
    )


def _check_signal_filters(world: World, owner: uuid.UUID, cfg: Settings, mixed: bool) -> None:
    # 会让它失败的错误实现：失权状态在分页后才改写，漏项或串入过期页。
    from types import SimpleNamespace

    from app.api.v1 import candidate_signals as api
    from app.common.pagination import PageParams
    from app.schemas.enums import CandidateSignalState as State

    auth = SimpleNamespace(user_id=owner)

    def pages(state: State | None) -> list[dict[str, Any]]:
        items = []
        cursor = None
        for _ in range(10):
            page = api.list_signals(auth, world.engine, cfg, PageParams(1, cursor), state)
            if not page["items"]:
                assert not cursor and not page["next_cursor"]
                return items
            item, = page["items"]
            assert state is None or item["state"] == state
            assert api.get_signal(item["id"], auth, world.engine) == item
            items.append(item)
            cursor = page["next_cursor"]
            if not cursor:
                assert len({r["id"] for r in items}) == len(items)
                return items
        pytest.fail("candidate cursor did not terminate")

    with world.engine.connect() as conn:
        expected = list(conn.scalars(
            select(candidate_signals.c.id).where(candidate_signals.c.user_id == owner)
            .order_by(candidate_signals.c.created_at.desc(), candidate_signals.c.id.desc())
        ))
    initial = pages(None)
    assert [r["id"] for r in initial] == expected
    shadow = [r for r in initial if r.get("shadow_research")]
    formal = [r for r in initial if not r.get("shadow_research")]
    assert len(shadow) >= 2 and bool(formal) == mixed
    assert all(r["state"] == "expired" for r in shadow)
    with world.monkeypatch.context() as m:
        m.setattr("app.config.get_settings", lambda: world.settings)
        revoked = pages(None)
        assert [r["id"] for r in revoked] == expected
        assert [r for r in revoked if not r.get("shadow_research")] == formal
        assert pages(State.BLOCKED) == [
            r for r in revoked if r.get("shadow_research") or r["state"] == "blocked"
        ]
        assert pages(State.EXPIRED) == [r for r in formal if r["state"] == "expired"]
    assert pages(State.EXPIRED) == [r for r in initial if r["state"] == "expired"]


@pytest.mark.parametrize("prior_formal", [False, True])
def test_shadow_owned_card_evaluation(world: World, prior_formal: bool) -> None:
    # 会让它失败的错误实现：假卡空规则通过授权，清仓未补挂，或用未来余额计算仓位。
    from app.api.v1.candidate_signals import _owned_signal_query, signal_out
    from app.api.v1.instances import instance_out
    from app.cli.seed_shadow_strategies import (
        disable_shadow_strategies,
        enable_shadow_strategies,
    )
    from app.db.tables.accounts import broker_position_snapshots, holdings, trades
    from app.db.tables.signals import plan_drafts
    from app.strategy.cards.preflight import feature_registry
    from app.strategy.cards.source_reviews import load_reviews, persist_reviews
    from app.strategy.runtime import shadow_access
    from app.suggestions.service import summary, view

    code = CODES[0]
    first = DAY - dt.timedelta(days=31)
    _clock(world.monkeypatch, DAY)
    days = [first + dt.timedelta(days=i) for i in range(32)]
    with world.engine.begin() as conn:
        owner, account = _owner(conn)
        if prior_formal:
            formal = _mount(conn, owner, account, code)
            _snapshot(conn, owner)
            daily.analyze(conn, world.settings, owner, DAY, "user", latest_policy(conn))
            original = conn.execute(select(suggestions)).one()
            assert original.status == "active"
            conn.execute(
                update(strategy_instances)
                .where(strategy_instances.c.strategy_version_id == formal)
                .values(status="paused", paused_by="user")
            )
        licence = _owned_licence(conn, owner)
        enable_shadow_strategies(conn, owner)
        registry = feature_registry(
            (ROOT / "docs/strategies/feature_spec.md").read_text()
        )
        persist_reviews(
            conn,
            registry,
            load_reviews(
                registry,
                (ROOT / "docs/strategies/T-R18_source_matrix.yaml").read_text(),
            ),
        )
        conn.execute(
            insert(trading_calendar), [{"date": d, "is_open": True} for d in days[:-2]]
        )
        conn.execute(
            update(trading_calendar).values(
                source="reference", first_seen_at=CLOSE, fetched_at=CLOSE
            )
        )
        conn.execute(
            update(securities)
            .where(securities.c.code == code)
            .values(
                list_date=first,
                list_date_basis="listing",
                master_source="exchange",
                master_as_of=CLOSE,
            )
        )
        for day in days:
            price = 24 if day < DAY else 12
            conn.execute(
                insert(daily_bars).values(
                    code=code,
                    trade_date=day,
                    adj_type="none",
                    source="mairui",
                    source_licence_id=licence,
                    is_suspended=False,
                    open=price,
                    high=price,
                    low=price,
                    close=price,
                    volume=100,
                    amount=100 * price,
                    pre_close=price,
                    fetched_at=dt.datetime.combine(day, dt.time(17, 15), daily.BEIJING),
                )
            )
        conn.execute(
            insert(pipeline_runs).values(
                kind="daily_batch",
                step="daily_bars.fetch",
                run_date=DAY,
                status="ok",
                started_at=CLOSE - dt.timedelta(minutes=15),
                finished_at=CLOSE,
                stats={"user_id": str(owner)},
            )
        )
        seen = CLOSE - dt.timedelta(minutes=14)
        package = persist_jnfh(
            conn,
            owner,
            licence,
            code,
            DAY,
            _json([_event(DAY, first, give=10, send=0)]),
            seen,
        )
        assert persist_hfq(
            conn,
            owner,
            licence,
            code,
            DAY,
            first,
            _json([_bar(day, "24", code) for day in days]),
            seen,
        )
        for i, (side, qty) in enumerate([("buy", 200), ("sell", 100), ("buy", 300)]):
            conn.execute(
                insert(trades).values(
                    user_id=owner,
                    account_id=account,
                    security_code=code,
                    trade_date=first,
                    side=side,
                    quantity=qty,
                    price=24,
                    source="manual",
                    created_at=CLOSE + dt.timedelta(minutes=i - 1),
                )
            )
        conn.execute(
            insert(holdings).values(
                account_id=account,
                security_code=code,
                quantity=100,
                avg_cost=24,
                rebuilt_at=CLOSE,
            )
        )
        for n in (1, 2):
            conn.execute(
                insert(broker_position_snapshots).values(
                    account_id=account,
                    as_of=CLOSE,
                    created_at=CLOSE + dt.timedelta(minutes=n - 1),
                    total_assets_ref=2400 if n == 1 else 0,
                    version_no=n,
                )
            )
    produce_vendor_close(
        world.engine,
        owner=owner,
        licence=licence,
        code=code,
        start=first,
        anchor=DAY,
        package=package,
    )
    cfg = world.settings.model_copy(
        update={"shadow_eval_user_ids": (owner,), "daily_bars_source": "mairui"}
    )
    world.monkeypatch.setattr("app.config.get_settings", lambda: cfg)
    with world.engine.begin() as conn:
        source, _ = prepare_owned_snapshot(conn, owner, DAY, now=CLOSE)
        assert source
        raw = source.items["instruments"][0]
        assert float(raw["position_weight"]["value"]) == 0.5
        assert len(raw["lots"]) == 1 and int(float(raw["lots"][0]["qty"])) == 100
        assert any(
            r["feature_key"] == "f.list_days" and r["value"] == 32
            for r in raw["shadow_scalars"]
        )
        from decimal import Decimal

        from app.aggregates.market_limits import VerifiedLimitDay
        from app.reports.index_regime import IndexRegime, MarketRegime

        with world.monkeypatch.context() as m, conn.begin_nested() as save:
            proof = VerifiedLimitDay(
                Decimal(12),
                Decimal(11),
                Decimal(12),
                Decimal(10),
                DAY,
                1,
                None,
                CLOSE,
                "main",
                Decimal(10),
            )
            m.setattr(
                "app.aggregates.market_limits.verified_limit_days",
                lambda *a, **kw: {code: proof},
            )
            m.setattr(
                "app.reports.index_regime.read",
                lambda *a: IndexRegime(value=MarketRegime.RANGE, available_at=CLOSE),
            )

            def read_raw() -> dict[str, Any]:
                frozen, _ = prepare_owned_snapshot(conn, owner, DAY, now=CLOSE)
                assert frozen
                return frozen.items["instruments"][0]

            vals = {r["feature_key"]: r["value"] for r in read_raw()["shadow_scalars"]}
            assert vals["f.market_regime_idx"] == "range"
            assert (
                vals["f.limit_locked_up"] is True
                and vals["f.limit_locked_down"] is False
            )
            conn.execute(
                insert(broker_position_snapshots).values(
                    account_id=account,
                    version_no=3,
                    as_of=CLOSE,
                    created_at=CLOSE,
                    total_assets_ref=0,
                )
            )
            assert "position_weight" not in read_raw()
            conn.execute(update(holdings).values(rebuilt_at=SLOT))
            assert "entry" not in read_raw()
            conn.execute(
                update(daily_bars)
                .where(daily_bars.c.trade_date == DAY)
                .values(is_suspended=None)
            )
            assert not any(
                r["feature_key"].startswith("f.limit")
                for r in read_raw()["shadow_scalars"]
            )
            save.rollback()
        results = []
        evaluate = daily.evaluate_payload

        def capture(*args: Any, **kwargs: Any) -> Any:
            result = evaluate(*args, **kwargs)
            results.append(result)
            return result

        world.monkeypatch.setattr(daily, "evaluate_payload", capture)
        from sqlalchemy import event
        from sqlalchemy.sql.dml import Insert

        # Set synthetic deadlines on insert, leaving immutable archived rows intact.
        def deadline(conn, stmt, multiparams, params, execution_options):
            if isinstance(stmt, Insert) and stmt.table is candidate_signals:
                stmt = stmt.values(valid_until=SLOT + dt.timedelta(hours=1))
            return stmt, multiparams, params

        event.listen(conn, "before_execute", deadline, retval=True)
        run = daily.strategy_eval(conn, cfg, owner, DAY, "user", latest_policy(conn))
        assert run and len(results) == 6, (
            [r.get("reason") for r in run["receipts"]] if run else []
        )
        assert any(r["state"] == "archived" for r in run["receipts"])
        assert any("f.main_net_20d" in r.get("gaps", []) for r in run["receipts"])
        assert all(r["frame"]["context"]["ctx.cost_price_qfq"] == 12 for r in results)
        assert all(
            r["frame"]["context"]["ctx.position_weight"] * 2 == 1 for r in results
        )
        swing = next(r for r in results if "f.main_net_20d" in r["inputs_missing"])
        assert [
            (r["rule_id"], r["passed"])
            for r in swing["rule_refs"]
            if r["rule_id"] in ("A1", "C2")
        ] == [("A1", None), ("C2", None)]
        assert conn.scalar(select(func.count()).select_from(plan_drafts)) == 0
        assert any(
            any(g["key"] == "f.main_net_20d" for g in signal_out(conn, row)["gaps"])
            for row in conn.execute(
                select(
                    candidate_signals,
                    candidate_signals.c.state.label("effective_state"),
                )
            )
        )
        from app.db.tables.notify import notifications
        from app.db.tables.signals import non_executable_reasons

        assert not conn.scalar(select(func.count()).select_from(notifications))
        if prior_formal:
            assert (
                conn.scalar(select(suggestion_threads.c.current_suggestion_id))
                == original.id
            )
            assert conn.execute(select(suggestions)).one() == original
            assert not conn.scalar(
                select(func.count())
                .select_from(non_executable_reasons)
                .where(non_executable_reasons.c.code == "STRATEGY_CONFLICT")
            )
    from types import SimpleNamespace

    from sqlalchemy import literal

    world.monkeypatch.setattr(
        "app.api.v1.candidate_signals.func",
        SimpleNamespace(statement_timestamp=lambda: literal(SLOT + dt.timedelta(days=2))),
    )
    _check_signal_filters(world, owner, cfg, prior_formal)
    if prior_formal:
        return
    with world.engine.begin() as conn:
        def current():
            return conn.execute(_owned_signal_query(conn, owner)).first()

        sig = current()
        assert sig and signal_out(conn, sig)["shadow_research"]
        inst = conn.execute(
            select(strategy_instances).where(strategy_instances.c.id == sig.instance_id)
        ).one()
        assert instance_out(conn, inst)["shadow_research"]
        assert shadow_access(conn, owner, sig.instance_id, sig.strategy_version_id) == (
            True,
            True,
        )
        sug = conn.execute(select(suggestions)).one()
        assert summary(sug, conn)["actions"][0]["shadow_research"]
        from app.api.v1 import suggestions as api

        assert not shadow_access(
            conn, uuid.uuid4(), sig.instance_id, sig.strategy_version_id
        )[1]
        with world.monkeypatch.context() as m:
            m.setattr("app.config.get_settings", lambda: world.settings)
            assert signal_out(conn, current())["state"] == "blocked"
            assert summary(sug, conn)["executability_status"] == "blocked"
        disable_shadow_strategies(conn, owner)
        assert disable_shadow_strategies(conn, owner) == 0
        assert signal_out(conn, current())["state"] == "blocked"
        assert view(sug, conn)["executability"]["status"] == "blocked"
        assert summary(sug, conn)["executability_status"] == "blocked"

    auth = SimpleNamespace(user_id=owner)
    assert (
        api.detail(sug.id, auth, world.engine)["executability"]["status"] == "blocked"
    )
    assert (
        api.chain(sug.id, auth, world.engine)[0]["executability"]["status"] == "blocked"
    )
    page = SimpleNamespace(limit=10, cursor=None)
    assert (
        api.listing(auth, world.engine, cfg, page)["items"][0]["executability_status"]
        == "blocked"
    )


def test_marked_admin_never_enters_daily_analysis_or_intraday(world: World) -> None:
    # 会让它失败的错误实现：仅按版本拒绝，交接时漏掉实例标记，或允许管理员模拟绕过。
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.cli.seed_shadow_strategies import (
        disable_shadow_strategies,
        enable_shadow_strategies,
    )
    from app.db.tables.notify import notifications
    from app.intraday import engine as intraday
    from app.strategy.runtime import SHADOW_BATCH

    with world.engine.begin() as conn:
        owner, account = _owner(conn, role="admin")
        licence = _owned_licence(conn, owner)
        formal = _mount(conn, owner, account, CODES[0])
        conn.execute(
            update(strategy_instances).values(
                risk_settings_snapshot={"shadow_batch": SHADOW_BATCH}
            )
        )
        enable_shadow_strategies(conn, owner)
        snap = _snapshot(conn, owner)
        daily.analyze(conn, world.settings, owner, DAY, "admin", latest_policy(conn))
        assert _business(conn) == (0, 0, 0)
        assert all(
            not r.get("security_code")
            for r in daily.replay_strategy_eval(
                conn, world.settings, owner, DAY, "admin"
            )["receipts"]
        )
        holder = SimpleNamespace(user_id=owner, id=None, role="admin")
        event = SimpleNamespace(
            input_snapshot_id=snap, strategy_version_id=formal, security_code=CODES[0]
        )
        rows = conn.execute(select(strategy_instances)).all()
        assert intraday.matching(conn, event, holder, rows) == []
        event.strategy_version_id = next(
            i.strategy_version_id for i in rows if i.strategy_version_id != formal
        )
        assert intraday.matching(conn, event, holder, rows) == []
    m = world.monkeypatch
    m.setattr(intraday, "session", lambda *_: True)
    m.setattr(intraday, "universe", lambda *_: {CODES[0]})
    m.setattr(
        intraday,
        "source",
        lambda *_: SimpleNamespace(items={"quote": {"t": SLOT.isoformat()}}),
    )
    evaluate = Mock(side_effect=AssertionError("shadow_intraday_evaluation"))
    m.setattr(intraday, "evaluate", evaluate)
    message = SimpleNamespace(
        licence_id=licence,
        codes=[CODES[0]],
        published_at=SLOT,
        quote_ts_max=SLOT,
        tick_id=SLOT.strftime("%Y%m%dT%H%M%S"),
    )
    assert intraday.compute(world.settings, message) == []
    evaluate.assert_not_called()
    assert world.redis.llen(jobs.QUEUE_KEY) == 0
    with world.engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(notifications)) == 0
        assert disable_shadow_strategies(conn, owner) == 2
        assert (
            conn.scalar(
                select(strategy_instances.c.status).where(
                    strategy_instances.c.strategy_version_id == formal
                )
            )
            == "active"
        )
