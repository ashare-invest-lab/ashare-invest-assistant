"""One owner-scoped P1 minute request per idle ingest maintenance pass after close."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import stat
import uuid
from collections.abc import Callable
from dataclasses import dataclass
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
from app.ingest.daily_bars_consumer import HALTED
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_bars_routine import ITEMS, routine
from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_history import current_history_codes, expected_slots
from app.ingest.mode import verification_is_offline
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_finality import final_daily_bar_clause
from app.marketdata.daily_snapshot import active_licence_id

RECEIPT = Path("/run/aia/receipts/personal-minute-close.json")
REQUESTER = "personal.close.minute"
ENDPOINT = "mairui.hsstock.today.1m"
START, END = dt.time(17, 50), dt.time(17, 58)


@dataclass(frozen=True)
class Grant:
    owner: uuid.UUID
    licence: uuid.UUID
    cap: int
    digest: str


def _grant(now: dt.datetime) -> Grant | None:
    """Use the protected receipts mount. Absence or an unproved quota disables egress."""
    if RECEIPT.parent.resolve() != RECEIPT.parent.absolute():
        return None
    try:
        parent = RECEIPT.parent.stat()
        if parent.st_uid != 0 or parent.st_mode & 0o022:
            return None
        fd = os.open(RECEIPT, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o444
                or info.st_uid != 0
                or info.st_size > 8192
            ):
                return None
            raw = os.read(fd, 8193)
        finally:
            os.close(fd)
        obj = json.loads(raw)
        if set(obj) != {
            "kind",
            "endpoint",
            "user_id",
            "licence_id",
            "not_before",
            "expires_at",
            "quota_basis",
            "quota_reference",
            "max_calls_per_licence_day",
        }:
            return None
        cap = obj["max_calls_per_licence_day"]
        if (
            obj["kind"] != REQUESTER
            or obj["endpoint"] != ENDPOINT
            or obj["quota_basis"] != "rate_only"
            or not isinstance(obj["quota_reference"], str)
            or not obj["quota_reference"].strip()
            or type(cap) is not int
            or cap <= 0
        ):
            return None
        start, end = (dt.datetime.fromisoformat(obj[key]) for key in ("not_before", "expires_at"))
        if not start <= now < end:
            return None
        return Grant(
            uuid.UUID(obj["user_id"]),
            uuid.UUID(obj["licence_id"]),
            cap,
            hashlib.sha256(raw).hexdigest(),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _matching(conn: Connection, grant: Grant, day: dt.date, now: dt.datetime) -> tuple[str, ...]:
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
    codes = current_history_codes(conn, grant.owner, day)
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
    return tuple(
        conn.scalars(
            select(s.code)
            .where(
                s.code.in_(codes),
                s.listing_status == "listed",
                ~suspended,
                or_(s.list_date.is_(None), s.list_date <= day),
                or_(s.delist_date.is_(None), s.delist_date > day),
            )
            .order_by(s.code)
        )
    )


def _complete(
    conn: Connection, code: str, licence: uuid.UUID, grid: tuple[dt.datetime, ...], now: dt.datetime
) -> bool:
    b = minute_bars.c
    ranked = (
        select(b.ts, b.open, b.high, b.low, b.close, b.amount, b.volume, b.is_final, b.fetched_at)
        .where(
            b.code == code,
            b.source == "mairui",
            b.source_licence_id == licence,
            b.ts.between(grid[0], grid[-1]),
            b.fetched_at <= now,
            b.ts <= now,
        )
        .distinct(b.ts)
        .order_by(b.ts, b.revision.desc(), b.row_id.desc())
        .subquery()
    )
    v = ranked.c
    valid = select(v.ts).where(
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
    return set(grid).issubset(conn.scalars(valid))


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


def _spent(conn: Connection, grant: Grant, day: dt.date) -> tuple[set[uuid.UUID], int]:
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    attempts = conn.execute(
        select(calls.c.id, calls.c.licence_id, calls.c.status, calls.c.mairui_code).where(
            calls.c.requester == REQUESTER,
            calls.c.endpoint_key == ENDPOINT,
            calls.c.requested_at >= start,
            calls.c.requested_at < start + dt.timedelta(days=1),
        )
    ).all()
    same_licence = [row for row in attempts if row.licence_id == grant.licence]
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


def tick(engine: Engine, core: IngestCore, *, clock: Callable[[], dt.datetime]) -> None:
    now = clock().astimezone(BEIJING)
    if not START <= now.time() < END or verification_is_offline():
        return
    grant = _grant(now)
    if grant is None or core.scheduler.has_pending_before(Priority.P1):
        return
    day = now.date()
    grid = expected_slots(day)
    with engine.connect() as conn:
        used, spent = _spent(conn, grant, day)
        if spent >= grant.cap or _routine_due(conn, day):
            return
        code = next(
            (
                s
                for s in _matching(conn, grant, day, now)
                if _claim_id(grant.owner, day, s) not in used
                and not _complete(conn, s, grant.licence, grid, now)
            ),
            None,
        )
    if code is None:
        return
    attempt = _claim_id(grant.owner, day, code)
    claimed: dt.datetime | None = None

    def reserve() -> None:
        nonlocal claimed
        at = clock().astimezone(BEIJING)
        if (
            at.date() != day
            or not START <= at.time() < END
            or _grant(at) != grant
            or core.scheduler.has_pending_before(Priority.P1)
        ):
            raise DailyHaltError("personal_minute_scope_changed")
        with engine.begin() as conn:
            lock = f"{REQUESTER}:{day}"
            if not conn.scalar(
                text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k,0))"), {"k": lock}
            ):
                raise DailyHaltError("personal_minute_busy")
            previous, consumed = _spent(conn, grant, day)
            if (
                attempt in previous
                or consumed >= grant.cap
                or code not in _matching(conn, grant, day, at)
                or _complete(conn, code, grant.licence, grid, at)
            ):
                raise DailyHaltError("personal_minute_scope_changed")
            # Serialize the final priority decision against durable daily enqueue/update.
            # Never wait on the planner or delay its request while waiting for upstream.
            conn.exec_driver_sql("LOCK TABLE app.daily_bars_outbox IN SHARE MODE NOWAIT")
            if _routine_due(conn, day):
                raise DailyHaltError("personal_minute_yield_daily")
            at = clock().astimezone(BEIJING)
            if at.date() != day or not START <= at.time() < END or _grant(at) != grant:
                raise DailyHaltError("personal_minute_scope_changed")
            conn.execute(
                calls.insert().values(
                    id=attempt,
                    requested_at=at,
                    requester=REQUESTER,
                    endpoint_key=ENDPOINT,
                    priority="P1",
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
            before_send=reserve,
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
                or _grant(received) != grant
                or code not in _matching(conn, grant, day, received)
            ):
                note = "scope_changed"
            elif not isinstance(response.body, list):
                note = "invalid_response_shape"
            else:
                bars, rejected = _strict(code, day, response.body)
                today._write_bars(conn, bars, licence_id=grant.licence, fetched_at=received)
                complete = _complete(conn, code, grant.licence, grid, received)
                state = "done" if complete and not rejected else "failed"
                note = "complete" if state == "done" else "partial_or_invalid"
        conn.execute(
            update(calls).where(key).values(status=state, mairui_code=note, finished_at=clock())
        )
