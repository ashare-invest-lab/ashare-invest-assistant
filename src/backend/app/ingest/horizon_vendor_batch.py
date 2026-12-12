"""Single-owner prefetch and close phases for licensed Mairui adjustment."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import Connection, Engine, insert, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import SQLAlchemyError

from app.aggregates.service import select_account
from app.api.v1.portfolio import _account
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import SH_SZ_CODE
from app.features.horizon_adjust_publication import BATCH_STEP, BEIJING, decision_cutoff
from app.ingest import adjustment_sources, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_consumer import _halted
from app.ingest.daily_bars_routine import reference_close_pending, routine_close_pending
from app.ingest.daily_lists import DailyHaltError
from app.ingest.horizon_vendor_daily import material_window, produce_vendor_close
from app.ingest.horizon_vendor_inputs import (
    VendorPackage,
    VendorRefusedError,
    current_package,
    hfq_rows,
    persist_hfq,
    persist_jnfh,
    refuse_foreign_bars,
    require,
    require_unadjusted,
)
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_snapshot import active_licence_id, daily_bars_ready

DAILY_ADJUST_MAIRUI_CAP = 200
DAILY_ADJUST_REQUEST_CAP = 200
_MIN_REQUEST_GAP = timedelta(seconds=0.5)
_MAX_EGRESS_WAITS = 3
_STOP_CODES = {
    "adjustment_disabled",
    "derivation_outside_cutoff",
    "halt_present",
    "mairui_rate_or_pause_denied",
    "licence_unavailable",
}
_VALIDATION_CODES = _STOP_CODES | {
    "adjustment_unsupported_identity",
    "owned_scope_required",
    "cap_overflow_deferred",
    "reference_bar_required",
    "reference_calendar_missing",
    "reference_head_conflict",
    "window_calendar_incomplete",
    "mairui_jnfh_missing",
    "mairui_jnfh_malformed",
    "mairui_jnfh_coverage_short",
    "mairui_jnfh_unimplemented_in_window",
    "mairui_single_day_window_refused",
    "mairui_hfq_licence_conflict",
    "mairui_hfq_malformed",
    "mairui_hfq_bars_incomplete",
    "mairui_hfq_material_busy",
    "mairui_egress_busy",
    "mairui_reconcile_mismatch",
    "mairui_upstream_timeout_jnfh",
    "mairui_upstream_timeout_db",
    "snapshot_out_of_order",
    "zero_event_active_head",
    "event_head_conflict",
    "zero_event_after_retraction",
    "zero_event_observation_receipt_mismatch",
    "zero_event_db_receipt_mismatch",
    "zero_event_ruling_missing",
    "zero_event_ruling_stale",
    "zero_event_ruling_mismatch",
    "unverified_jnfh_dependency",
}

log = logging.getLogger(__name__)
Phase = Literal["prefetch", "close"]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _at(anchor: date, hour: int, minute: int, second: int = 0) -> datetime:
    return datetime.combine(anchor, datetime.min.time(), BEIJING).replace(
        hour=hour,
        minute=minute,
        second=second,
    )


def _close_start(anchor: date) -> datetime:
    return _at(anchor, 17, 21)


class _RoutineClosePendingError(egress.EgressDenied):
    def __init__(self) -> None:
        super().__init__("higher_priority_pending")


@dataclass(frozen=True)
class BatchResult:
    id: UUID | None
    status: str
    universe: int
    passed: int
    requests: int
    outcomes: dict[str, str]


@dataclass
class RequestBudget:
    cap: int
    used: int = 0
    next_at: datetime | None = None

    def check(self) -> None:
        require(self.used < self.cap, "cap_overflow_deferred")


class RequestAttempt:
    """Track a request separately from the phase's remaining allotment."""

    def __init__(
        self,
        budget: RequestBudget,
        clock: Callable[[], datetime],
        pause: Callable[[float], None],
        authorize: Callable[[], None],
    ) -> None:
        self.budget = budget
        self.clock = clock
        self.pause = pause
        self.authorize = authorize
        self.claimed = False
        self.response: tuple[bytes, datetime] | None = None

    def begin(self) -> None:
        self.authorize()
        if self.claimed:
            return
        self.budget.check()
        if self.budget.next_at is not None:
            gap = (self.budget.next_at - self.clock()).total_seconds()
            if gap > 0:
                self.pause(gap)
                self.authorize()
        self.budget.used += 1
        self.budget.next_at = self.clock() + _MIN_REQUEST_GAP
        self.claimed = True

    def receive(self, body: bytes) -> None:
        self.response = body, self.clock()


def _egress_refusal(code: str, now: datetime, deadline: datetime) -> str:
    if now >= deadline:
        return "derivation_outside_cutoff"
    if code in {
        "single_egress_not_held", "higher_priority_pending", "core_denied", "core_unavailable",
        "wire_authorization_denied",
    }:
        return "mairui_egress_busy"
    if code == "halt_present":
        return code
    if code in {"shared_pause", "shared_rate_limited", "shared_limiter_unavailable"}:
        return "mairui_rate_or_pause_denied"
    return "licence_unavailable"


@dataclass
class PhaseContext:
    engine: Engine
    owner: UUID
    licence: UUID
    anchor: date
    start: date
    floor: date | None
    phase: Phase
    deadline: datetime
    core: IngestCore
    enabled: Callable[[], bool]
    clock: Callable[[], datetime]
    pause: Callable[[float], None]
    source_factory: Callable[..., adjustment_sources.MairuiAdjustmentSource]
    budget: RequestBudget
    stopped: str | None = None
    recheck: Callable[[Connection, datetime, str], None] | None = None

    def _authorize(self, code: str, *, wire: bool) -> None:
        require(self.enabled(), "adjustment_disabled")
        now = self.clock()
        limit = self.deadline if wire else decision_cutoff(self.anchor)
        require(now < limit, "derivation_outside_cutoff")
        if wire and self.phase == "close":
            require(now >= _close_start(self.anchor), "derivation_outside_cutoff")
        adjustment_sources.check_stop()
        with self.engine.connect() as conn:
            close_pending = self.phase == "close" and routine_close_pending(conn, now)
            if (
                _halted(conn, is_routine=True, uncertain_blocks=not close_pending)
                or _halted(conn, is_routine=False)
            ):
                raise egress.EgressDenied("halt_present")
            if wire:
                adjustment_sources.require_wire_licence(conn, self.owner, self.licence, now)
                if close_pending:
                    raise _RoutineClosePendingError()
                if self.phase == "close" and not daily_bars_ready(
                    conn, self.owner, self.anchor, now=now,
                )[0]:
                    raise egress.EgressDenied("higher_priority_pending")
            else:
                require(
                    active_licence_id(conn, self.owner, now, include_paused=True) == self.licence,
                    "licence_unavailable",
                )
            if self.recheck is not None:
                self.recheck(conn, now, code)
            require(code in daily_universe(conn, self.owner, self.anchor), "owned_scope_required")

    def _pause_for_retry(self, waits: int) -> bool:
        if waits >= _MAX_EGRESS_WAITS or self.clock() + _MIN_REQUEST_GAP >= self.deadline:
            return False
        self.pause(_MIN_REQUEST_GAP.total_seconds())
        return True

    def _fetch(
        self, code: str, start: date | None, *, waits_used: int = 0,
    ) -> tuple[bytes, datetime]:
        if self.stopped is not None:
            raise VendorRefusedError(self.stopped)
        self.budget.check()

        priority = Priority.P1 if self.phase == "close" else Priority.P2

        def authorize() -> None:
            self._authorize(code, wire=True)

        attempt = RequestAttempt(self.budget, self.clock, self.pause, authorize)
        source = self.source_factory(
            self.engine,
            self.core,
            self.owner,
            self.licence,
            self.clock,
            authorize,
            attempt.begin,
            attempt.receive,
            self.deadline,
            priority=priority,
        )
        timeout = "mairui_upstream_timeout_jnfh" if start is None else "mairui_upstream_timeout_db"
        malformed = "mairui_jnfh_malformed" if start is None else "mairui_hfq_malformed"
        for tries in range(waits_used, _MAX_EGRESS_WAITS + 1):
            try:
                authorize()
                response = (
                    source.jnfh(code)
                    if start is None
                    else source.hs_history_db(code, start, self.anchor)
                )
            except egress.EgressDenied as exc:
                if (
                    (exc.code == "single_egress_not_held" or isinstance(
                        exc, _RoutineClosePendingError,
                    ))
                    and not attempt.claimed
                    and self._pause_for_retry(tries)
                ):
                    continue
                cause = exc.code
                if cause == "wire_authorization_denied" and self.clock() < self.deadline:
                    try:
                        authorize()
                    except egress.EgressDenied as denied:
                        cause = denied.code
                reason = _egress_refusal(cause, self.clock(), self.deadline)
                raise VendorRefusedError(reason) from None
            except (DailyHaltError, OSError):
                reason = (
                    "derivation_outside_cutoff"
                    if self.clock() >= decision_cutoff(self.anchor)
                    else timeout
                )
                raise VendorRefusedError(reason) from None
            require(self.clock() < decision_cutoff(self.anchor), "derivation_outside_cutoff")
            if response.signal in {Signal.RATE_LIMITED, Signal.IP_LIMITED, Signal.QUOTA}:
                raise VendorRefusedError("mairui_rate_or_pause_denied")
            if response.signal == Signal.INVALID:
                raise VendorRefusedError("licence_unavailable")
            if response.signal == Signal.NETWORK:
                raise VendorRefusedError(timeout)
            if response.signal == Signal.DATA_MISSING and start is None:
                raise VendorRefusedError("mairui_jnfh_missing")
            require(
                response.status == 200
                and response.signal == Signal.OK
                and attempt.response is not None,
                malformed,
            )
            if attempt.response is not None:
                return attempt.response
        raise VendorRefusedError("mairui_egress_busy")

    def _package(self, code: str) -> VendorPackage:
        with self.engine.connect() as conn:
            pkg = current_package(conn, code, self.licence, self.anchor, self.clock())
        if pkg is not None:
            return pkg
        body, seen = self._fetch(code, None)
        with self.engine.begin() as conn:
            return persist_jnfh(
                conn, self.owner, self.licence, code, self.anchor, body, seen, floor=self.floor
            )

    def _reference_hfq(
        self, code: str, days: tuple[date, ...],
    ) -> tuple[dict[date, RowMapping], int]:
        waits = 0
        can_wait = self.phase == "close"
        while True:
            now = self.clock()
            with self.engine.connect() as conn:
                try:
                    require_unadjusted(conn, self.licence, code, days, now)
                except VendorRefusedError as exc:
                    if not can_wait or str(exc) != "reference_bar_required":
                        raise
                    pending = reference_close_pending(
                        conn, days[-1], now, owner=self.owner, licence=self.licence, code=code,
                    )
                else:
                    return hfq_rows(conn, self.licence, code, days), waits
            if pending and self._pause_for_retry(waits):
                waits += 1
                self._authorize(code, wire=False)
            else:
                # The reference can commit between the first read and the queue check.
                can_wait = False

    def _hfq(self, code: str, pkg: VendorPackage) -> None:
        with self.engine.connect() as conn:
            window = material_window(conn, code, self.start, self.anchor, pkg, self.floor)
        known, waits_used = self._reference_hfq(code, window.checked)
        if known.keys() == set(window.checked):
            return
        start = window.checked[0]
        if len(window.checked) >= 2 and set(known) == set(window.checked[:-1]):
            start = window.checked[-2]
        body, seen = self._fetch(code, start, waits_used=waits_used)
        with self.engine.begin() as conn:
            saved = persist_hfq(
                conn,
                self.owner,
                self.licence,
                code,
                self.anchor,
                start,
                body,
                seen,
                reanchor=start == window.checked[0],
            )
        if saved:
            return
        with self.engine.connect() as conn:
            refuse_foreign_bars(conn, self.licence, code, window.checked)
        body, seen = self._fetch(code, window.checked[0])
        with self.engine.begin() as conn:
            persist_hfq(
                conn,
                self.owner,
                self.licence,
                code,
                self.anchor,
                window.checked[0],
                body,
                seen,
                reanchor=True,
            )

    def run_code(self, code: str) -> str:
        require(SH_SZ_CODE.fullmatch(code), "adjustment_unsupported_identity")
        self._authorize(code, wire=False)
        pkg = self._package(code)
        if self.phase == "prefetch":
            return "jnfh_ready"
        self._hfq(code, pkg)
        self._authorize(code, wire=False)
        produce_vendor_close(
            self.engine,
            owner=self.owner,
            licence=self.licence,
            code=code,
            start=self.start,
            anchor=self.anchor,
            package=pkg,
            floor=self.floor,
        )
        return "adjustment_factor_registered"


def _ordered_universe(conn: Connection, owner: UUID, anchor: date) -> list[str]:
    universe = daily_universe(conn, owner, anchor)
    account = select_account(conn, owner, None)
    holdings = set(_account(conn, account, anchor).positions) if account is not None else set()
    return sorted(universe, key=lambda code: (code not in holdings, code))


def _terminal(
    engine: Engine,
    owner: UUID,
    licence: UUID | None,
    anchor: date,
    phase: Phase,
    started: datetime,
    finished: datetime,
    universe: int,
    outcomes: dict[str, str],
    requests: int,
    *,
    blocked: str | None = None,
) -> BatchResult:
    passed = sum(
        reason in {"adjustment_factor_registered", "jnfh_ready"} for reason in outcomes.values()
    )
    status = "failed" if blocked else "ok" if passed == universe else "partial"
    with engine.begin() as conn:
        ident = conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                step=BATCH_STEP if phase == "close" else "daily_adjustment.prefetch",
                run_date=anchor,
                status=status,
                started_at=started,
                finished_at=finished,
                stats={
                    "user_id": str(owner),
                    "licence_id": str(licence) if licence is not None else None,
                    "phase": phase,
                    "universe": universe,
                    "passed": passed,
                    "requests": requests,
                    "outcomes": outcomes,
                    "reason": blocked,
                },
            )
            .returning(pipeline_runs.c.id)
        ).scalar_one()
    log.info(
        "mairui_adjustment_phase phase=%s status=%s universe=%d passed=%d requests=%d",
        phase,
        status,
        universe,
        passed,
        requests,
    )
    return BatchResult(ident, status, universe, passed, requests, outcomes)


def run_vendor_adjustment_batch(
    engine: Engine,
    core: IngestCore,
    *,
    owner: UUID,
    anchor: date,
    start: date,
    phase: Phase,
    enabled: Callable[[], bool],
    floor: date | None = None,
    cap: int = DAILY_ADJUST_MAIRUI_CAP,
    request_cap: int = DAILY_ADJUST_REQUEST_CAP,
    expected_licence: UUID | None = None,
    charged: Callable[[], int] | None = None,
    recheck: Callable[[Connection, datetime, str], None] | None = None,
    clock: Callable[[], datetime] = _system_clock,
    pause: Callable[[float], None] = time.sleep,
    source_factory: Callable[..., adjustment_sources.MairuiAdjustmentSource] = (
        adjustment_sources.MairuiAdjustmentSource
    ),
) -> BatchResult:
    """Run one authorized S2 phase. Deployment and clock scheduling are owned by S2-T."""
    if (
        type(cap) is not int
        or type(request_cap) is not int
        or not (
            1 <= cap <= DAILY_ADJUST_MAIRUI_CAP and 1 <= request_cap <= DAILY_ADJUST_REQUEST_CAP
        )
    ):
        raise ValueError("invalid_adjustment_budget")
    if phase not in ("close", "prefetch"):
        raise ValueError("invalid_adjustment_phase")
    if not enabled():
        return BatchResult(None, "disabled", 0, 0, 0, {})
    started = clock()
    if started.utcoffset() is None:
        raise ValueError("timezone_required")
    earliest = _at(anchor, 15, 35) if phase == "prefetch" else _close_start(anchor)
    deadline = _at(anchor, 17, 0) if phase == "prefetch" else _at(anchor, 17, 28, 30)
    limit = deadline if phase == "prefetch" else decision_cutoff(anchor)
    with engine.connect() as conn:
        licence = active_licence_id(conn, owner, started, include_paused=True)
        universe = _ordered_universe(conn, owner, anchor)
        trading = conn.scalar(
            select(trading_calendar.c.is_open).where(
                trading_calendar.c.date == anchor,
            )
        )
    blocked = None
    if trading is not True:
        blocked = "window_calendar_incomplete"
    elif not earliest <= started < limit:
        blocked = "derivation_outside_cutoff"
    elif licence is None or (expected_licence is not None and licence != expected_licence):
        blocked = "licence_unavailable"
    outcomes: dict[str, str] = {}
    if blocked is not None or licence is None:
        return _terminal(
            engine,
            owner,
            licence,
            anchor,
            phase,
            started,
            clock(),
            len(universe),
            outcomes,
            0,
            blocked=blocked,
        )
    ctx = PhaseContext(
        engine,
        owner,
        licence,
        anchor,
        start,
        floor,
        phase,
        deadline,
        core,
        enabled,
        clock,
        pause,
        source_factory,
        RequestBudget(request_cap),
        recheck=recheck,
    )
    scheduled = 0
    for code in universe:
        if not SH_SZ_CODE.fullmatch(code):
            outcomes[code] = "adjustment_unsupported_identity"
            continue
        if scheduled >= cap:
            outcomes[code] = "cap_overflow_deferred"
            continue
        scheduled += 1
        try:
            outcomes[code] = ctx.run_code(code)
        except egress.EgressDenied as exc:
            outcomes[code] = _egress_refusal(exc.code, clock(), deadline)
        except ValueError as exc:
            # Validation codes are machine tokens. Upstream values and traces never enter receipts.
            reason = str(exc)
            outcomes[code] = reason if reason in _VALIDATION_CODES else "adjustment_inputs_refused"
        except (ArithmeticError, SQLAlchemyError, TypeError, KeyError):
            outcomes[code] = "adjustment_inputs_refused"
        if outcomes[code] in _STOP_CODES:
            ctx.stopped = outcomes[code]
    return _terminal(
        engine,
        owner,
        licence,
        anchor,
        phase,
        started,
        clock(),
        len(universe),
        outcomes,
        ctx.budget.used if charged is None else charged(),
    )
