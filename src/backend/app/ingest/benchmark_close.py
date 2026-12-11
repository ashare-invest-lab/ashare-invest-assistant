"""Opt-in, licence-owned six-index updates on the existing idle ingest heartbeat."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Connection, Engine, select
from sqlalchemy.exc import NoResultFound

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import index_daily_bar_versions, raw_payloads, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.users import users
from app.ingest import daily_lists
from app.ingest.core import IngestCore
from app.ingest.daily_bars import KIND as DAILY_BARS_KIND
from app.ingest.daily_bars import history_query
from app.ingest.daily_bars_routine import ITEMS, routine, routine_close_pending
from app.ingest.daily_bars_schedule import benchmark_before_report
from app.ingest.index_bars import (
    BENCHMARK,
    HISTORY_PATH,
    LIST_PATH,
    IndexCollector,
    plan_window,
    request_key,
)
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant, read_rate_grant
from app.ingest.state import Priority
from app.ingest.vault import VaultError
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import active_licence_id
from app.master.daily_delivery import upstream_halted

ROOT = Path("/run/aia/receipts")
KIND = "index.benchmark.close"
CODES = (
    "000001.SH",
    "399001.SZ",
    "399006.SZ",
    "000300.SH",
    "000905.SH",
    "000688.SH",
)
DAILY_CAP = 7
SCOPE = ",".join((LIST_PATH, *(HISTORY_PATH.format(code=code) for code in CODES)))
PREFIX = "index-benchmark-close-"
CLOSE = dt.time(17, 10)
PROTECTED_START = dt.time(17, 10)
PROTECTED_END = dt.time(17, 45)
EARLY_GAP_START = dt.time(17, 16)
EARLY_WIRE_DEADLINE = dt.time(17, 18, 30)
EARLY_READ_DEADLINE = dt.time(17, 18, 55)
LATE_GAP_START = dt.time(17, 28, 35)
LATE_WIRE_DEADLINE = dt.time(17, 29, 35)
LATE_READ_DEADLINE = dt.time(17, 29, 55)


def _grant(path: Path, now: dt.datetime) -> Grant | None:
    grant = read_rate_grant(now, receipt=path, requester=KIND, endpoint=SCOPE)
    if grant and grant.cap == DAILY_CAP and path.name == f"{PREFIX}{grant.licence}.json":
        return grant
    return None


def _licence_authorised(conn: Connection, grant: Grant, at: dt.datetime) -> bool:
    licence = user_data_licence_status.c
    return bool(
        not upstream_halted(conn)
        and conn.scalar(
            select(users.c.id).where(
                users.c.id == grant.owner,
                users.c.status == "approved",
                users.c.deleted_at.is_(None),
            )
        )
        and active_licence_id(conn, grant.owner, at) == grant.licence
        and conn.scalar(select(licence.tier).where(licence.id == grant.licence)) == "diamond"
    )


def _eligible(conn: Connection, grant: Grant, day: dt.date, at: dt.datetime) -> bool:
    local = at.astimezone(BEIJING)
    return bool(
        local.date() == day
        and local.time() >= CLOSE
        and conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day))
        and _licence_authorised(conn, grant, at)
    )


def daily_used_endpoints(conn: Connection, grant: Grant, day: dt.date) -> list[str]:
    lower = dt.datetime.combine(day, dt.time(), BEIJING)
    log = ingest_request_log.c
    return list(
        conn.scalars(
            select(log.endpoint_key).where(
                log.requester == KIND,
                log.licence_id == grant.licence,
                log.status != "dropped",
                log.requested_at >= lower,
                log.requested_at < lower + dt.timedelta(days=1),
            )
        )
    )


def _pre_report_deadlines(at: dt.datetime) -> tuple[dt.datetime, dt.datetime] | None:
    local = at.astimezone(BEIJING)
    day = local.date()
    clock_time = local.time()
    if EARLY_GAP_START <= clock_time < EARLY_WIRE_DEADLINE:
        return (
            dt.datetime.combine(day, EARLY_WIRE_DEADLINE, BEIJING),
            dt.datetime.combine(day, EARLY_READ_DEADLINE, BEIJING),
        )
    if LATE_GAP_START <= clock_time < LATE_WIRE_DEADLINE:
        return (
            dt.datetime.combine(day, LATE_WIRE_DEADLINE, BEIJING),
            dt.datetime.combine(day, LATE_READ_DEADLINE, BEIJING),
        )
    return None


def _has_bar(conn: Connection, grant: Grant, day: dt.date, now: dt.datetime) -> bool:
    bar = index_daily_bar_versions.c
    covered = conn.scalars(
        select(bar.code).distinct().where(
            bar.code.in_(CODES),
            bar.licence_id == grant.licence,
            bar.trade_date == day,
            bar.seen_at <= now,
        )
    ).all()
    return len(covered) == len(CODES)


def _personal_close_settled(conn: Connection, grant: Grant, day: dt.date, at: dt.datetime) -> bool:
    rows = conn.execute(ITEMS.where(
        outbox.c.kind == DAILY_BARS_KIND, outbox.c.user_id == grant.owner,
        outbox.c.trade_date == day, outbox.c.batch_kind == "daily",
        outbox.c.window_trading_days.is_(None),
    ).order_by(outbox.c.batch_seq)).mappings()
    batches = [row for row in rows if routine(conn, row)]
    return bool(
        batches and batches[0]["batch_seq"] == 0
        and benchmark_before_report(batches[0]["created_at"])
        and all(
            row["source_licence_id"] == grant.licence and row["status"] == "done"
            and row["finished_at"] is not None and row["finished_at"] <= at
            and row["run_kind"] == "daily_batch"
            and row["step"] == "daily_bars.fetch" and row["run_date"] == day
            and row["stats"].get("recovery") is None
            and row["stats"].get("approval") is None
            for row in batches
        )
        and not routine_close_pending(conn, at)
    )


def _collect(
    engine: Engine,
    core: IngestCore,
    path: Path,
    grant: Grant,
    now: dt.datetime,
    clock: Callable[[], dt.datetime],
) -> bool:
    day = now.astimezone(BEIJING).date()
    calendar = trading_calendar.c
    deadlines = _pre_report_deadlines(now)
    wire_deadline, read_deadline = deadlines if deadlines is not None else (None, None)

    def early_ready(conn: Connection, at: dt.datetime) -> bool:
        return (
            deadlines is not None
            and _pre_report_deadlines(at) == deadlines
            and not core.scheduler.has_pending_before(Priority.P2)
            and _personal_close_settled(conn, grant, day, at)
        )

    def authorised(conn: Connection, at: dt.datetime) -> bool:
        local_time = at.astimezone(BEIJING).time()
        in_protected = PROTECTED_START <= local_time < PROTECTED_END
        return (
            not verification_is_offline()
            and _grant(path, at) == grant
            and _eligible(conn, grant, day, at)
            and not core.scheduler.has_pending_before(Priority.P2)
            and (not in_protected or early_ready(conn, at))
            and not routine_close_pending(conn, at)
        )

    with engine.connect() as conn:
        if not authorised(conn, now) or _has_bar(conn, grant, day, now):
            return False
        previous = conn.scalar(
            select(calendar.date)
            .where(calendar.is_open.is_(True), calendar.date < day)
            .order_by(calendar.date.desc())
            .limit(1)
        )
        # Do not infer a previous session across missing calendar dates.
        if previous is not None:
            covered = list(
                conn.scalars(select(calendar.date).where(calendar.date.between(previous, day)))
            )
            if len(covered) != (day - previous).days + 1:
                previous = None
        if previous is not None and _has_bar(conn, grant, previous, now):
            # An earlier two-session attempt keeps its original key for recovery, even
            # when another collection has since supplied the previous close.
            both = request_key(
                grant.licence,
                "initial",
                HISTORY_PATH.format(code=BENCHMARK),
                history_query(previous, day),
            )
            raw = raw_payloads.c
            if (
                conn.scalar(
                    select(raw.id).where(raw.endpoint == HISTORY_PATH, raw.params_hash == both)
                )
                is None
            ):
                previous = None
    start = previous or day
    window = plan_window(engine, authorised_start=start, through=day, kind="history")
    if window is None:
        return False

    def allow(conn: Connection, at: dt.datetime, endpoint: str) -> bool:
        if not authorised(conn, at):
            return False
        if _has_bar(conn, grant, day, at):
            return False
        # The shared egress lease encloses this check and the committed reservation.
        # Failed and unknown attempts keep their budget across process restarts.
        used = daily_used_endpoints(conn, grant, day)
        if len(used) >= grant.cap:
            return False
        return endpoint != "index_bars.list" or endpoint not in used

    def wire_allowed() -> bool:
        at = clock()
        with engine.connect() as conn:
            return authorised(conn, at) and not _has_bar(conn, grant, day, at)

    batch = IndexCollector(
        engine,
        core=core,
        owner=grant.owner,
        licence_id=grant.licence,
        secret=daily_lists.credential(engine, grant.licence),
        clock=clock,
        stop=daily_lists.STOP,
        halt=daily_lists.HALT,
        allow_reservation=allow,
        wire_allowed=wire_allowed,
        wire_deadline=wire_deadline,
        read_deadline=read_deadline,
        benchmark_close_ready=early_ready if deadlines is not None else None,
        requester=KIND,
    ).collect(window, authorised_start=start, codes=CODES, reuse_directory=True)
    return bool(batch.wire_calls or batch.deferred_reason)


def tick(engine: Engine, core: IngestCore, *, clock: Callable[[], dt.datetime]) -> None:
    now = clock()
    if (
        now.astimezone(BEIJING).time() < CLOSE
        or verification_is_offline()
        or daily_lists.STOP.exists()
        or daily_lists.HALT.exists()
    ):
        return
    for path in sorted(ROOT.glob(f"{PREFIX}*.json")):
        grant = _grant(path, now)
        if grant:
            try:
                if _collect(engine, core, path, grant, now, clock):
                    return
            except (NoResultFound, VaultError):
                # A removed or unreadable licence must not starve a different owner.
                continue
