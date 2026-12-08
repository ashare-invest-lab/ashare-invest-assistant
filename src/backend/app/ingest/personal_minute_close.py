"""Post-close minute collection for separately granted personal and listed scopes."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import uuid
from collections.abc import Callable
from itertools import batched, zip_longest
from math import ceil
from pathlib import Path

import redis
from sqlalchemy import Connection, Engine, Select, String, cast, func, or_, select, text, update

from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, minute_bars, securities, trading_calendar
from app.db.tables.ops import ingest_request_log as calls
from app.db.tables.users import users
from app.ingest import egress
from app.ingest import minute_bars_history as history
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
from app.ingest.rate_grant import Grant, HistoryGrant, read_rate_grant
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_finality import final_daily_bar_clause
from app.marketdata.daily_snapshot import active_licence_id

RECEIPT = Path("/run/aia/receipts/personal-minute-close.json")
REQUESTER = "personal.close.minute"
LISTED_REQUESTER = "listed.close.minute"
LISTED_RECEIPT = RECEIPT.with_name("listed-minute-close.json")
ENDPOINT = "mairui.hsstock.today.1m"
HISTORY_REQUESTER = "listed.close.minute.history"
HISTORY_ENDPOINT = "mairui.hsstock.pro.history.1m"
HISTORY_NETWORK_RESULT_UNCONFIRMED = "network_result_unconfirmed"
LISTED_HISTORY_RECEIPT = RECEIPT.with_name("listed-minute-history.json")
START, END = dt.time(17, 50), dt.time(17, 58)
_last_logged_yield: dict[str, dt.datetime] = {}


def _grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(now, receipt=RECEIPT, requester=REQUESTER, endpoint=ENDPOINT)


def _listed_grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(
        now, receipt=LISTED_RECEIPT, requester=LISTED_REQUESTER, endpoint=ENDPOINT
    )


def _history_grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(now, receipt=LISTED_HISTORY_RECEIPT, requester=HISTORY_REQUESTER,
                           endpoint=HISTORY_ENDPOINT, history=True)


def _history_deadline(conn: Connection, day: dt.date, now: dt.datetime) -> dt.datetime | None:
    # Claims are retained for 30 days. Require continuous calendar proof through today.
    local = now.astimezone(BEIJING)
    elapsed = (local.date() - day).days
    if not 0 < elapsed < 30:
        return None
    cal = trading_calendar.c
    sessions = conn.scalars(select(cal.is_open).where(cal.date.between(day, local.date()))
                            .order_by(cal.date)).all()
    if len(sessions) != elapsed + 1 or not sessions[0] or any(sessions[1:-1]):
        return None
    if sessions[-1]:
        return dt.datetime.combine(local.date(), dt.time(9, 15), BEIJING)
    return dt.datetime.combine(local.date() + dt.timedelta(days=1), dt.time(), BEIJING)


def _history_target(conn: Connection, day: dt.date, now: dt.datetime) -> bool:
    until = _history_deadline(conn, day, now)
    return until is not None and now < until


def _owner_allowed(conn: Connection, grant: Grant, now: dt.datetime) -> bool:
    approved = conn.scalar(select(users.c.id).where(
        users.c.id == grant.owner, users.c.status == "approved", users.c.deleted_at.is_(None),
    ))
    return approved is not None and active_licence_id(conn, grant.owner, now) == grant.licence


def _matching(conn: Connection, grant: Grant, day: dt.date, now: dt.datetime,
              *, listed: bool = False) -> tuple[str, ...]:
    if not conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)):
        return ()
    if not _owner_allowed(conn, grant, now):
        return ()
    if listed:
        codes = set(listed_sh_sz_history_codes(conn, day))
        if isinstance(grant, HistoryGrant):
            roster = json.dumps(sorted(codes), separators=(",", ":")).encode()
            if (not _history_target(conn, day, now)
                    or hashlib.sha256(roster).hexdigest() != grant.listed_codes_sha256):
                return ()
            codes.difference_update(grant.manual_attempts)
        elif now.astimezone(BEIJING).time() < END:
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
    ordered = tuple(conn.scalars(stmt.order_by(s.code)))
    if not listed:
        return ordered
    sh = (code for code in ordered if code.endswith(".SH"))
    sz = (code for code in ordered if code.endswith(".SZ"))
    return tuple(code for pair in zip_longest(sh, sz) for code in pair if code is not None)


def _visible_valid_slots(
    codes: tuple[str, ...], licence: uuid.UUID,
    grid: tuple[dt.datetime, ...], now: dt.datetime, amount_optional: bool = False,
) -> Select[tuple[str, dt.datetime]]:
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
    valid_amount = (v.amount >= 0) & (v.amount < float("inf"))
    if amount_optional:
        valid_amount = valid_amount | v.amount.is_(None)
    return select(v.code, v.ts).where(
        v.fetched_at >= v.ts,
        v.is_final.is_not(None),
        v.low > 0,
        v.high < float("inf"),
        v.open.between(v.low, v.high),
        v.close.between(v.low, v.high),
        v.volume >= 0,
        v.volume < float("inf"),
        valid_amount,
    )


def _complete_codes(
    conn: Connection, codes: tuple[str, ...], licence: uuid.UUID,
    grid: tuple[dt.datetime, ...], now: dt.datetime, amount_optional: bool = False,
) -> set[str]:
    valid = _visible_valid_slots(codes, licence, grid, now, amount_optional).subquery().c
    complete = select(valid.code).group_by(valid.code).having(func.count() == len(grid))
    return set(conn.scalars(complete))


def _complete(
    conn: Connection, code: str, licence: uuid.UUID, grid: tuple[dt.datetime, ...],
    now: dt.datetime, amount_optional: bool = False,
) -> bool:
    return code in _complete_codes(conn, (code,), licence, grid, now, amount_optional)


def _first_gap(
    conn: Connection, codes: tuple[str, ...], used: set[uuid.UUID], grant: Grant,
    day: dt.date, grid: tuple[dt.datetime, ...], now: dt.datetime,
) -> str | None:
    unclaimed = (code for code in codes if _claim_id(grant.owner, day, code) not in used)
    for batch in batched(unclaimed, 128):
        complete = _complete_codes(conn, batch, grant.licence, grid, now,
                                   isinstance(grant, HistoryGrant))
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
    *, at: dt.datetime,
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
    if isinstance(grant, HistoryGrant):
        log = calls.c
        target = day.isoformat()
        sent = conn.execute(select(log.id, log.licence_id, log.requested_at, log.dedup_key,
                                   log.status, log.mairui_code).where(
            log.requester == HISTORY_REQUESTER, log.endpoint_key == HISTORY_ENDPOINT,
            log.requested_at >= start, log.status != "dropped",
        )).all()
        used = {row.id for row in attempts} | {row.id for row in sent}
        owned = [row for row in sent if row.licence_id == grant.licence]
        target_rows = [row for row in owned if row.dedup_key == target]
        local_day = at.astimezone(BEIJING).date()
        wire_today = sum(row.requested_at.astimezone(BEIJING).date() == local_day for row in owned)
        if (len(target_rows) >= grant.total_cap or any(
                row.status == "queued"
                or (row.status == "failed" and row.mairui_code not in {
                    "partial_or_invalid", HISTORY_NETWORK_RESULT_UNCONFIRMED,
                })
                for row in target_rows)):
            return used, grant.cap
        return used, wire_today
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
         daily_enabled: bool = True, redis_client: redis.Redis | None = None) -> None:
    requester = LISTED_REQUESTER if listed else REQUESTER
    priority = Priority.P2 if listed else Priority.P1
    grant_at = _listed_grant if listed else _grant

    now = clock().astimezone(BEIJING)
    if verification_is_offline():
        return
    grant: Grant | None = None
    historical = _history_grant(now) if listed else None
    if isinstance(historical, HistoryGrant):
        with engine.connect() as conn:
            if _history_target(conn, historical.trade_date, now):
                grant = historical
                grant_at = _history_grant
                requester = HISTORY_REQUESTER
    if grant is None:
        grant = grant_at(now)
    if grant is None:
        return
    carry = isinstance(grant, HistoryGrant)
    day = grant.trade_date if isinstance(grant, HistoryGrant) else now.date()
    endpoint = HISTORY_ENDPOINT if carry else ENDPOINT
    backoff_key = f"ingest:{HISTORY_REQUESTER}:backoff:{grant.licence}"

    def in_window(at: dt.datetime) -> bool:
        # Preserve the personal close window, including all six original calls.
        if carry:
            return at.date() > day
        return at.time() >= dt.time(15) if listed else START <= at.time() < END

    def daily_due(conn: Connection, at: dt.datetime) -> bool:
        if listed:
            return daily_enabled and next_daily_work(
                conn, mairui=True, clock=lambda: at
            ) is not None
        return _routine_due(conn, at.date())

    if (not in_window(now) or core.scheduler.has_pending_before(priority)
            or (idle is not None and not idle())):
        return
    if listed:
        yield_until = egress._history_yield(engine, now)
        if yield_until is not None:
            previous = _last_logged_yield.get(requester)
            if previous is None or yield_until - previous >= dt.timedelta(seconds=60):
                logging.info("%s yielding until %s", requester, yield_until.isoformat())
                _last_logged_yield[requester] = yield_until
            return
        _last_logged_yield.pop(requester, None)
    grid = expected_slots(day)
    with engine.connect() as conn:
        used, spent = _spent(conn, grant, day, requester, at=now)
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
            (not carry and at.date() != day)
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
            previous, consumed = _spent(conn, grant, day, requester, at=at)
            if (
                attempt in previous
                or consumed >= grant.cap
                or code not in _matching(conn, grant, day, at, listed=listed)
                or _complete(conn, code, grant.licence, grid, at, amount_optional=carry)
            ):
                raise DailyHaltError("personal_minute_scope_changed")
            # Serialize the final priority decision against durable daily enqueue/update.
            # Never wait on the planner or delay its request while waiting for upstream.
            conn.exec_driver_sql("LOCK TABLE app.daily_bars_outbox IN SHARE MODE NOWAIT")
            if daily_due(conn, at):
                raise DailyHaltError("personal_minute_yield_daily")
            at = clock().astimezone(BEIJING)
            if at.date() != now.date() or not in_window(at) or grant_at(at) != grant:
                raise DailyHaltError("personal_minute_scope_changed")
            conn.execute(
                calls.insert().values(
                    id=attempt,
                    requested_at=at,
                    requester=requester,
                    endpoint_key=endpoint,
                    priority=priority.name,
                    dataset="minute_bars",
                    symbols_count=1,
                    licence_id=grant.licence,
                    dedup_key=day.isoformat() if carry else str(attempt),
                    status="queued",
                )
            )
        claimed = at

    def history_wire_allowed() -> bool:
        at = clock().astimezone(BEIJING)
        with engine.connect() as conn:
            if not _owner_allowed(conn, grant, at):
                return False
            until = _history_deadline(conn, day, at)
        # Recheck the actual clock after both the DB read and receipt read.
        return (until is not None and not verification_is_offline()
                and grant_at(clock()) == grant and at <= clock() < until)

    with egress.single_egress(engine) as lease:
        if lease is None:
            return
        live = today.TodayEgress(engine, core, lease, grant.owner, grant.licence, clock)
        if carry:
            if redis_client is None:
                return
            backoff = redis_client.get(backoff_key)
            if backoff is not None:
                if not isinstance(backoff, bytes):
                    raise DailyHaltError("listed_history_backoff_unavailable")
                if clock().timestamp() * 1000 < int(backoff):
                    return
            window = history.HistoryWindow(grid[0] - dt.timedelta(seconds=59), grid[-1],
                                           grid, grid, len(grid))
            try:
                response = history.fetch_history(
                    history.HistoryItem(code, window), live=live, max_calls=1,
                    before_send=reserve, wire_allowed=history_wire_allowed,
                )
            except egress.WireNetworkError as exc:
                if claimed is None or type(exc) is not egress.WireNetworkError:
                    raise
                # This transport call has exited locally. Its provider result is still
                # unknown, so keep the claim and its debit without blocking other codes.
                licence_state = core.state(grant.licence)
                # Reuse the exact core deadline, scoped to listed history on restart.
                until = max(filter(None, (licence_state.backoff_until, licence_state.paused_until)))
                remaining_ms = max(1, ceil((until - clock()).total_seconds() * 1000))
                until_ms = ceil(until.timestamp() * 1000)
                if not redis_client.set(backoff_key, until_ms, px=remaining_ms):
                    raise DailyHaltError("listed_history_backoff_persist_failed") from None
                with engine.begin() as conn:
                    conn.execute(update(calls).where(
                        calls.c.id == attempt, calls.c.requested_at == claimed,
                        calls.c.status == "queued",
                    ).values(status="failed", mairui_code=HISTORY_NETWORK_RESULT_UNCONFIRMED,
                             finished_at=clock()))
                return
            except egress.EgressDenied as exc:
                if claimed is None or exc.code != "wire_authorization_denied":
                    raise
                # Shared egress proved that transport was never reached. Keep its audit row.
                with engine.begin() as conn:
                    conn.execute(update(calls).where(
                        calls.c.id == attempt, calls.c.requested_at == claimed,
                        calls.c.status == "queued",
                    ).values(status="dropped", mairui_code=exc.code, finished_at=clock()))
                return
        else:
            response = today.fetch_today(code, day, max_calls=1, live=live,
                                         before_send=reserve, priority=priority)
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
                or (not carry and received.astimezone(BEIJING).date() != day)
                or grant_at(received) != grant
                or code not in _matching(conn, grant, day, received, listed=listed)
            ):
                note = "scope_changed"
            elif not isinstance(response.body, list):
                note = "invalid_response_shape"
            else:
                bars, rejected = _strict(code, day, response.body)
                if carry:
                    visible = _visible_valid_slots((code,), grant.licence, grid, received,
                                                   amount_optional=True)
                    covered = set(conn.execute(visible).scalars(1))
                    missing = set(grid) - covered
                    bars = [
                        bar for bar in bars
                        if bar.ts in missing and bar.ohlcva["volume"] is not None
                    ]
                today._write_bars(conn, bars, licence_id=grant.licence, fetched_at=received,
                                  bulk_new=listed)
                complete = _complete(conn, code, grant.licence, grid, received)
                state = "done" if complete and not rejected else "failed"
                note = "complete" if state == "done" else "partial_or_invalid"
                if carry and not complete and not rejected and _complete(
                    conn, code, grant.licence, grid, received, amount_optional=True,
                ):
                    state, note = "done", "complete_amount_missing"
        conn.execute(
            update(calls).where(key).values(status=state, mairui_code=note, finished_at=clock())
        )
