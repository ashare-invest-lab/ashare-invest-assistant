"""Licensed adjustment admission with real PG, scheduler and limiter, and fake HTTPS."""

# ruff: noqa: F811 - imported pytest fixtures
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.client import IncompleteRead
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import daily_bars, raw_payloads, securities
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import adjustment_sources, daily_lists, egress
from app.ingest import egress_limiter as pacing
from app.ingest import horizon_vendor_batch as batch
from app.ingest import horizon_vendor_schedule as schedule
from app.ingest.core import Call, IngestCore
from app.ingest.state import Priority
from sqlalchemy import Connection, Engine, delete, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from tests.backend.unit.test_horizon_vendor_c2_pg import (
    CODE,
    D1,
    D2,
    FETCHED,
    LICENCE,
    OWNER,
    PREV,
    _bar,
    _json,
    _persist_zero,
    _versions,
    af,
    persist_hfq,
    persist_jnfh,
    pg_world,  # noqa: F401
    publication,
    stamp,
    world,  # noqa: F401
)

PROVIDER = mairui_egress_limits.c
DAYS = (PREV, D1, D2)


@dataclass
class Wire:
    core: IngestCore
    now: datetime
    connect: Mock = field(default_factory=Mock)
    send: Mock = field(default_factory=Mock)
    response: Mock = field(default_factory=Mock)
    after_charge: Mock = field(default_factory=Mock)
    refunds: list[bool] = field(default_factory=list)
    priorities: list[Priority] = field(default_factory=list)

    def clock(self) -> datetime:
        return self.now

    def wait(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)

    def source(self, *args: Any, priority: Priority) -> adjustment_sources.MairuiAdjustmentSource:
        self.priorities.append(priority)
        return adjustment_sources.MairuiAdjustmentSource(*args, priority=priority)


@pytest.fixture
def wire(world: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Wire:
    state = Wire(IngestCore(Settings(_env_file=None).business.ingest.licences, engine=world),
                 stamp(D2, 25))
    raw = Mock(connect=state.connect)
    response = Mock(status=200, length=0)
    response.read.return_value = b"[]"
    state.response.return_value = response
    https = Mock(request=state.send, getresponse=state.response)
    socket = SimpleNamespace(
        AF_INET=2, SOCK_STREAM=1, socket=Mock(return_value=raw),
        getaddrinfo=Mock(return_value=[(2, 1, 0, "", ("192.0.2.1", 443))]),
    )
    monkeypatch.setattr(egress, "socket", socket)
    monkeypatch.setattr(
        egress, "ssl", SimpleNamespace(create_default_context=Mock(), SSLSocket=object),
    )
    monkeypatch.setattr(egress.http.client, "HTTPSConnection", Mock(return_value=https))
    monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(redis_url=None))
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value="fixture-only"))
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared.HALTED")
    monkeypatch.setattr(adjustment_sources.daily_bars, "HALT", tmp_path / "listed.HALTED")
    monkeypatch.setattr(adjustment_sources.daily_bars, "ROUTINE_HALT", tmp_path / "routine.HALTED")
    monkeypatch.setattr(pacing, "_clock", lambda _: state.now)
    monkeypatch.setattr(af, "_persisted_at", lambda _: state.now)
    monkeypatch.setattr(publication, "_seen_committed_at", lambda _: state.now)
    mark, settle = pacing.mark_wire, pacing.settle

    def charged(engine: Engine, slot: pacing.Slot) -> None:
        mark(engine, slot)
        state.after_charge()

    def settled(
        engine: Engine, slot: pacing.Slot, *,
        stop_for: timedelta | None = None, authorization_refused: bool = False,
    ) -> None:
        settle(engine, slot, stop_for=stop_for, authorization_refused=authorization_refused)
        state.refunds.append(authorization_refused)

    monkeypatch.setattr(pacing, "mark_wire", charged)
    monkeypatch.setattr(pacing, "settle", settled)
    return state


def _ready(conn: Connection) -> None:
    conn.execute(insert(pipeline_runs).values(
        kind="daily_batch", step="daily_bars.fetch", status="partial", run_date=D2,
        started_at=stamp(D2, 14), finished_at=stamp(D2, 16), stats={"user_id": str(OWNER)},
    ))


def _enqueue(conn: Connection, status: str, *, plan_code: str | None = None) -> UUID:
    stats: dict[str, object] = {"user_id": str(OWNER)}
    if plan_code is not None:
        stats = {**stats, "plan": [[plan_code, D2.isoformat(), D2.isoformat()]]}
    run = conn.scalar(insert(pipeline_runs).values(
        kind="daily_batch", step="daily_bars.fetch", status="running", run_date=D2,
        started_at=stamp(D2, 12), stats=stats,
    ).returning(pipeline_runs.c.id))
    return conn.execute(insert(outbox).values(
        pipeline_run_id=run, idempotency_key=f"{OWNER}:{D2}:None:daily:1",
        kind="mairui_daily_bars", trade_date=D2, user_id=OWNER, batch_kind="daily", batch_seq=1,
        source_licence_id=LICENCE, receipt_id=uuid4(), receipt_digest="a" * 64, status=status,
        created_at=stamp(D2, 15),
    ).returning(outbox.c.id)).scalar_one()


def _phase(engine: Engine, wire: Wire, phase: batch.Phase = "close") -> batch.PhaseContext:
    deadline = batch._at(D2, 17, 28, 30) if phase == "close" else batch._at(D2, 17, 0)
    return batch.PhaseContext(
        engine, OWNER, LICENCE, D2, D1, None, phase, deadline, wire.core, lambda: True,
        wire.clock, wire.wait, wire.source, batch.RequestBudget(8),
    )


def _lease_released(peer: Connection) -> None:
    assert peer.scalar(text("SELECT pg_try_advisory_lock(hashtext('ingest:single-egress'))"))
    assert peer.scalar(text("SELECT pg_advisory_unlock(hashtext('ingest:single-egress'))"))


@pytest.mark.parametrize("routine", ["not_ready", "pending", "running", "ready"])
def test_real_close_priority_matrix(world: Engine, wire: Wire, routine: str) -> None:
    with world.begin() as conn:
        if routine != "not_ready":
            _ready(conn)
        if routine in {"pending", "running"}:
            _enqueue(conn, routine)
    ctx = _phase(world, wire)
    with world.connect() as peer:
        for minute, second in ((20, 59), (21, 0), (28, 0), (28, 29)):
            wire.now = batch._at(D2, 17, minute, second)
            before = wire.send.call_count
            if minute < 21:
                with pytest.raises(ValueError, match="^derivation_outside_cutoff$"):
                    ctx._fetch(CODE, D1)
                assert wire.send.call_count == before
            elif routine == "ready":
                assert ctx._fetch(CODE, D1) == (b"[]", wire.now)
                assert wire.priorities[-1] == Priority.P1
                assert wire.send.call_count == before + 1
            else:
                with pytest.raises(ValueError, match="^mairui_egress_busy$"):
                    ctx._fetch(CODE, D1)
                assert wire.priorities[-1] == Priority.P1
                assert wire.send.call_count == before
            _lease_released(peer)
        assert ctx.stopped is None
        wire.now = ctx.deadline
        with pytest.raises(ValueError, match="derivation_outside_cutoff"):
            ctx._fetch(CODE, D1)


@pytest.mark.parametrize("routine", ["not_ready", "running"])
def test_close_batch_records_busy_instead_of_stopping(world: Engine, wire: Wire, routine: str) -> None:
    with world.begin() as conn:
        if routine == "running":
            _ready(conn)
            _enqueue(conn, "running")
    result = batch.run_vendor_adjustment_batch(
        world, wire.core, owner=OWNER, anchor=D2, start=D1, phase="close", enabled=lambda: True,
        clock=wire.clock, pause=wire.wait, source_factory=wire.source,
    )
    assert result.status == "partial" and result.outcomes == {CODE: "mairui_egress_busy"}
    assert wire.priorities == [Priority.P1]
    wire.send.assert_not_called()
    with world.connect() as conn:
        assert conn.scalar(select(pipeline_runs.c.stats["reason"].astext).where(
            pipeline_runs.c.id == result.id,
        )) is None


def _inflight_b1(
    conn: Connection, code: str = CODE, *, attempted: bool = True, reserved: int = 1,
) -> UUID:
    deadline = batch._at(D2, 17, 20, 30)
    sent = batch._at(D2, 17, 20, 29)
    run = conn.scalar(insert(pipeline_runs).values(
        kind="daily_batch", step="daily_bars.fetch", status="running", run_date=D2,
        started_at=stamp(D2, 19), stats={
            "user_id": str(OWNER), "codes_filter": [code], "reserved": reserved, "settled": 0,
            "b1_retry": {"slot": "17:19", "wire_deadline": deadline.isoformat()},
        },
    ).returning(pipeline_runs.c.id))
    return conn.execute(insert(outbox).values(
        pipeline_run_id=run,
        idempotency_key=f"{OWNER}:{D2}:None:daily:1:b1_slot=1719:codes={code}",
        kind="mairui_daily_bars", trade_date=D2, user_id=OWNER, batch_kind="daily", batch_seq=1,
        source_licence_id=LICENCE, receipt_id=uuid4(), receipt_digest="a" * 64,
        status="running" if attempted or reserved else "pending", created_at=stamp(D2, 19),
        attempted_at=sent if attempted else None,
    ).returning(outbox.c.id)).scalar_one()


def test_b1_crosses_close_start_and_c2_waits_for_both_guards(world: Engine, wire: Wire) -> None:
    with world.begin() as conn:
        _ready(conn)
        b1 = _inflight_b1(conn)
    wire.now = batch._at(D2, 17, 20, 29)
    waits = []
    with ExitStack() as b1_transport:
        assert b1_transport.enter_context(egress.single_egress(world)) is not None
        wire.now = stamp(D2, 21)
        ctx = _phase(world, wire)
        ctx._authorize(CODE, wire=False)

        def wait(seconds: float) -> None:
            waits.append(seconds)
            wire.send.assert_not_called()
            assert ctx.budget.used == 0
            if len(waits) == 1:
                with world.begin() as conn:
                    assert batch.routine_close_pending(conn, wire.now)
                    run = conn.scalar(select(outbox.c.pipeline_run_id).where(outbox.c.id == b1))
                    conn.execute(update(outbox).where(outbox.c.id == b1).values(
                        status="done", finished_at=wire.now,
                    ))
                    conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
                        status="partial", finished_at=wire.now,
                    ))
            else:
                with world.connect() as conn:
                    assert not batch.routine_close_pending(conn, wire.now)
                b1_transport.close()
            wire.wait(seconds)

        ctx.pause = wait
        assert ctx._fetch(CODE, D1) == (b"[]", stamp(D2, 21) + timedelta(seconds=1))
    wire.send.assert_called_once()
    assert waits == [0.5, 0.5] and wire.priorities == [Priority.P1] and ctx.budget.used == 1
    with world.connect() as peer:
        _lease_released(peer)


@pytest.mark.parametrize(("near_deadline", "wait_count"), [(False, 3), (True, 0)])
def test_pending_b1_never_sends_and_wait_is_bounded(
    world: Engine, wire: Wire, near_deadline: bool, wait_count: int,
) -> None:
    with world.begin() as conn:
        _ready(conn)
        _inflight_b1(conn)
    ctx = _phase(world, wire)
    wire.now = (
        ctx.deadline - timedelta(milliseconds=400) if near_deadline else stamp(D2, 21)
    )
    wait = Mock(side_effect=wire.wait)
    ctx.pause = wait
    with pytest.raises(ValueError, match="^mairui_egress_busy$"):
        ctx._fetch(CODE, D1)
    assert wait.call_count == wait_count and ctx.budget.used == 0
    assert wire.priorities == [Priority.P1] and wire.now < ctx.deadline
    wire.connect.assert_not_called()
    wire.send.assert_not_called()
    with world.connect() as peer:
        _lease_released(peer)


@pytest.mark.parametrize(
    "outcome", [
        "recovered", "never_commits", "other_code", "near_cutoff", "lease_still_held",
        "other_routine_page", "same_routine_page", "expired_unsent_b1", "reserved_b1",
    ],
)
def test_cached_jnfh_batch_waits_for_missing_reference_bar(
    world: Engine, wire: Wire, outcome: str,
) -> None:
    _persist_zero(world, ())
    bars = daily_bars.c
    with world.begin() as conn:
        _ready(conn)
        conn.execute(delete(daily_bars).where(
            bars.code == CODE, bars.trade_date == D2, bars.adj_type == "none",
        ))
        if outcome in {"other_routine_page", "same_routine_page"}:
            item_id = _enqueue(
                conn, "running", plan_code="999992.SH" if outcome == "other_routine_page" else CODE,
            )
        else:
            item_id = _inflight_b1(
                conn, "999992.SH" if outcome == "other_code" else CODE,
                attempted=outcome not in {"expired_unsent_b1", "reserved_b1"},
                reserved=int(outcome != "expired_unsent_b1"),
            )

    wire.now = stamp(D2, 21) if outcome != "near_cutoff" else batch._at(D2, 17, 28, 29)
    if outcome == "near_cutoff":
        wire.wait(0.6)
    wire.response.return_value.read.return_value = _json([_bar(day) for day in DAYS])
    waits = []
    recovered = outcome in {"recovered", "same_routine_page", "reserved_b1"}
    with ExitStack() as b1_transport:
        assert b1_transport.enter_context(egress.single_egress(world)) is not None

        def wait(seconds: float) -> None:
            waits.append(seconds)
            wire.send.assert_not_called()
            wire.wait(seconds)
            if not (recovered or outcome == "lease_still_held") or len(waits) != 1:
                return
            with world.begin() as conn:
                assert batch.routine_close_pending(conn, wire.now)
                conn.execute(insert(daily_bars).values(
                    code=CODE, trade_date=D2, adj_type="none", source="mairui",
                    source_licence_id=LICENCE, fetched_at=wire.now, is_suspended=False,
                    open=21, high=22, low=19, close=20,
                ))
                run = conn.scalar(select(outbox.c.pipeline_run_id).where(outbox.c.id == item_id))
                conn.execute(update(outbox).where(outbox.c.id == item_id).values(
                    status="done", finished_at=wire.now,
                ))
                conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
                    status="ok", finished_at=wire.now,
                    stats=pipeline_runs.c.stats.concat({"settled": 1}),
                ))
            if recovered:
                b1_transport.close()

        result = batch.run_vendor_adjustment_batch(
            world, wire.core, owner=OWNER, anchor=D2, start=D1, phase="close",
            enabled=lambda: True, clock=wire.clock, pause=wait, source_factory=wire.source,
        )
    if recovered:
        assert (result.status, result.requests, result.passed) == ("ok", 1, 1)
        assert result.outcomes == {CODE: "adjustment_factor_registered"}
        assert waits == [0.5] and wire.priorities == [Priority.P1]
        wire.send.assert_called_once()
        assert "/d/b/" in wire.send.call_args.args[1]
    elif outcome == "lease_still_held":
        assert (result.status, result.requests, result.passed) == ("partial", 0, 0)
        assert result.outcomes == {CODE: "mairui_egress_busy"}
        assert waits == [0.5] * 3 and wire.priorities == [Priority.P1]
        wire.send.assert_not_called()
    else:
        assert (result.status, result.requests, result.passed) == ("partial", 0, 0)
        assert result.outcomes == {CODE: "reference_bar_required"}
        assert waits == ([0.5] * 3 if outcome == "never_commits" else [])
        assert wire.priorities == []
        wire.send.assert_not_called()
    with world.connect() as peer:
        _lease_released(peer)
        assert len(_versions(peer, "adjust_factor")) == recovered


def test_real_prefetch_stays_p2_and_close_leaves_queued_p0(world: Engine, wire: Wire) -> None:
    with world.begin() as conn:
        _ready(conn)
    wire.now = batch._at(D2, 16, 59, 59)
    assert _phase(world, wire, "prefetch")._fetch(CODE, None)[0] == b"[]"
    assert wire.priorities == [Priority.P2]

    wire.now = stamp(D2, 21)
    high = Call(endpoint="fictional-P0")
    wire.core.submit(LICENCE, Priority.P0, high)
    with world.connect() as peer:
        with pytest.raises(ValueError, match="^mairui_egress_busy$"):
            _phase(world, wire)._fetch(CODE, D1)
        assert wire.priorities == [Priority.P2, Priority.P1]
        wire.send.assert_called_once()
        queued = wire.core.next_call(wire.now)
        assert queued is not None and queued.priority == Priority.P0 and queued.item is high
        wire.core.scheduler.release(LICENCE)
        _lease_released(peer)


def test_shared_slot_limit_refuses_before_charge(world: Engine, wire: Wire) -> None:
    with world.begin() as conn:
        _ready(conn)
        conn.execute(insert(mairui_egress_limits).values(
            scope=pacing.PROVIDER, finished_at=wire.now + timedelta(seconds=10),
        ))
    with world.connect() as peer:
        with pytest.raises(ValueError, match="^mairui_rate_or_pause_denied$"):
            _phase(world, wire)._fetch(CODE, D1)
        assert peer.scalar(select(PROVIDER.http_attempts).where(PROVIDER.scope == pacing.PROVIDER)) == 0
        _lease_released(peer)
    wire.after_charge.assert_not_called()
    wire.connect.assert_not_called()
    wire.send.assert_not_called()
    assert wire.refunds == []


def test_missing_core_refuses_as_busy_before_creating_a_socket(world: Engine, wire: Wire) -> None:
    with world.begin() as conn:
        _ready(conn)
    ctx = _phase(world, wire)
    ctx.core = None
    with pytest.raises(ValueError, match="^mairui_egress_busy$"):
        ctx._fetch(CODE, D1)
    assert ctx.budget.used == 0
    wire.connect.assert_not_called()
    wire.send.assert_not_called()


@pytest.mark.parametrize(
    ("late", "reason"),
    [
        ("provider_pause", "mairui_rate_or_pause_denied"),
        ("operator_pause", "mairui_rate_or_pause_denied"),
        ("licence_rate_backoff", "mairui_rate_or_pause_denied"),
        ("revocation", "licence_unavailable"),
        ("routine", "mairui_egress_busy"),
        ("limiter_unavailable", "mairui_rate_or_pause_denied"),
    ],
)
def test_precharged_request_refunds_at_real_last_gate(
    world: Engine, wire: Wire, monkeypatch: pytest.MonkeyPatch, late: str, reason: str,
) -> None:
    with world.begin() as conn:
        _ready(conn)
    connects_at_charge = []
    operator_pause = Mock(wraps=egress.check_operator_pause)
    monkeypatch.setattr(egress, "check_operator_pause", operator_pause)

    def intervene() -> None:
        connects_at_charge.append(wire.connect.call_count)
        with world.begin() as conn:
            assert conn.execute(select(PROVIDER.http_attempts, PROVIDER.wire_charged).where(
                PROVIDER.scope == pacing.PROVIDER,
            )).one() == (1, True)
            if late == "provider_pause":
                conn.execute(update(mairui_egress_limits).where(PROVIDER.scope == pacing.PROVIDER)
                             .values(paused_until=wire.now + timedelta(minutes=1)))
            elif late == "operator_pause":
                monkeypatch.setattr(egress, "get_settings", lambda: SimpleNamespace(
                    redis_url="redis://127.0.0.1", health_check_timeout_s=1,
                    ingest_paused_key="fictional-pause",
                ))
                monkeypatch.setattr(egress, "_operator_redis", lambda *_: Mock(
                    exists=Mock(return_value=1),
                ))
            elif late == "licence_rate_backoff":
                conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                             .values(paused_until=wire.now + timedelta(minutes=1)))
            elif late == "revocation":
                conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                             .values(status="invalid"))
            elif late == "routine":
                _enqueue(conn, "pending")
            else:
                monkeypatch.setattr(pacing, "pause", Mock(side_effect=SQLAlchemyError()))

    wire.after_charge.side_effect = intervene
    ctx = _phase(world, wire)
    with world.connect() as peer:
        with pytest.raises(ValueError, match=f"^{reason}$"):
            ctx._fetch(CODE, D1)
        assert wire.refunds == [True]
        assert ctx.budget.used == 1
        assert all(row == (0, 0, None, False) for row in peer.execute(
            select(PROVIDER.http_attempts, PROVIDER.quota_units, PROVIDER.token,
                   PROVIDER.wire_charged)
        ))
        assert wire.core.scheduler.inflight_total == 0
        _lease_released(peer)
    # The shared HTTPS transport has already connected before its final wire gate.
    assert connects_at_charge == [wire.connect.call_count]
    wire.send.assert_not_called()
    if late == "operator_pause":
        operator_pause.assert_called_once_with()
    if late == "revocation":
        with pytest.raises(ValueError, match="^licence_unavailable$"):
            ctx.run_code(CODE)


@pytest.mark.parametrize("error", [TimeoutError(), IncompleteRead(b"")])
def test_inflight_backoff_still_allows_another_codes_local_derivation(
    world: Engine, wire: Wire, error: Exception,
) -> None:
    blocked, local = "999992.SH", "999993.SH"
    wire.now = batch._at(D2, 17, 27, 20)
    with world.begin() as conn:
        _ready(conn)
        for code in (blocked, local):
            conn.execute(insert(securities).values(
                code=code, name="Fictional", exchange="SH", type="stock",
                board="main", listing_status="listed",
            ))
            conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=code))
            conn.execute(insert(daily_bars), [
                {"code": code, "trade_date": day, "open": 20, "high": 20, "low": 20,
                 "close": 20, "source": "mairui", "source_licence_id": LICENCE,
                 "is_suspended": False, "fetched_at": stamp(day, 15)}
                for day in DAYS
            ])
        for code in (CODE, blocked, local):
            persist_jnfh(conn, OWNER, LICENCE, code, D2, b"[]", FETCHED)
        assert persist_hfq(
            conn, OWNER, LICENCE, local, D2, PREV,
            _json([_bar(day, code=local) for day in DAYS]), FETCHED,
        )

    def fail() -> None:
        wire.wait(20)
        raise error

    wire.response.side_effect = fail
    with world.connect() as peer:
        result = batch.run_vendor_adjustment_batch(
            world, wire.core, owner=OWNER, anchor=D2, start=D1, phase="close", enabled=lambda: True,
            clock=wire.clock, pause=wire.wait, source_factory=wire.source,
        )
        assert result.outcomes == {
            CODE: "mairui_upstream_timeout_db",
            blocked: "mairui_rate_or_pause_denied",
            local: "adjustment_factor_registered",
        }
        assert (result.status, result.passed, result.universe, result.requests) == ("partial", 1, 3, 1)
        assert peer.scalar(select(user_data_licences.c.paused_until).where(
            user_data_licences.c.id == LICENCE,
        )) == wire.now + timedelta(minutes=1)
        assert [row.code for row in _versions(peer, "adjust_factor")] == [local]
        assert peer.scalar(select(PROVIDER.http_attempts).where(PROVIDER.scope == pacing.PROVIDER)) == 1
        _lease_released(peer)
    wire.send.assert_called_once()
    assert wire.refunds == [False]


def test_slow_success_crossing_settlement_cutoff_cannot_write(world: Engine, wire: Wire) -> None:
    wire.now = batch._at(D2, 17, 28, 29)
    _persist_zero(world, ())
    with world.begin() as conn:
        _ready(conn)
    reply = wire.response.return_value
    reply.read.return_value = _json([_bar(day) for day in DAYS])

    def settle_late() -> Mock:
        wire.wait(92)
        return reply

    wire.response.side_effect = settle_late
    with world.connect() as peer:
        result = batch.run_vendor_adjustment_batch(
            world, wire.core, owner=OWNER, anchor=D2, start=D1, phase="close", enabled=lambda: True,
            clock=wire.clock, pause=wire.wait, source_factory=wire.source,
        )
        assert result.outcomes == {CODE: "derivation_outside_cutoff"} and result.requests == 1
        assert _versions(peer, "adjust_factor") == []
        assert peer.scalar(select(raw_payloads.c.status)) == "200:processed"
        _lease_released(peer)
    wire.send.assert_called_once()
    assert wire.refunds == [False]


# Only the disposable migrated PG fixture below receives synthetic daily bars.
# No live transport, business account or production daily-bar writer is used.
@pytest.fixture
def scheduled(wire: Wire, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Settings:
    import json

    from tests.backend.unit.test_daily_bars_grant_and_trade_date_t_t73b import (
        _forge_root_readonly,
    )

    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    monkeypatch.setattr(schedule, "ROOT", tmp_path)
    monkeypatch.setattr(schedule, "SESSIONS", 2)
    receipt = tmp_path / f"s2-adjustment-{D2}.json"
    receipt.write_text(json.dumps({
        "kind": schedule.STEP, "endpoint": schedule.SCOPE,
        "user_id": str(OWNER), "licence_id": str(LICENCE),
        "not_before": batch._at(D2, 15, 30).isoformat(),
        "expires_at": stamp(D2, 30).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "fixture",
        "max_calls_per_licence_day": 90,
    }))
    _forge_root_readonly(monkeypatch, receipt)
    wire.now = stamp(D2, 21)
    return Settings(_env_file=None, daily_bars_source="mairui", vendor_adjustment_enabled=True)


def _tick(world: Engine, wire: Wire, settings: Settings) -> batch.BatchResult | None:
    return schedule.tick(world, wire.core, settings, clock=wire.clock, pause=wire.wait)


def _claims(world: Engine) -> list[dict[str, Any]]:
    with world.connect() as conn:
        return list(conn.scalars(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.step == schedule.STEP,
        ).order_by(pipeline_runs.c.started_at)))


def _r1_done(conn: Connection) -> None:
    ident = _enqueue(conn, "done")
    run = conn.scalar(select(outbox.c.pipeline_run_id).where(outbox.c.id == ident))
    conn.execute(update(outbox).where(outbox.c.id == ident).values(
        attempted_at=stamp(D2, 15), batch_seq=0,
        idempotency_key=f"{OWNER}:{D2}:None:daily:0", finished_at=stamp(D2, 16),
    ))
    conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
        status="partial", started_at=stamp(D2, 15), finished_at=stamp(D2, 16),
        stats=pipeline_runs.c.stats.concat({"reserved": 1, "settled": 1}),
    ))


@pytest.mark.parametrize("case", [
    "b1_missing", "b1_future", "r1_unsettled", "r1_null", "r1_bool", "r1_zero",
    "r1_future", "r1_running", "unsent_response", "unsent_missing", "unsent_positive",
])
def test_s2_schedule_requires_both_settlements(
    world: Engine, wire: Wire, scheduled: Settings, case: str,
) -> None:
    # 会让它失败的错误实现：把双缺失、布尔计数或尚未可见的完成记录当成已结算。
    _persist_zero(world, ())
    with world.begin() as conn:
        _r1_done(conn)
        if case.startswith("b1"):
            item = _inflight_b1(conn)
            conn.execute(update(outbox).where(outbox.c.id == item).values(
                status="done", finished_at=batch._at(D2, 17, 20, 30),
            ))
        else:
            item = conn.execute(select(outbox.c.id)).scalar_one()
        run = conn.execute(select(outbox.c.pipeline_run_id).where(outbox.c.id == item)).scalar_one()
        target = update(pipeline_runs).where(pipeline_runs.c.id == run)
        stats = dict(conn.execute(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.id == run,
        )).scalar_one())
        stats.update(reserved=1, settled=1)
        if case.startswith("unsent"):
            conn.execute(update(outbox).where(outbox.c.id == item).values(attempted_at=None))
        if case.endswith("missing"):
            del stats["reserved"], stats["settled"]
        elif case == "r1_unsettled":
            stats["settled"] = 0
        elif case == "r1_null":
            stats.update(reserved=None, settled=None)
        elif case == "r1_bool":
            stats.update(reserved=True, settled=True)
        elif case in {"r1_zero", "unsent_response"}:
            stats.update(reserved=0, settled=0)
            if case == "unsent_response":
                stats["response"] = {"status": 200}
        conn.execute(target.values(
            stats=stats, status="running" if case == "r1_running" else "partial",
            finished_at=stamp(D2, 23 if case.endswith("future") else 21),
        ))
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_not_called()
    assert not _claims(world) and not wire.refunds
    wire.now = stamp(D2, 23)
    if not case.endswith("future"):
        count = int(not case.startswith("unsent"))
        stats.update(reserved=count, settled=count)
        stats.pop("response", None)
        with world.begin() as conn:
            conn.execute(target.values(stats=stats, status="partial", finished_at=wire.now))
    wire.response.return_value.read.return_value = _json([_bar(day) for day in DAYS])
    result = _tick(world, wire, scheduled)
    assert result and result.passed == result.requests == 1
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_called_once()


def test_s2_schedule_b1_handoff_race_and_restart(
    world: Engine, wire: Wire, scheduled: Settings,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    _persist_zero(world, ())
    bars = daily_bars.c
    with world.begin() as conn:
        _r1_done(conn)
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.step == "daily_bars.fetch").values(
            stats=pipeline_runs.c.stats.concat({"issues": [f"daily_bars_missing:{CODE}"]}),
        ))
        conn.execute(delete(daily_bars).where(bars.trade_date == D2))
        ident = _inflight_b1(conn)
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_not_called()
    assert _claims(world) == [] and not wire.refunds
    with world.begin() as conn:
        conn.execute(insert(daily_bars).values(
            code=CODE, trade_date=D2, adj_type="none", source="mairui",
            source_licence_id=LICENCE, fetched_at=stamp(D2, 20), is_suspended=False,
            open=21, high=22, low=19, close=20,
        ))
        run = conn.scalar(select(outbox.c.pipeline_run_id).where(outbox.c.id == ident))
        conn.execute(update(outbox).where(outbox.c.id == ident).values(
            status="done", finished_at=batch._at(D2, 17, 20, 30),
        ))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
            status="ok", finished_at=batch._at(D2, 17, 20, 30),
            stats=pipeline_runs.c.stats.concat({"settled": 1}),
        ))
    wire.now -= timedelta(microseconds=1)
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_not_called()
    wire.now = stamp(D2, 21)
    wire.response.return_value.read.return_value = _json([_bar(day) for day in DAYS])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _tick(world, wire, scheduled), range(2)))
    assert [r.passed for r in results if r] == [1], results
    wire.core = IngestCore(scheduled.business.ingest.licences, engine=world)
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_called_once()
    claim, = _claims(world)
    assert claim["requests"] == claim["answered"] == 1
    with world.connect() as conn:
        assert len(_versions(conn, "adjust_factor")) == 1
        _lease_released(conn)


@pytest.mark.parametrize("block", [
    "off", "absent", "offline", "early", "index", "sector", "late", "unknown", "other",
    "partial", "foreign", "stale", "pending", "no_routine", "no_outbox", "unsettled",
])
def test_s2_schedule_waits_without_claim(
    world: Engine, wire: Wire, scheduled: Settings, monkeypatch: pytest.MonkeyPatch, block: str,
) -> None:
    # 会让它失败的错误实现：只查当前证域，或在 B1 未决、部分窗、错窗时先领取再判定。
    from app.ingest import benchmark_close, sector_close

    _persist_zero(world, ())
    with world.begin() as conn:
        if block == "no_outbox":
            _ready(conn)
        elif block != "no_routine":
            _r1_done(conn)
        if block == "unsettled":
            item = _inflight_b1(conn)
            run = conn.scalar(select(outbox.c.pipeline_run_id).where(outbox.c.id == item))
            conn.execute(update(outbox).where(outbox.c.id == item).values(
                status="done", finished_at=batch._at(D2, 17, 20, 30),
            ))
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
                status="partial", finished_at=stamp(D2, 20),
            ))
        if block in {"unknown", "other", "pending"}:
            ident = _inflight_b1(conn, attempted=block != "pending", reserved=int(block != "pending"))
            if block == "other":
                conn.execute(update(outbox).where(outbox.c.id == ident).values(
                    source_licence_id=uuid4(),
                ))
        if block == "partial":
            conn.execute(delete(daily_bars).where(daily_bars.c.trade_date == PREV))
        if block == "foreign":
            conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D1).values(
                source_licence_id=uuid4(),
            ))
        if block == "stale":
            conn.execute(update(daily_bars).where(daily_bars.c.trade_date == D2).values(
                fetched_at=stamp(D2, 9),
            ))
    if block == "off":
        scheduled = Settings(_env_file=None, daily_bars_source="mairui")
    if block == "absent":
        monkeypatch.setattr(schedule, "ROOT", schedule.ROOT / "empty")
    if block == "offline":
        monkeypatch.setenv("MAIRUI_MODE", "replay")
    if block == "early":
        wire.now = batch._at(D2, 15, 34, 59)
    if block == "late":
        wire.now = batch._at(D2, 17, 28, 30)
    if block == "index":
        wire.now = batch._at(D2, 17, 28, 35)
        assert benchmark_close._pre_report_deadlines(wire.now)
    if block == "sector":
        wire.now = stamp(D2, 45)
        assert wire.now.time() == sector_close.COLLECT_AFTER
    assert _tick(world, wire, scheduled) is None
    wire.connect.assert_not_called()
    wire.send.assert_not_called()
    assert not wire.refunds and _claims(world) == []
    with world.connect() as conn:
        assert not _versions(conn, "adjust_factor")
        _lease_released(conn)


@pytest.mark.parametrize(
    "intervene", ["pause", "deadline", "slow_read", "settlement", "b1", "withdraw", "r1_changed"],
)
def test_s2_schedule_last_gate_and_settlement(
    world: Engine, wire: Wire, scheduled: Settings, intervene: str,
) -> None:
    # 会让它失败的错误实现：预约后不再核闩、退款已送未明请求、或过硬截点仍写版本。
    _persist_zero(world, ())
    with world.begin() as conn:
        _r1_done(conn)
    wire.now = batch._at(D2, 17, 28, 29)
    wire.response.return_value.read.return_value = _json([_bar(d) for d in DAYS])

    def after_charge() -> None:
        assert _claims(world)[0]["requests"] == 1
        if intervene == "pause":
            with world.begin() as conn:
                conn.execute(update(mairui_egress_limits).where(PROVIDER.scope == pacing.PROVIDER)
                             .values(paused_until=stamp(D2, 31)))
        if intervene == "b1":
            with world.begin() as conn:
                _inflight_b1(conn)
        if intervene == "r1_changed":
            with world.begin() as conn:
                conn.execute(update(pipeline_runs).where(
                    pipeline_runs.c.step == "daily_bars.fetch",
                ).values(stats=pipeline_runs.c.stats.concat({"settled": 0})))
        if intervene == "withdraw":
            (schedule.ROOT / f"s2-adjustment-{D2}.json").write_text("{}")
        if intervene == "deadline":
            wire.wait(1)

    def after_send() -> Mock:
        if intervene == "slow_read":
            sock = egress.http.client.HTTPSConnection.return_value.sock
            assert isinstance(sock, egress._DeadlineSocket)
            wire.now = batch._at(D2, 17, 28, 55)
            sock.recv(1)
        if intervene == "settlement":
            wire.now = stamp(D2, 30)
        return wire.response.return_value

    wire.after_charge.side_effect = after_charge
    wire.response.side_effect = after_send
    result = _tick(world, wire, scheduled)
    assert result and not result.passed
    assert _tick(world, wire, scheduled) is None
    claim, = _claims(world)
    sent = intervene in {"slow_read", "settlement"}
    assert claim["requests"] == result.requests == int(sent)
    assert claim["cancelled"] == int(not sent)
    assert claim["answered"] == int(intervene == "settlement")
    assert wire.refunds == [not sent]
    if sent:
        wire.send.assert_called_once()
    else:
        wire.send.assert_not_called()
    with world.connect() as conn:
        _lease_released(conn)
        assert not _versions(conn, "adjust_factor")
        assert conn.scalar(select(PROVIDER.http_attempts).where(
            PROVIDER.scope == pacing.PROVIDER,
        )) == int(sent)


def test_s2_schedule_prefetch_and_close_share_receipt(
    world: Engine, wire: Wire, scheduled: Settings,
) -> None:
    wire.now = batch._at(D2, 15, 35).astimezone(UTC)
    result = _tick(world, wire, scheduled)
    assert result and result.passed == result.requests == 1, result
    wire.send.assert_called_once()
    assert _tick(world, wire, scheduled) is None
    wire.now = batch._at(D2, 17, 0)
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_called_once()
    with world.begin() as conn:
        _r1_done(conn)
    wire.now = stamp(D2, 21)
    wire.response.return_value.read.return_value = _json([_bar(d) for d in DAYS])
    result = _tick(world, wire, scheduled)
    assert result and result.passed == result.requests == 1, result
    assert wire.send.call_count == 2
    assert [(s["phase"], s["requests"], s["answered"]) for s in _claims(world)] == [
        ("prefetch", 1, 1), ("close", 1, 1),
    ]


def test_s2_schedule_budget_across_process_handles(
    world: Engine, wire: Wire, scheduled: Settings,
) -> None:
    grant = schedule._grant(wire.now)
    assert grant and grant.cap == 90
    for phase, count in [("prefetch", 30), ("close", 60)]:
        ledger = schedule._Ledger(world, grant, D2, phase)
        with world.begin() as conn:
            assert ledger.claim(conn, wire.now)
        if phase == "close":
            smaller = schedule.Grant(OWNER, LICENCE, 30, grant.digest)
            with pytest.raises(egress.EgressDenied):
                schedule._Ledger(world, smaller, D2, phase).reserve()
            assert ledger.charged() == 0
        for _ in range(count):
            ledger.reserve()
            ledger.observe("response", {})
        peer = schedule._Ledger(world, grant, D2, phase)
        with pytest.raises(egress.EgressDenied):
            peer.reserve()
        assert peer.charged() == count
        with world.begin() as conn:
            if phase == "prefetch":
                assert not schedule._Ledger(world, grant, D2, "close").claim(conn, wire.now)
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == ledger.key(phase)).values(
                status="ok", finished_at=wire.now,
            ))
    assert sum(row["requests"] for row in _claims(world)) == 90
    wire.send.assert_not_called()


def test_s2_schedule_full_history_and_old_anchor_cannot_replace_today(
    world: Engine, wire: Wire, scheduled: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 会让它失败的错误实现：只验两日，或在当日时钟下允许旧锚点重发和覆盖已发布头。
    from app.db.tables.market import trading_calendar

    from tests.backend.unit.test_daily_adjustment_s1_pg import START

    monkeypatch.setattr(schedule, "SESSIONS", 120)
    with world.begin() as conn:
        _r1_done(conn)
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_not_called()
    assert _claims(world) == []
    extra = [START - timedelta(days=i) for i in range(1, 150)]
    with world.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": d, "is_open": d.weekday() < 5, "source": "reference"} for d in extra
        ])
        conn.execute(insert(daily_bars), [
            {"code": CODE, "trade_date": d, "source": "mairui", "source_licence_id": LICENCE,
             "is_suspended": False, "open": 21, "high": 22, "low": 19, "close": 20,
             "fetched_at": stamp(d, 15)} for d in extra if d.weekday() < 5
        ])
        days = list(reversed(conn.scalars(select(daily_bars.c.trade_date).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date <= D2,
        ).order_by(daily_bars.c.trade_date.desc()).limit(121)).all()))
    _persist_zero(world, ())
    wire.response.return_value.read.return_value = _json([_bar(d) for d in days])
    result = _tick(world, wire, scheduled)
    assert result and result.passed == 1, result
    wire.send.assert_called_once()
    with world.connect() as conn:
        current, = _versions(conn, "adjust_factor")
        assert current.data_date == D2
        assert current.payload["coverage_start"] == days[1].isoformat()
    late = batch.run_vendor_adjustment_batch(
        world, wire.core, owner=OWNER, start=PREV, anchor=D1, phase="close",
        clock=wire.clock, enabled=lambda: True, pause=wire.wait,
    )
    assert late.status == "failed" and late.requests == 0
    wire.send.assert_called_once()
    with world.connect() as conn:
        assert [row.id for row in _versions(conn, "adjust_factor")] == [current.id]
        candidates, _ = publication.report_selection(conn, OWNER, LICENCE, {CODE}, D2, stamp(D2, 30))
        assert [item.row.id for item in candidates] == [current.id]


def test_s2_schedule_unknown_prefetch_keeps_charge_without_close_replay(
    world: Engine, wire: Wire, scheduled: Settings,
) -> None:
    # 会让它失败的错误实现：网络结果不明退回次数，或重启后以收盘补证再次发送。
    wire.now = batch._at(D2, 15, 36)
    wire.response.side_effect = TimeoutError()
    result = _tick(world, wire, scheduled)
    assert result and result.requests == 1 and not result.passed
    wire.send.assert_called_once()
    wire.now = stamp(D2, 21)
    with world.begin() as conn:
        _r1_done(conn)
    wire.core = IngestCore(scheduled.business.ingest.licences, engine=world)
    wire.send.reset_mock()
    assert _tick(world, wire, scheduled) is None
    wire.send.assert_not_called()
    claim, = _claims(world)
    assert claim["requests"] == 1 and claim["answered"] == claim["cancelled"] == 0
