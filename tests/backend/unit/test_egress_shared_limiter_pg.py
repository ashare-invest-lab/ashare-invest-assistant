"""Shared egress with an isolated PostgreSQL clock seam and counted fictional wire."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from dataclasses import replace
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace

import pytest
import redis
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import data_licence_events, mairui_egress_limits, user_data_licences
from app.db.tables.market import trading_calendar
from app.db.tables.users import users
from app.ingest import egress, egress_limiter as limiter
from app.ingest.core import IngestCore
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import create_engine, insert, select, update

from tests.backend.unit.test_daily_bars_consumer_c2 import DAY
from tests.backend.unit.test_daily_bars_consumer_c2 import GRANT as C2_GRANT
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401

NOW = dt.datetime.combine(DAY, dt.time(11), dt.UTC)
OPEN = dt.datetime.combine(DAY, dt.time(6, 59), dt.UTC)
GRANT = replace(C2_GRANT, end=NOW + dt.timedelta(days=1))
CALENDAR = "/base/calendar/"
HISTORY = "/hsstock/history/999991.SH/d/n/"
FULL = "/hsstock/history/full/999991.SH/"
INDEX_FULL = "/hsindex/history/full/999992.SH/"
REALTIME = "/hsrl/ssjy_more/999991.SH/"
FACTOR_BATCH = "/factor/batch/"
OTHER_USER, OTHER_LICENCE = uuid.UUID(int=8102), uuid.UUID(int=8103)
MICROSECOND = dt.timedelta(microseconds=1)
SLOT = dt.timedelta(milliseconds=12)
PAUSE_KEY = "test:egress-shared-limiter:paused"
REAL_GET = egress.mairui_get


def _seed_licence(conn, ident, owner):
    conn.execute(insert(user_data_licences).values(
        id=ident, user_id=owner, seal_key_version=1, ciphertext=ident.bytes,
        licence_hmac=ident.bytes, status="active", tier="diamond",
    ))


@pytest.fixture
def shared(c2_world, redis_url, monkeypatch):  # noqa: F811 - fixture forwarding
    world = c2_world
    world.clock = NOW
    world.stop = world.root / "STOP"
    world.halt = world.root / "HALTED"
    world.calls = []
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA ops")
        conn.exec_driver_sql("DROP TABLE app.user_data_licence_status")
        for table in (user_data_licences, data_licence_events, mairui_egress_limits):
            table.create(conn)
        conn.exec_driver_sql(
            "CREATE VIEW app.user_data_licence_status AS "
            "SELECT id,user_id,tier,status,expires_on,deleted_at,paused_until,"
            "per_minute_limit_override FROM app.user_data_licences"
        )
        conn.execute(insert(users).values(
            id=OTHER_USER, username="fictional_peer", display_name="fictional",
            role="user", status="approved", password_hash="unusable",
        ))
        _seed_licence(conn, GRANT.licence_id, GRANT.user_id)
        _seed_licence(conn, OTHER_LICENCE, OTHER_USER)
    monkeypatch.setattr(limiter, "_clock", lambda _: world.clock)
    monkeypatch.setattr(egress, "mairui_get", REAL_GET)
    monkeypatch.setattr(egress, "MAX_SLOT_WAIT_S", 0)
    monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(
        redis_url=redis_url, health_check_timeout_s=1, ingest_paused_key=PAUSE_KEY,
    ))
    world.redis_url = redis_url
    world.core = IngestCore(Settings(_env_file=None).business.ingest.licences, engine=world.engine)
    with redis.Redis.from_url(redis_url) as client:
        world.redis = client
        try:
            yield world
        finally:
            client.delete(PAUSE_KEY)


def _run(world, *, path=CALENDAR, priority=Priority.P1, other=False, reply=(200, []),
         lease=None, before_send=None):
    def wire(path, _credential):
        world.calls.append((world.clock, path, priority, other))
        return reply

    def call(held):
        return egress.mairui_get(
            lease=held, core=world.core, engine=world.engine,
            licence_id=OTHER_LICENCE if other else GRANT.licence_id,
            user_id=OTHER_USER if other else GRANT.user_id, path=path,
            secret="synthetic", priority=priority, clock=lambda: world.clock,
            stop=world.stop, halt=world.halt, transport=wire, before_send=before_send,
        )

    if lease is not None:
        return call(lease)
    with egress.single_egress(world.engine) as held:
        assert held is not None
        return call(held)


def test_competing_certificate_counts_and_cold_start_peak(shared, capsys):
    """At each instant both independent connections want a slot; only one may send."""
    world = shared
    first, second = world.engine, create_engine(world.engine.url)
    sends = []
    try:
        for index in range(5000):
            world.clock = NOW + index * SLOT
            engines = (first, second) if index % 2 == 0 else (second, first)
            owners = (GRANT.licence_id, OTHER_LICENCE)
            actor = index % 2
            config = {
                "shared_per_minute": world.core.cfg.shared_per_minute,
                "history_full_per_minute": world.core.cfg.history_full_per_minute,
            }
            with egress.single_egress(engines[0]) as issued:
                assert issued is not None
                ticket = limiter.reserve(
                    engines[0], owners[actor], 5000, CALENDAR, **config,
                    history_per_minute=world.core.cfg.history_per_minute if actor == 0 else None,
                )
                assert isinstance(ticket, limiter.Slot)
                sends.append((world.clock, actor))
                limiter.settle(engines[0], ticket)
            with egress.single_egress(engines[1]) as issued:
                assert issued is not None
                denied = limiter.reserve(engines[1], owners[1 - actor], 5000, CALENDAR, **config)
                assert isinstance(denied, limiter.Wait) and denied.until == world.clock + SLOT
        with egress.single_egress(second) as issued:
            assert issued is not None
            world.clock = NOW + limiter.WINDOW - MICROSECOND
            within_window = limiter.reserve(second, owners[0], 5000, CALENDAR, **config)
            assert isinstance(within_window, limiter.Wait)
            assert within_window.until == NOW + limiter.WINDOW
            world.clock += MICROSECOND
            at_boundary = limiter.reserve(second, owners[0], 5000, CALENDAR, **config)
            assert isinstance(at_boundary, limiter.Slot)
            sends.append((world.clock, 0))
            limiter.settle(second, at_boundary)
    finally:
        second.dispose()
    times = [stamp for stamp, _ in sends]
    rolling_max = 0
    left = 0
    for stamp, right in zip(times, range(len(times)), strict=True):
        while times[left] <= stamp - limiter.WINDOW:
            left += 1
        rolling_max = max(rolling_max, right - left + 1)
    cold_first_second = sum(stamp < NOW + dt.timedelta(seconds=1) for stamp in times)
    assert cold_first_second == 84 and rolling_max == 5000
    assert min(right - left for left, right in zip(times, times[1:], strict=False)) == SLOT
    counts = [sum(actor == i for _, actor in sends) for i in range(2)]
    assert counts == [2501, 2500]
    assert sum(actor == 0 and stamp < NOW + limiter.WINDOW for stamp, actor in sends) <= 3000
    with capsys.disabled():
        print(f"synthetic sends={len(times)} first_1s={cold_first_second} "
              f"rolling_60s_max={rolling_max} actor_counts={counts} request_5001_before_expiry=denied")


def test_history_request_3001_yields_while_routine_still_has_capacity(shared, capsys):
    world = shared
    config = dict(shared_per_minute=5000, history_per_minute=3000, history_full_per_minute=60)
    history_gap = dt.timedelta(milliseconds=20)
    with egress.single_egress(world.engine) as lease:
        assert lease is not None
        for index in range(3000):
            world.clock = NOW + index * history_gap
            slot = limiter.reserve(world.engine, GRANT.licence_id, 5000, HISTORY, **config)
            assert isinstance(slot, limiter.Slot)
            limiter.mark_wire(world.engine, slot)
            limiter.settle(world.engine, slot)

        world.clock = NOW + limiter.WINDOW - MICROSECOND
        with pytest.raises(egress.EgressDenied, match="shared_rate_limited") as too_early:
            _run(world, lease=lease, path=HISTORY, priority=Priority.P2, other=True)
        assert too_early.value.until == NOW + limiter.WINDOW
        assert _run(world, lease=lease, priority=Priority.P1, other=True).signal == Signal.OK
        assert len(world.calls) == 1
        with world.engine.connect() as conn:
            rows = dict(conn.execute(select(
                mairui_egress_limits.c.scope,
                mairui_egress_limits.c.http_attempts,
            )).all())
        assert rows[limiter.HISTORY] == 3000 and rows[limiter.PROVIDER] == 3001
    with capsys.disabled():
        print("history_60s=3000 request_3001_before_expiry=denied routine_after_denial=sent")


def test_weighted_wire_keeps_distinct_http_and_quota_counts(shared):
    world = shared
    world.core.cfg = world.core.cfg.model_copy(update={"shared_per_minute": 9})
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited"):
        _run(world, path=FACTOR_BATCH)
    assert world.calls == []

    world.core.cfg = world.core.cfg.model_copy(update={"shared_per_minute": 10})
    assert _run(world, path=FACTOR_BATCH).signal == Signal.OK
    world.clock = NOW + limiter.WINDOW - MICROSECOND
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited"):
        _run(world, other=True)
    world.clock += MICROSECOND
    assert _run(world, other=True).signal == Signal.OK
    with world.engine.connect() as conn:
        counts = {
            scope: (http, units) for scope, http, units in conn.execute(select(
                mairui_egress_limits.c.scope, mairui_egress_limits.c.http_attempts,
                mairui_egress_limits.c.quota_units,
            ))
        }
    assert counts[limiter.PROVIDER] == (2, 11)
    assert counts[FACTOR_BATCH] == (1, 10)
    assert len(world.calls) == 2


def test_full_egress_fake_wire_first_second(shared):
    world = shared
    for index in range(84):
        world.clock = NOW + index * SLOT
        assert _run(world, other=index % 2 == 1).signal == Signal.OK
    world.clock = NOW + dt.timedelta(seconds=1) - MICROSECOND
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited"):
        _run(world)
    assert len(world.calls) == 84
    assert [sum(entry[3] == actor for entry in world.calls) for actor in (False, True)] == [42, 42]


def test_request_boundary_gives_way_to_realtime_and_routine(shared):
    world = shared
    world.clock = OPEN
    with pytest.raises(egress.EgressDenied, match="higher_priority_pending") as afternoon:
        _run(world, path=HISTORY, priority=Priority.P2)
    assert afternoon.value.until == dt.datetime.combine(DAY, dt.time(7), dt.UTC)
    assert _run(world, path=REALTIME, priority=Priority.P0).signal == Signal.OK
    world.clock = NOW
    with egress.single_egress(world.engine) as held:
        assert held is not None
        assert _run(world, lease=held, path=HISTORY, priority=Priority.P2).signal == Signal.OK
        world.clock += SLOT
        with world.engine.begin() as conn:
            assert enqueue(
                conn, trade_date=DAY, user_id=GRANT.user_id, grant_reader=lambda _: GRANT,
                now=NOW,
            ) == 1
        with pytest.raises(egress.EgressDenied, match="higher_priority_pending"):
            _run(world, lease=held, path=HISTORY, priority=Priority.P2)
    assert _run(world, path=CALENDAR, priority=Priority.P1).signal == Signal.OK
    world.clock += SLOT
    with world.engine.begin() as conn:
        conn.execute(update(outbox).values(status="done"))
    assert _run(world, path=HISTORY, priority=Priority.P2, other=True).signal == Signal.OK
    assert [(path, priority) for _, path, priority, _ in world.calls] == [
        (REALTIME, Priority.P0), (HISTORY, Priority.P2), (CALENDAR, Priority.P1),
        (HISTORY, Priority.P2),
    ]


def test_runtime_limit_changes_apply_on_next_request(shared):
    world = shared
    assert _run(world).signal == Signal.OK
    world.core.cfg = world.core.cfg.model_copy(update={"shared_per_minute": 1200})
    world.clock += SLOT
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited") as early:
        _run(world, other=True)
    assert early.value.until == NOW + dt.timedelta(milliseconds=50)
    world.clock = early.value.until
    world.core.cfg = world.core.cfg.model_copy(update={"history_full_per_minute": 30})
    assert _run(world, path=FULL).signal == Signal.OK
    world.clock += dt.timedelta(seconds=1)
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited") as full_early:
        _run(world, path=FULL, other=True)
    assert full_early.value.until == world.clock + dt.timedelta(seconds=1)


def test_per_interface_and_certificate_cap_bind_the_shared_attempt(shared):
    world = shared
    with world.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(
            user_data_licences.c.id == GRANT.licence_id,
        ).values(per_minute_limit_override=120))
    assert _run(world, path=FULL).signal == Signal.OK
    world.clock += SLOT
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited") as same_licence:
        _run(world)
    assert same_licence.value.until == NOW + dt.timedelta(milliseconds=500)
    with pytest.raises(egress.EgressDenied, match="shared_rate_limited") as other_licence:
        _run(world, path=FULL, other=True)
    assert other_licence.value.until == NOW + dt.timedelta(seconds=1)
    assert _run(world, path=INDEX_FULL, other=True).signal == Signal.OK
    world.clock += SLOT
    assert _run(world, other=True).signal == Signal.OK
    world.clock = NOW + dt.timedelta(seconds=1)
    assert _run(world, path=FULL, other=True).signal == Signal.OK
    assert [path for _, path, _, _ in world.calls] == [FULL, INDEX_FULL, CALENDAR, FULL]


@pytest.mark.parametrize(("status", "body"), [(200, {"code": 103}), (429, None)])
def test_provider_stop_persists_before_other_certificate_can_send(shared, status, body):
    world = shared
    reply = _run(world, reply=(status, body))
    assert reply.signal == Signal.IP_LIMITED
    world.clock += SLOT
    world.core = IngestCore(Settings(_env_file=None).business.ingest.licences, engine=world.engine)
    with pytest.raises(egress.EgressDenied, match="shared_pause"):
        _run(world, path=REALTIME, priority=Priority.P0, other=True)
    with world.engine.connect() as conn:
        persisted = conn.scalar(select(mairui_egress_limits.c.paused_until)
                                .where(mairui_egress_limits.c.scope == limiter.PROVIDER))
    assert persisted == NOW + dt.timedelta(seconds=world.core.cfg.ip_limited_pause_s)
    assert len(world.calls) == 1


def test_operator_pause_shared_halt_and_unavailable_store_send_zero(shared, monkeypatch):
    world = shared
    world.redis.set(PAUSE_KEY, "1")
    with pytest.raises(egress.EgressDenied, match="shared_pause"):
        _run(world)
    assert world.redis.exists(PAUSE_KEY) == 1
    world.redis.delete(PAUSE_KEY)
    global_halt = world.halt.with_name("mairui-daily.HALTED")
    global_halt.write_text("fictional")
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        _run(world)
    assert global_halt.read_text() == "fictional"
    global_halt.unlink()

    def unavailable(*_args, **_kwargs):
        raise redis.ConnectionError("fictional failure")

    with monkeypatch.context() as patch:
        patch.setattr(egress, "_operator_redis", unavailable)
        with pytest.raises(egress.EgressDenied, match="shared_limiter_unavailable"):
            _run(world)
    with world.engine.begin() as conn:
        mairui_egress_limits.drop(conn)
    with pytest.raises(egress.EgressDenied, match="shared_limiter_unavailable"):
        _run(world)
    assert world.calls == []


def test_pause_raised_by_last_presend_check_sends_zero(shared):
    world = shared
    with pytest.raises(egress.EgressDenied, match="shared_pause"):
        _run(world, before_send=lambda: world.redis.set(PAUSE_KEY, "1"))
    assert world.calls == [] and world.redis.exists(PAUSE_KEY) == 1
    with world.engine.connect() as conn:
        assert conn.scalar(select(mairui_egress_limits.c.http_attempts)
                           .where(mairui_egress_limits.c.scope == limiter.PROVIDER)) == 0


def _process_send(url, root, when, result, linger=False, crash=False):
    """Independent process: leave a real PG lease behind while the parent kills it."""
    engine = create_engine(url)
    limiter._clock = lambda _: when
    egress.MAX_SLOT_WAIT_S = 0
    egress.get_settings = lambda: SimpleNamespace(redis_url=None)
    core = IngestCore(Settings(_env_file=None).business.ingest.licences, engine=engine)
    with egress.single_egress(engine) as lease:
        if lease is None:
            result.send("busy")
            return

        def wire(_path, _credential):
            result.send("wire")
            if crash:
                os._exit(9)
            return 200, []

        try:
            egress.mairui_get(
                lease=lease, core=core, engine=engine, licence_id=GRANT.licence_id,
                user_id=GRANT.user_id, path=CALENDAR, secret="fictional", priority=Priority.P1,
                clock=lambda: when, stop=Path(root) / "STOP", halt=Path(root) / "HALT",
                transport=wire,
            )
        except egress.EgressDenied as exc:
            result.send(exc.code)
        else:
            result.send("settled")
        if linger:
            result.recv()
    engine.dispose()


def _read(pipe):
    assert pipe.poll(10), "fake-wire worker did not report"
    return pipe.recv()


def test_independent_process_contention_and_restart_preserve_allowance(shared, monkeypatch):
    world = shared
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    ctx = get_context("spawn")
    procs, pipes = [], []

    def start(when, *, linger=False, crash=False):
        parent, child = ctx.Pipe()
        process = ctx.Process(
            target=_process_send, args=(world.engine.url, world.root, when, child, linger, crash),
        )
        process.start()
        child.close()
        procs.append(process)
        pipes.append(parent)
        return process, parent

    try:
        first, pipe = start(NOW, linger=True)
        assert [_read(pipe), _read(pipe)] == ["wire", "settled"]
        _, blocked = start(NOW)
        assert _read(blocked) == "busy"
        first.terminate()
        first.join(5)
        assert not first.is_alive()
        _, retried = start(NOW + SLOT - MICROSECOND)
        assert _read(retried) == "shared_rate_limited"
        failed, uncertain = start(NOW + SLOT, crash=True)
        assert _read(uncertain) == "wire"
        failed.join(5)
        assert failed.exitcode == 9
        _, stopped = start(NOW + 2 * SLOT)
        assert _read(stopped) == "shared_pause"
        resumed, after = start(NOW + 2 * SLOT + limiter.WINDOW)
        assert [_read(after), _read(after)] == ["wire", "settled"]
        resumed.join(5)
        assert resumed.exitcode == 0
        with world.engine.connect() as conn:
            counted = conn.execute(
                select(mairui_egress_limits.c.http_attempts, mairui_egress_limits.c.quota_units)
                .where(mairui_egress_limits.c.scope == limiter.PROVIDER)
            ).one()
        assert counted == (3, 3)
    finally:
        for process in procs:
            if process.is_alive():
                process.terminate()
            process.join(5)
        for pipe in pipes:
            pipe.close()
