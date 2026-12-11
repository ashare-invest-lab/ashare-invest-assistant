"""Physical PG wait, transaction and publication boundaries for fictional C2 inputs."""

# ruff: noqa: F811 - imported pytest fixtures
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from queue import Queue
from threading import Event
from time import monotonic, sleep
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from app.db.tables.market import raw_payloads
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import (
    MAIRUI,
    OBSERVATION_STEP,
    RULING_STEP,
    lock_observation,
    observation_scope_key,
)
from app.ingest.horizon_vendor_inputs import VendorPackage
from app.marketdata import daily_snapshot as owned
from app.reports import adjustments
from sqlalchemy import Connection, Engine, event, func, select, text
from sqlalchemy.exc import IntegrityError

from tests.backend.unit.test_daily_adjustment_s1_pg import produce, record, snapshot
from tests.backend.unit.test_horizon_vendor_c2_pg import (
    CODE,
    D1,
    D2,
    LICENCE,
    OWNER,
    _clock,
    _persist_zero,
    _versions,
    af,
    daily,
    pg_world,  # noqa: F401
    publication,
    stamp,
    world,  # noqa: F401
)

CUTOVER = stamp(D2, 30)
COMMIT_LOCK = 9941211
RUNS = pipeline_runs.c


@dataclass(frozen=True)
class PgClock:
    physical_cutoff: datetime

    def stamp(self, conn: Connection) -> datetime:
        # Move the date to the fictional trading day while keeping real PG elapsed time.
        return CUTOVER + (_db_now(conn) - self.physical_cutoff)

    def wait_for_cutoff(self, conn: Connection) -> None:
        conn.execute(select(func.pg_sleep_until(self.physical_cutoff)))
        assert self.stamp(conn) >= CUTOVER


def _db_now(conn: Connection) -> datetime:
    return cast(datetime, conn.scalar(select(func.clock_timestamp())))


def _real_clock(engine: Engine, mp: pytest.MonkeyPatch) -> PgClock:
    with engine.connect() as conn:
        clock = PgClock(_db_now(conn) + timedelta(seconds=3))
    mp.setattr(af, "_persisted_at", clock.stamp)
    mp.setattr(publication, "_seen_committed_at", clock.stamp)
    return clock


def _produce(engine: Engine, package: VendorPackage) -> UUID:
    return daily.produce_vendor_close(
        engine, owner=OWNER, licence=LICENCE, code=CODE, start=D1, anchor=D2, package=package,
    )


def _blocked_by(conn: Connection, waiting: int, blocker: int) -> None:
    deadline = monotonic() + 3
    while monotonic() < deadline:
        if blocker in conn.scalar(select(func.pg_blocking_pids(waiting))):
            return
        sleep(0.01)
    pytest.fail("expected a physical PostgreSQL lock wait")


def _witness_count(conn: Connection) -> int:
    return conn.execute(select(func.count()).where(RUNS.step == publication.PUBLICATION_STEP)
                        ).scalar_one()


def _retained_observation(conn: Connection, original: VendorPackage) -> None:
    assert conn.scalar(select(raw_payloads.c.status).where(raw_payloads.c.id == original.id)
                       ) == "200:processed"
    assert conn.scalar(select(func.count()).where(
        RUNS.step == OBSERVATION_STEP, RUNS.status == "ok",
        RUNS.stats["scope_key"].astext == observation_scope_key(OWNER, MAIRUI, CODE, LICENCE),
    )) == 1


def _selection(conn: Connection, expected: UUID | None) -> owned.DailySource:
    source, issues = owned.prepare_owned_snapshot(conn, OWNER, D2, now=CUTOVER)
    assert source is not None and issues == () and source.known_events is not None
    assert source.known_events["eligible_version_ids"] == ([str(expected)] if expected else [])
    (instrument,) = source.items["instruments"]
    proof = instrument.get("report_adjustment")
    if expected is None:
        assert proof is None
    else:
        assert proof["version_id"] == str(expected)
    return source


def test_second_transaction_lock_wait_crosses_cutoff_and_report_does_not_wait(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    clock = _real_clock(world, monkeypatch)
    about_to_lock, peer_holds = Event(), Event()
    waiting: Queue[int] = Queue()
    calls, original = 0, daily._transaction_gates

    def gates(conn: Connection) -> None:
        nonlocal calls
        original(conn)
        calls += 1
        if calls == 2:
            about_to_lock.set()
            assert peer_holds.wait(2)
            waiting.put(conn.execute(select(func.pg_backend_pid())).scalar_one())
            conn.execute(select(func.pg_sleep_until(clock.physical_cutoff - timedelta(seconds=1))))

    monkeypatch.setattr(daily, "_transaction_gates", gates)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(_produce, world, package)
        assert about_to_lock.wait(3)
        with world.begin() as blocker, world.begin() as observer:
            lock_observation(blocker, OWNER, MAIRUI, CODE, LICENCE)
            peer_holds.set()
            _blocked_by(observer, waiting.get(timeout=2), blocker.scalar(select(func.pg_backend_pid())))
            assert clock.stamp(observer) < CUTOVER
            observer.execute(text("SET LOCAL lock_timeout = '250ms'"))
            _retained_observation(observer, package)
            _selection(observer, None)
            clock.wait_for_cutoff(blocker)
        with pytest.raises(ValueError, match="^derivation_outside_cutoff$"):
            result.result(timeout=5)
    with world.connect() as conn:
        assert _versions(conn, "adjust_factor") == []
        assert _witness_count(conn) == 0
        _retained_observation(conn, package)


def _defer_commit(engine: Engine, publication_row: bool) -> None:
    table, condition = (
        ("app.pipeline_runs", "NEW.step = 'daily_adjustment.publication'")
        if publication_row else ("app.horizon_input_versions", "NEW.kind = 'adjust_factor'")
    )
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            CREATE FUNCTION app.fixture_wait_for_release() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_advisory_xact_lock(9941211);
                RETURN NEW;
            END
            $$
        """)
        conn.exec_driver_sql(f"""
            CREATE CONSTRAINT TRIGGER fixture_wait_for_release
            AFTER INSERT ON {table} DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW WHEN ({condition}) EXECUTE FUNCTION app.fixture_wait_for_release()
        """)


@pytest.mark.parametrize("old_head", [False, True])
def test_first_freeze_after_physical_late_commit_uses_only_published_head(
    world: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old_head: bool,
) -> None:
    old = produce(world, monkeypatch, D2, snapshot(tmp_path / "gbbq", D2, [record(D2)]),
                  start=D1) if old_head else None
    assert (old is not None) == old_head
    _clock(monkeypatch)
    package = _persist_zero(world)
    _defer_commit(world, publication_row=False)
    clock = _real_clock(world, monkeypatch)
    worker: Queue[int] = Queue()
    checked: list[datetime] = []
    entries = 0
    transaction_gates = daily._transaction_gates

    def report_pid(conn: Connection) -> None:
        nonlocal entries
        transaction_gates(conn)
        entries += 1
        if entries == 2:
            worker.put(conn.execute(select(func.pg_backend_pid())).scalar_one())

    def sampled(conn: Connection) -> datetime:
        now = clock.stamp(conn)
        checked.append(now)
        return now

    monkeypatch.setattr(daily, "_transaction_gates", report_pid)
    monkeypatch.setattr(af, "_persisted_at", sampled)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with world.begin() as blocker, world.connect() as observer:
            blocker.execute(select(func.pg_advisory_xact_lock(COMMIT_LOCK)))
            result = pool.submit(_produce, world, package)
            pid = worker.get(timeout=2)
            _blocked_by(observer, pid, blocker.scalar(select(func.pg_backend_pid())))
            assert observer.scalar(text(
                "SELECT query = 'COMMIT' FROM pg_stat_activity WHERE pid = :pid"
            ), {"pid": pid})
            assert checked[-1] < CUTOVER
            assert {row.id for row in _versions(observer, "adjust_factor")} == ({old} if old else set())
            clock.wait_for_cutoff(blocker)
        with pytest.raises(ValueError, match="^derivation_outside_cutoff$"):
            result.result(timeout=5)
    with world.connect() as conn:
        late, = (row for row in _versions(conn, "adjust_factor") if row.id != old)
        assert late.supersedes_id == old
        assert late.available_at < CUTOVER
        assert _witness_count(conn) == 0
        _retained_observation(conn, package)
        _selection(conn, old)


@pytest.mark.parametrize("point", ["after_insert", "after_pin"])
def test_real_elapsed_cutoff_before_commit_rolls_back_transaction_two(
    world: Engine, monkeypatch: pytest.MonkeyPatch, point: str,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    with world.connect() as conn:
        initial_pins = set(conn.execute(select(raw_payloads.c.id, raw_payloads.c.pinned)))
    clock = _real_clock(world, monkeypatch)
    if point == "after_insert":
        store = af._store

        def delayed(*args: Any, **kwargs: Any) -> UUID:
            ident = store(*args, **kwargs)
            with world.connect() as observer:
                assert _versions(observer, "adjust_factor") == []
                clock.wait_for_cutoff(observer)
            return ident

        monkeypatch.setattr(af, "_store", delayed)

    def after_pin(
        conn: Connection, cursor: Any, statement: str, parameters: Any,
        context: Any, executemany: bool,
    ) -> None:
        if point == "after_pin" and statement.startswith("UPDATE market.raw_payloads SET pinned"):
            with world.connect() as observer:
                clock.wait_for_cutoff(observer)

    event.listen(world, "after_cursor_execute", after_pin)
    try:
        with pytest.raises(ValueError, match="^derivation_outside_cutoff$"):
            _produce(world, package)
    finally:
        event.remove(world, "after_cursor_execute", after_pin)
    with world.connect() as conn:
        assert _versions(conn, "adjust_factor") == [] and _witness_count(conn) == 0
        assert _versions(conn, "daily_bar") == []
        assert conn.scalar(select(func.count()).where(RUNS.step == RULING_STEP)) == 0
        assert set(conn.execute(select(raw_payloads.c.id, raw_payloads.c.pinned))) == initial_pins
        _retained_observation(conn, package)


@pytest.mark.parametrize("failure", ["wrong_identity", "insert_failure", "late_sample"])
def test_publication_failure_keeps_commit_and_refuses_first_freeze(
    world: Engine, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    clock = _real_clock(world, monkeypatch)
    if failure == "wrong_identity":
        publish = daily.publish_committed

        def wrong(engine: Engine, **identity: Any) -> bool:
            return publish(engine, **(identity | {"user_id": uuid4()}))

        monkeypatch.setattr(daily, "publish_committed", wrong)
    elif failure == "insert_failure":
        with world.begin() as conn:
            conn.exec_driver_sql("""
                CREATE FUNCTION app.fixture_reject_publication() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'fictional publication failure' USING ERRCODE = '23514';
                END
                $$
            """)
            conn.exec_driver_sql("""
                CREATE TRIGGER fixture_reject_publication BEFORE INSERT ON app.pipeline_runs
                FOR EACH ROW WHEN (NEW.step = 'daily_adjustment.publication')
                EXECUTE FUNCTION app.fixture_reject_publication()
            """)
    else:
        def sample_late(conn: Connection) -> datetime:
            clock.wait_for_cutoff(conn)
            return clock.stamp(conn)

        monkeypatch.setattr(publication, "_seen_committed_at", sample_late)

    if failure == "insert_failure":
        with pytest.raises(IntegrityError) as raised:
            _produce(world, package)
        assert raised.value.orig.sqlstate == "23514"
    else:
        with pytest.raises(ValueError, match="^derivation_outside_cutoff$"):
            _produce(world, package)
    with world.connect() as conn:
        assert len(_versions(conn, "adjust_factor")) == 1 and _witness_count(conn) == 0
        _retained_observation(conn, package)
        _selection(conn, None)


def test_late_visible_publication_does_not_fill_an_existing_snapshot(
    world: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock(monkeypatch)
    package = _persist_zero(world)
    _defer_commit(world, publication_row=True)
    clock = _real_clock(world, monkeypatch)
    sample: Queue[int] = Queue()

    def seen(conn: Connection) -> datetime:
        now = clock.stamp(conn)
        assert now < CUTOVER
        sample.put(conn.execute(select(func.pg_backend_pid())).scalar_one())
        return now

    monkeypatch.setattr(publication, "_seen_committed_at", seen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with world.begin() as blocker:
            blocker.execute(select(func.pg_advisory_xact_lock(COMMIT_LOCK)))
            result = pool.submit(_produce, world, package)
            with world.begin() as observer:
                _blocked_by(observer, sample.get(timeout=2), blocker.scalar(select(func.pg_backend_pid())))
                assert len(_versions(observer, "adjust_factor")) == 1 and _witness_count(observer) == 0
                before = _selection(observer, None)
                owned.store_owned_snapshot(observer, OWNER, before)
            clock.wait_for_cutoff(blocker)
        ident = result.result(timeout=5)
    with world.begin() as conn:
        assert _witness_count(conn) == 1
        after = _selection(conn, ident)
        assert before.id != after.id
        proofless = before.items["instruments"][0]
        assert adjustments.frozen_factors(
            conn, OWNER, CODE, D2, CUTOVER, proofless, allowed_ids=set(),
        ) == []
        assert owned._existing_owned_snapshot(conn, OWNER, before)
