"""Opt-in S2 maintenance. One protected receipt and two durable claims per trading day."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection, Engine, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping

from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.features.horizon_adjust_identity import SH_SZ_CODE
from app.features.horizon_adjust_publication import BEIJING, decision_cutoff
from app.ingest import adjustment_sources, egress
from app.ingest.adjusted_jnfh_package import JNFH
from app.ingest.core import IngestCore
from app.ingest.daily_bars import KIND as DAILY_BARS_KIND
from app.ingest.daily_bars_consumer import _halted
from app.ingest.daily_bars_routine import ITEMS, is_b1_1719, routine, routine_close_pending
from app.ingest.daily_bars_schedule import benchmark_before_report
from app.ingest.horizon_vendor_batch import (
    BatchResult,
    Phase,
    _at,
    _ordered_universe,
    run_vendor_adjustment_batch,
)
from app.ingest.horizon_vendor_daily import material_window
from app.ingest.horizon_vendor_inputs import current_package, require_unadjusted
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant, read_rate_grant
from app.marketdata.daily_snapshot import active_licence_id, daily_bars_ready
from app.master.daily_delivery import upstream_halted

ROOT = Path("/run/aia/receipts")
STEP = "daily_adjustment.schedule"
SCOPE = f"{JNFH},{adjustment_sources.HISTORY_DB}"
SYMBOLS = 30
SESSIONS = 120
LIMITS = {"prefetch": 30, "close": 60}
DAY_CAP = 90
runs = pipeline_runs.c


def _grant(now: datetime) -> Grant | None:
    day = now.astimezone(BEIJING).date()
    return read_rate_grant(
        now, receipt=ROOT / f"s2-adjustment-{day}.json", requester=STEP, endpoint=SCOPE,
    )


def _authorised(conn: Connection, grant: Grant, at: datetime) -> bool:
    return bool(
        not upstream_halted(conn)
        and conn.scalar(select(users.c.id).where(
            users.c.id == grant.owner, users.c.status == "approved", users.c.deleted_at.is_(None),
        ))
        and active_licence_id(conn, grant.owner, at) == grant.licence
    )


def _references(
    conn: Connection, grant: Grant, code: str, days: tuple[date, ...], now: datetime,
) -> None:
    pkg = current_package(conn, code, grant.licence, days[-1], now)
    if pkg is not None:
        days = material_window(conn, code, days[0], days[-1], pkg, None).checked
    require_unadjusted(conn, grant.licence, code, days, now)


def _closed(row: RowMapping, grant: Grant, day: date, at: datetime) -> bool:
    stats = row["stats"]
    finished, run_finished = row["finished_at"], row["run_finished"]
    reserved, settled = stats.get("reserved"), stats.get("settled")
    if (
        row["kind"] != DAILY_BARS_KIND or row["source_licence_id"] != grant.licence
        or row["run_kind"] != "daily_batch" or row["step"] != "daily_bars.fetch"
        or row["run_date"] != day or stats.get("user_id") != str(grant.owner)
        or stats.get("recovery") is not None or stats.get("approval") is not None
        or row["status"] != "done" or row["run_status"] not in {"ok", "partial"}
        or finished is None or run_finished is None or max(finished, run_finished) > at
        or type(reserved) is not int or type(settled) is not int or reserved != settled
    ):
        return False
    attempted = row["attempted_at"]
    if attempted is None:
        return reserved == 0 and not stats.get("response") and not stats.get("prior_stops")
    return bool(reserved > 0 and attempted <= min(finished, run_finished))


def _settled(conn: Connection, grant: Grant, day: date, at: datetime) -> bool:
    if routine_close_pending(conn, at):
        return False
    rows = conn.execute(ITEMS.add_columns(
        runs.status.label("run_status"), runs.finished_at.label("run_finished"),
    ).where(
        outbox.c.user_id == grant.owner, outbox.c.trade_date == day,
        outbox.c.batch_kind == "daily",
    )).mappings()
    primary = False
    for row in rows:
        if "b1_retry" in row["stats"] or ":b1_slot=1719:" in row["idempotency_key"]:
            if not is_b1_1719(row):
                return False
        elif routine(conn, row):
            if row["batch_seq"] == 0:
                primary = benchmark_before_report(row["created_at"])
        else:
            continue
        if not _closed(row, grant, day, at):
            return False
    return primary


def _window(
    conn: Connection, grant: Grant, now: datetime, phase: Phase,
) -> tuple[date, ...] | None:
    day = now.astimezone(BEIJING).date()
    cal = trading_calendar.c
    if (
        not conn.scalar(select(cal.is_open).where(cal.date == day))
        or not _authorised(conn, grant, now)
        or routine_close_pending(conn, now)
        or _halted(conn, True) or _halted(conn, False)
    ):
        return None
    if phase == "prefetch":
        return (day,)
    ready, issues = daily_bars_ready(conn, grant.owner, day, now=now)
    if not ready or issues or not _settled(conn, grant, day, now):
        return None
    days: tuple[date, ...] = tuple(reversed(conn.scalars(select(cal.date).where(
        cal.is_open.is_(True), cal.date <= day,
    ).order_by(cal.date.desc()).limit(SESSIONS)).all()))
    if len(days) != SESSIONS:
        return None
    start = days[0]
    covered = conn.scalars(select(cal.date).where(cal.date.between(start, day))).all()
    if len(covered) != (day - start).days + 1:
        return None
    codes = [c for c in _ordered_universe(conn, grant.owner, day) if SH_SZ_CODE.fullmatch(c)]
    if not codes:
        return None
    try:
        for code in codes[:SYMBOLS]:
            _references(conn, grant, code, days, now)
    except ValueError:
        # A reference may commit on a later tick. Never consume the phase on a partial window.
        return None
    return days


@dataclass
class _Ledger:
    engine: Engine
    grant: Grant
    day: date
    phase: Phase
    reserved: bool = False

    def key(self, phase: Phase) -> UUID:
        scope = f"{STEP}/{self.grant.owner}/{self.grant.licence}/{self.day}/{phase}"
        return uuid5(NAMESPACE_URL, scope)

    def claim(self, conn: Connection, now: datetime) -> bool:
        if self.phase == "close":
            prior = conn.execute(select(runs.status, runs.stats).where(
                runs.id == self.key("prefetch"),
            ).with_for_update()).first()
            # Never retry a possibly sent jnfh from a dead or interrupted prefetch.
            if prior and (
                prior.status == "running" or prior.stats["requests"] != prior.stats["answered"]
            ):
                return False
        return conn.scalar(insert(pipeline_runs).values(
            id=self.key(self.phase), kind="daily_batch", run_date=self.day, step=STEP,
            started_at=now, status="running", stats={
                "user_id": str(self.grant.owner), "licence_id": str(self.grant.licence),
                "phase": self.phase, "requests": 0, "answered": 0, "cancelled": 0,
            },
        ).on_conflict_do_nothing(index_elements=[runs.id]).returning(runs.id)) is not None

    def reserve(self) -> None:
        # Called inside single_egress immediately before the shared wire charge. Lock both
        # phase rows in stable order. A dead process leaves its attempted call counted.
        with self.engine.begin() as conn:
            rows = conn.execute(select(runs.id, runs.stats, runs.status).where(
                runs.id.in_([self.key("prefetch"), self.key("close")]),
            ).order_by(runs.id).with_for_update()).all()
            current = next(r for r in rows if r.id == self.key(self.phase))
            if (
                current.status != "running" or self.reserved
                or current.stats["requests"] >= LIMITS[self.phase]
                or sum(r.stats["requests"] for r in rows) >= min(self.grant.cap, DAY_CAP)
            ):
                raise egress.EgressDenied("core_denied")
            conn.execute(update(pipeline_runs).where(runs.id == current.id).values(
                stats={**current.stats, "requests": current.stats["requests"] + 1},
            ))
        self.reserved = True

    def _settle(self, *, cancelled: bool) -> None:
        if not self.reserved:
            return
        # Observer errors are isolated by egress. A later pre-send refusal must
        # never refund this attempt if its settlement transaction fails.
        self.reserved = False
        key = self.key(self.phase)
        with self.engine.begin() as conn:
            stats = dict(conn.execute(
                select(runs.stats).where(runs.id == key).with_for_update()
            ).scalar_one())
            if cancelled:
                stats["requests"] -= 1
                stats["cancelled"] += 1
            else:
                stats["answered"] += 1
            conn.execute(update(pipeline_runs).where(runs.id == key).values(stats=stats))

    def cancel(self) -> None:
        self._settle(cancelled=True)

    def observe(self, event: str, _: dict[str, object]) -> None:
        if event == "response":
            self._settle(cancelled=False)
        elif event == "error":
            # The peer may have received it. Never refund this attempt on a later refusal.
            self.reserved = False

    def charged(self) -> int:
        with self.engine.connect() as conn:
            return int(conn.execute(select(runs.stats).where(
                runs.id == self.key(self.phase),
            )).scalar_one()["requests"])


def tick(
    engine: Engine, core: IngestCore, settings: Settings, *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    pause: Callable[[float], None] = time.sleep,
) -> BatchResult | None:
    if not settings.vendor_adjustment_enabled or settings.daily_bars_source != "mairui":
        return None
    now = clock()
    if now.utcoffset() is None or verification_is_offline():
        return None
    day = now.astimezone(BEIJING).date()
    phase: Phase
    if _at(day, 15, 35) <= now < _at(day, 17, 0):
        phase = "prefetch"
        wire_limit = read_limit = limit = _at(day, 17, 0)
    elif _at(day, 17, 21) <= now < _at(day, 17, 28, 30):
        phase = "close"
        wire_limit = _at(day, 17, 28, 30)
        read_limit = _at(day, 17, 28, 55)
        limit = decision_cutoff(day)
    else:
        return None
    grant = _grant(now)
    if grant is None:
        return None
    ledger = _Ledger(engine, grant, day, phase)
    key = ledger.key(phase)

    def enabled() -> bool:
        at = clock()
        return (
            settings.vendor_adjustment_enabled and not verification_is_offline()
            and at.astimezone(BEIJING).date() == day and at < limit and _grant(at) == grant
        )

    with engine.begin() as conn:
        if conn.scalar(select(runs.id).where(runs.id == key)):
            return None
        adjustment_sources.check_stop()
        egress.check_operator_pause()
        available = _window(conn, grant, now, phase)
        if available is None or not enabled() or clock() >= wire_limit:
            return None
        window: tuple[date, ...] = available
        if not ledger.claim(conn, now):
            return None

    def recheck(conn: Connection, at: datetime, code: str) -> None:
        if not _authorised(conn, grant, at):
            raise egress.EgressDenied("licence_unavailable")
        if phase == "close":
            if not _settled(conn, grant, day, at):
                raise egress.EgressDenied("higher_priority_pending")
            _references(conn, grant, code, window, at)

    status = "failed"
    try:
        result = run_vendor_adjustment_batch(
            engine, core, owner=grant.owner, anchor=day, start=window[0], phase=phase,
            expected_licence=grant.licence, enabled=enabled, cap=SYMBOLS,
            request_cap=min(LIMITS[phase], grant.cap), charged=ledger.charged, recheck=recheck,
            clock=clock, pause=pause,
            source_factory=partial(
                adjustment_sources.MairuiAdjustmentSource, read_deadline=read_limit,
                reserve=ledger.reserve, cancel=ledger.cancel, observe=ledger.observe,
            ),
        )
        status = result.status if result.id is not None else "skipped"
        return result
    finally:
        with engine.begin() as conn:
            conn.execute(update(pipeline_runs).where(runs.id == key).values(
                status=status, finished_at=clock(),
            ))
