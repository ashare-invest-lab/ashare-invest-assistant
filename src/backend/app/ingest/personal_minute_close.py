"""Post-close minute collection for separately granted personal and listed scopes."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from itertools import batched
from pathlib import Path

from sqlalchemy import Connection, Engine, String, cast, func, or_, select, text, update

from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, minute_bars, securities, trading_calendar
from app.db.tables.ops import ingest_request_log as calls
from app.db.tables.users import users
from app.ingest import egress
from app.ingest import minute_bars_today as today
from app.ingest.core import IngestCore
from app.ingest.daily_bars import KIND as DAILY_BARS_KIND
from app.ingest.daily_bars import listed_sh_sz_history_codes
from app.ingest.daily_bars_consumer import HALTED, next_daily_work
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_bars_routine import ITEMS, routine
from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_history import current_history_codes, expected_slots
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant, read_rate_grant
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_finality import final_daily_bar_clause
from app.marketdata.daily_snapshot import active_licence_id

RECEIPT = Path("/run/aia/receipts/personal-minute-close.json")
REQUESTER = "personal.close.minute"
LISTED_REQUESTER = "listed.close.minute"
LISTED_RECEIPT = RECEIPT.with_name("listed-minute-close.json")
ENDPOINT = "mairui.hsstock.today.1m"
START, END = dt.time(17, 50), dt.time(17, 58)


def _grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(now, receipt=RECEIPT, requester=REQUESTER, endpoint=ENDPOINT)


def _listed_grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(
        now, receipt=LISTED_RECEIPT, requester=LISTED_REQUESTER, endpoint=ENDPOINT
    )


def _matching(conn: Connection, grant: Grant, day: dt.date, now: dt.datetime,
              *, listed: bool = False) -> tuple[str, ...]:
    if not conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)):
        return ()
    if (
        not conn.scalar(
            select(users.c.id).where(
                users.c.id == grant.owner,
                users.c.status == "approved",
                users.c.deleted_at.is_(None),
            )
        )
        or active_licence_id(conn, grant.owner, now) != grant.licence
    ):
        return ()
    if listed:
        codes = set(listed_sh_sz_history_codes(conn, day))
        if now.astimezone(BEIJING).time() < END:
            # Leave the personal set to its existing P1 maintenance window.
            codes.difference_update(current_history_codes(conn, grant.owner, day))
    else:
        codes = set(current_history_codes(conn, grant.owner, day))
    s = securities.c
    daily = daily_bars.c
    suspended = (
        select(daily.code)
        .where(
            daily.code == s.code,
            daily.trade_date == day,
            daily.adj_type == "none",
            daily.source == "mairui",
            daily.source_licence_id == grant.licence,
            daily.is_suspended.is_(True),
            daily.fetched_at <= now,
            final_daily_bar_clause(daily.trade_date, daily.fetched_at),
        )
        .exists()
    )
    stmt = select(s.code).where(
        s.code.in_(codes),
        ~suspended,
        or_(s.list_date.is_(None), s.list_date <= day),
        or_(s.delist_date.is_(None), s.delist_date > day),
    )
    if not listed:
        stmt = stmt.where(s.listing_status == "listed")
    return tuple(conn.scalars(stmt.order_by(s.code)))


def _complete_codes(
    conn: Connection, codes: tuple[str, ...], licence: uuid.UUID,
    grid: tuple[dt.datetime, ...], now: dt.datetime,
) -> set[str]:
    b = minute_bars.c
    ranked = (
        select(b.code, b.ts, b.open, b.high, b.low, b.close, b.amount, b.volume,
               b.is_final, b.fetched_at)
        .where(
            b.code.in_(codes),
            b.source == "mairui",
            b.source_licence_id == licence,
            b.ts.between(grid[0], grid[-1]),
            b.ts.in_(grid),
            b.fetched_at <= now,
            b.ts <= now,
        )
        .distinct(b.code, b.ts)
        .order_by(b.code, b.ts, b.revision.desc(), b.row_id.desc())
        .subquery()
    )
    v = ranked.c
    valid = select(v.code).where(
        v.fetched_at >= v.ts,
        v.is_final.is_not(None),
        v.low > 0,
        v.high < float("inf"),
        v.open.between(v.low, v.high),
        v.close.between(v.low, v.high),
        v.volume >= 0,
        v.volume < float("inf"),
        v.amount >= 0,
        v.amount < float("inf"),
    )
    return set(conn.scalars(valid.group_by(v.code).having(func.count() == len(grid))))


def _complete(
    conn: Connection, code: str, licence: uuid.UUID, grid: tuple[dt.datetime, ...], now: dt.datetime
) -> bool:
    return code in _complete_codes(conn, (code,), licence, grid, now)


def _first_gap(
    conn: Connection, codes: tuple[str, ...], used: set[uuid.UUID], grant: Grant,
    day: dt.date, grid: tuple[dt.datetime, ...], now: dt.datetime,
) -> str | None:
    unclaimed = (code for code in codes if _claim_id(grant.owner, day, code) not in used)
    for batch in batched(unclaimed, 128):
        complete = _complete_codes(conn, batch, grant.licence, grid, now)
        for code in batch:
            if code not in complete:
                return code
    return None


def _claim_id(owner: uuid.UUID, day: dt.date, code: str) -> uuid.UUID:
    # Keep an unresolved same-day send consumed even if the operator rotates the licence.
    return uuid.uuid5(owner, f"{ENDPOINT}:{day.isoformat()}:{code}")


def _routine_due(conn: Connection, day: dt.date) -> bool:
    # The P1 consumer hydrates its in-memory scheduler only after reading this outbox.
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    log = calls.c
    unknown = select(log.id).where(
        log.requested_at >= start, log.requested_at < start + dt.timedelta(days=1),
        log.requester == "ingest", log.priority == "P1", log.endpoint_key == "daily_bars.history",
        func.starts_with(log.dedup_key, "transport:" + cast(outbox.c.id, String) + ":"),
        log.status != "dropped",
        (log.status == "queued") | log.finished_at.is_(None)
        | ((log.status == "failed") & (func.coalesce(log.http_status, 0) == 0)),
    ).exists()
    outstanding = ITEMS.where(outbox.c.kind == DAILY_BARS_KIND, outbox.c.trade_date == day,
        outbox.c.status.in_(("pending", "running")) | HALTED | unknown)
    return any(routine(conn, item) for item in conn.execute(outstanding).mappings())


def _spent(
    conn: Connection, grant: Grant, day: dt.date, requester: str = REQUESTER,
) -> tuple[set[uuid.UUID], int]:
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    attempts = conn.execute(
        select(calls.c.id, calls.c.licence_id, calls.c.status, calls.c.mairui_code,
               calls.c.requester).where(
            calls.c.requester.in_((REQUESTER, LISTED_REQUESTER)),
            calls.c.endpoint_key == ENDPOINT,
            calls.c.requested_at >= start,
            calls.c.requested_at < start + dt.timedelta(days=1),
        )
    ).all()
    same_licence = [
        row for row in attempts if row.licence_id == grant.licence and row.requester == requester
    ]
    if any(
        row.status == "queued"
        or (
            row.status == "failed" and row.mairui_code not in {"partial_or_invalid", "data_missing"}
        )
        for row in same_licence
    ):
        return {row.id for row in attempts}, grant.cap
    return {row.id for row in attempts}, len(same_licence)


def _strict(code: str, day: dt.date, body: object) -> tuple[list[today.MinuteBar], int]:
    # Conflicting or invalid variants invalidate that timestamp. Never pad a missing minute.
    if not isinstance(body, list):
        raise ValueError("invalid_response_shape")
    allowed = set(expected_slots(day)) | {dt.datetime.combine(day, dt.time(9, 30), BEIJING)}
    by_time: dict[dt.datetime, today.MinuteBar] = {}
    invalid: set[dt.datetime] = set()
    rejected = 0
    for raw in body:
        try:
            ts = today._bar_end(raw.get("t")) if isinstance(raw, dict) else None
        except (ValueError, OverflowError):
            ts = None
        if ts is None or ts not in allowed:
            rejected += 1
            continue
        parsed = today.parse_today(code, day, [raw])
        if not parsed.bars:
            invalid.add(ts)
            continue
        bar = parsed.bars[0]
        o, h, low, c = (bar.ohlcva[k] for k in ("open", "high", "low", "close"))
        if o is None or h is None or low is None or c is None:
            invalid.add(ts)
            continue
        if not low <= min(o, c) <= max(o, c) <= h or (ts in by_time and by_time[ts] != bar):
            invalid.add(ts)
        else:
            by_time[ts] = bar
    return [bar for ts, bar in by_time.items() if ts not in invalid], rejected + len(invalid)


def tick(engine: Engine, core: IngestCore, *, clock: Callable[[], dt.datetime],
         listed: bool = False, idle: Callable[[], bool] | None = None,
         daily_enabled: bool = True) -> None:
    requester = LISTED_REQUESTER if listed else REQUESTER
    priority = Priority.P2 if listed else Priority.P1
    grant_at = _listed_grant if listed else _grant

    def in_window(at: dt.datetime) -> bool:
        # Preserve the personal close window, including all six original calls.
        return at.time() >= dt.time(15) if listed else START <= at.time() < END

    def daily_due(conn: Connection, at: dt.datetime) -> bool:
        if listed:
            return daily_enabled and next_daily_work(
                conn, mairui=True, clock=lambda: at
            ) is not None
        return _routine_due(conn, at.date())

    now = clock().astimezone(BEIJING)
    if not in_window(now) or verification_is_offline():
        return
    grant = grant_at(now)
    if (grant is None or core.scheduler.has_pending_before(priority)
            or (idle is not None and not idle())):
        return
    day = now.date()
    grid = expected_slots(day)
    with engine.connect() as conn:
        used, spent = _spent(conn, grant, day, requester)
        if spent >= grant.cap or daily_due(conn, now):
            return
        codes = _matching(conn, grant, day, now, listed=listed)
        code = _first_gap(conn, codes, used, grant, day, grid, now)
    if code is None:
        return
    attempt = _claim_id(grant.owner, day, code)
    claimed: dt.datetime | None = None

    def reserve() -> None:
        nonlocal claimed
        at = clock().astimezone(BEIJING)
        if (
            at.date() != day
            or not in_window(at)
            or grant_at(at) != grant
            or core.scheduler.has_pending_before(priority)
            or (idle is not None and not idle())
        ):
            raise DailyHaltError("personal_minute_scope_changed")
        with engine.begin() as conn:
            lock = f"{ENDPOINT}:{day}"
            if not conn.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k,0))"), {"k": lock}
            ):
                raise DailyHaltError("personal_minute_busy")
            previous, consumed = _spent(conn, grant, day, requester)
            if (
                attempt in previous
                or consumed >= grant.cap
                or code not in _matching(conn, grant, day, at, listed=listed)
                or _complete(conn, code, grant.licence, grid, at)
            ):
                raise DailyHaltError("personal_minute_scope_changed")
            # Serialize the final priority decision against durable daily enqueue/update.
            # Never wait on the planner or delay its request while waiting for upstream.
            conn.exec_driver_sql("LOCK TABLE app.daily_bars_outbox IN SHARE MODE NOWAIT")
            if daily_due(conn, at):
                raise DailyHaltError("personal_minute_yield_daily")
            at = clock().astimezone(BEIJING)
            if at.date() != day or not in_window(at) or grant_at(at) != grant:
                raise DailyHaltError("personal_minute_scope_changed")
            conn.execute(
                calls.insert().values(
                    id=attempt,
                    requested_at=at,
                    requester=requester,
                    endpoint_key=ENDPOINT,
                    priority=priority.name,
                    dataset="minute_bars",
                    symbols_count=1,
                    licence_id=grant.licence,
                    dedup_key=str(attempt),
                    status="queued",
                )
            )
        claimed = at

    with egress.single_egress(engine) as lease:
        if lease is None:
            return
        response = today.fetch_today(
            code,
            day,
            max_calls=1,
            live=today.TodayEgress(engine, core, lease, grant.owner, grant.licence, clock),
            before_send=reserve, priority=priority,
        )
    if claimed is None:
        raise RuntimeError("personal_minute_missing_claim")
    if not response.status:
        return  # Unknown transport outcome retains the claim across restarts.
    received = clock()
    key = (calls.c.id == attempt) & (calls.c.requested_at == claimed) & (calls.c.status == "queued")
    with engine.begin() as conn:
        conn.execute(update(calls).where(key).values(http_status=response.status))
    note = response.signal.value
    state = "failed"
    with engine.begin() as conn:
        if response.status == 200 and response.signal is Signal.OK:
            if (
                received < claimed
                or received.astimezone(BEIJING).date() != day
                or grant_at(received) != grant
                or code not in _matching(conn, grant, day, received, listed=listed)
            ):
                note = "scope_changed"
            elif not isinstance(response.body, list):
                note = "invalid_response_shape"
            else:
                bars, rejected = _strict(code, day, response.body)
                today._write_bars(conn, bars, licence_id=grant.licence, fetched_at=received,
                                  bulk_new=listed)
                complete = _complete(conn, code, grant.licence, grid, received)
                state = "done" if complete and not rejected else "failed"
                note = "complete" if state == "done" else "partial_or_invalid"
        conn.execute(
            update(calls).where(key).values(status=state, mairui_code=note, finished_at=clock())
        )
