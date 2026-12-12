"""Approval and evidence for the one-day, owner-scoped recovery."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping, Set
from typing import Any, TypedDict

from sqlalchemy import Connection, Row, case, func, or_, select
from sqlalchemy.engine import RowMapping
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest.daily_bars import KIND, SH_SZ_CODE
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING
from app.ingest.daily_bars_routine import ITEMS, routine
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_bars_outbox import codes_key
from app.marketdata.daily_finality import effective_daily_bars, final_at
from app.marketdata.daily_snapshot import active_licence_id

DAY = dt.date(2026, 11, 30)
TAG = "d1-1130"
APPROVAL_FIELDS = ("approved_scope", "frozen_targets", "approved_on", "max_calls")
SCOPE_CHANGED = "daily_bars_recovery_scope_changed"
CAP_EXCEEDED = "daily_bars_recovery_cap_exceeded"
BJ_HISTORY_STEP = "daily_bars.bj_history"
UNFILLABLE_REASONS = {
    "suspension_unverified": "suspension_row_exists_unverified",
    "early_not_final": "early_not_final",
    "business_row_unreadable": "business_row_unreadable",
    "licence_unavailable": "licence_unavailable",
}


class OwnerTarget(TypedDict):
    codes: list[str]
    licence_id: str | None


def targets(conn: Connection, day: dt.date, now: dt.datetime) -> dict[str, OwnerTarget]:
    """Freeze the current universe and licence of the sole approved original owner."""
    candidates = ITEMS.where(outbox.c.kind == KIND, outbox.c.trade_date == day)
    original_ids = {
        row["user_id"]
        for row in conn.execute(candidates).mappings()
        if routine(conn, row) and "recovery" not in row["stats"]
    }
    owners = conn.scalars(
        select(users.c.id)
        .where(users.c.id.in_(original_ids), users.c.status == "approved")
        .limit(2)
    ).all()
    if len(owners) != 1:
        return {}

    owner = owners[0]
    return {str(owner): owner_target(conn, owner, day, now)}


def owner_target(
    conn: Connection, owner: uuid.UUID, day: dt.date, now: dt.datetime
) -> OwnerTarget:
    """Resolve an owner's current universe and active licence."""
    licence = active_licence_id(conn, owner, now)
    return {
        "codes": daily_universe(conn, owner, day),
        "licence_id": str(licence) if licence is not None else None,
    }


def digest(day: dt.date, tag: str, frozen: Mapping[str, OwnerTarget]) -> str:
    document = {"trade_date": day.isoformat(), "recovery": tag, "owners": frozen}
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def window_issue(conn: Connection, day: dt.date, now: dt.datetime) -> str | None:
    bj = now.astimezone(BEIJING)
    if bj.time() >= BACKFILL_LATEST_START:
        return f"北京时间最晚启动守卫 {BACKFILL_LATEST_START:%H:%M}"
    if bj < dt.datetime.combine(day, dt.time(15), BEIJING):
        return "trade date has not closed"
    opened = conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == bj.date())
    )
    if opened is None:
        return "calendar_not_covered"
    if bj.time() == dt.time() or (opened and bj.time() < dt.time(15)):
        return "outside post-close recovery window"
    if opened and dt.time(17) <= bj.time() < dt.time(17, 45):
        return "open-day 17:00-17:45 Beijing lock window"
    return None


def scope_matches(
    conn: Connection,
    day: dt.date,
    owner: uuid.UUID,
    codes: list[str],
    now: dt.datetime,
    approval: Mapping[str, Any],
    licence: uuid.UUID,
) -> bool:
    if day != DAY or approval.get("tag") != TAG:
        return False
    current = targets(conn, day, now)
    target = current.get(str(owner))
    return bool(
        len(current) == 1 and target
        and target["licence_id"]
        and str(licence) == target["licence_id"]
        and set(codes) <= set(target["codes"])
        and approval.get("approved_on") == now.astimezone(BEIJING).date().isoformat()
        and current == approval.get("frozen_targets")
        and digest(day, TAG, current) == approval.get("approved_scope")
    )


def legacy_attempt_scope(item: RowMapping) -> set[str] | None:
    """Treat every member of a completed pre-ledger list as possibly sent."""
    stats = item["stats"]
    if (item["status"] != "done" or item["error_code"] is not None
            or item["attempted_at"] is None or item["finished_at"] is None
            or item["kind"] != KIND or item["batch_kind"] != "backfill"
            or item["window_trading_days"] != 1 or item["batch_seq"] != 0
            or item["step"] != "daily_bars.fetch" or item["run_kind"] != "daily_batch"
            or item["run_date"] != item["trade_date"] or not isinstance(stats, dict)
            or stats.get("user_id") != str(item["user_id"])
            or type(stats.get("window_trading_days")) is not int
            or stats["window_trading_days"] != 1
            or {"plan", "remaining", "reserved", "settled", "universe", "call_cap",
                "recovery", "auto_gapfill"} & stats.keys()):
        return None
    codes = stats.get("codes_filter")
    if (not isinstance(codes, list) or not codes
            or type(stats.get("codes")) is not int or stats["codes"] != len(codes)
            or not all(isinstance(code, str) and SH_SZ_CODE.fullmatch(code) for code in codes)
            or codes != sorted(set(codes))):
        return None
    key = f"{item['user_id']}:{item['trade_date']}:1:backfill:0{codes_key(codes)}"
    return set(codes) if item["idempotency_key"] == key else None


def prior_attempts(conn: Connection, owner: uuid.UUID, day: dt.date, *,
                   exempt_settled: Mapping[str, uuid.UUID | Set[uuid.UUID]] | None = None,
                   exempt_uncertain: Mapping[str, uuid.UUID] | None = None) -> set[str] | None:
    """Exclude attempted pages, or the entire verified scope of an older list.

    A named page is left out only for the caller that names it: a settled page through
    ``exempt_settled``, or a page whose single call ended with an unknown network result
    (``reserved=1, settled=0``) through ``exempt_uncertain``. Every other covering row still
    excludes the code, so the named page must be the only one covering that code-day.
    Callers that pass neither mapping see no change.
    """
    stats = pipeline_runs.c.stats
    later_sessions = (
        select(func.count())
        .select_from(trading_calendar)
        .where(
            trading_calendar.c.is_open.is_(True),
            trading_calendar.c.date > day,
            trading_calendar.c.date <= outbox.c.trade_date,
        )
        .correlate(outbox)
        .scalar_subquery()
    )
    rows = conn.execute(
        select(
            outbox.c.id,
            outbox.c.trade_date,
            outbox.c.window_trading_days,
            outbox.c.attempted_at,
            stats["plan"],
            stats["reserved"],
            stats["settled"],
        )
        .join_from(outbox, pipeline_runs)
        .where(
            outbox.c.user_id == owner,
            or_(
                outbox.c.trade_date == day,
                (outbox.c.trade_date > day)
                & (outbox.c.window_trading_days > 1)
                & (outbox.c.window_trading_days > later_sessions),
            ),
            or_(
                outbox.c.attempted_at.is_not(None),
                stats["reserved"].astext.is_not(None),
                stats["settled"].astext.is_not(None),
            ),
        )
    )
    excluded: set[str] = set()
    for item_id, end_day, window, attempted, plan, reserved, settled in rows:
        if not (attempted or reserved or settled):
            continue
        if plan is None and reserved is None and settled is None:
            item = conn.execute(ITEMS.where(outbox.c.id == item_id)).mappings().one_or_none()
            scope = legacy_attempt_scope(item) if item is not None else None
            if scope is None:
                return None
            excluded.update(scope)
            continue
        if (
            not isinstance(plan, list)
            or type(reserved) is not int
            or not 0 < reserved <= len(plan)
            or (settled is not None and (type(settled) is not int or not 0 <= settled <= reserved))
        ):
            return None
        for page in plan[:reserved]:
            if (
                not isinstance(page, list)
                or len(page) != 3
                or not all(isinstance(v, str) and v for v in page)
            ):
                return None
            code, start, end = page
            try:
                first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
            except ValueError:
                return None
            if (
                first > last
                or last > end_day
                or (window in (None, 1) and (first, last) != (end_day, end_day))
            ):
                return None
            if first <= day <= last:
                allowed = exempt_settled.get(code) if exempt_settled else None
                allowed_ids = (allowed,) if isinstance(allowed, uuid.UUID) else allowed or ()
                if item_id in allowed_ids and first == last == day and reserved == settled:
                    continue
                if (exempt_uncertain and exempt_uncertain.get(code) == item_id
                        and first == last == day and reserved == 1 and settled == 0):
                    continue
                excluded.add(code)
    return excluded


def cap_available(
    conn: Connection, tag: str, cap: object, *, additional: int, scope: str = "recovery"
) -> bool:
    """Caller holds the shared single-egress lease across count and reservation."""
    if type(cap) is not int or cap < 1:
        return False
    used = 0
    stats = pipeline_runs.c.stats
    attempted_at: ColumnElement[dt.datetime | None] = outbox.c.attempted_at
    ledger = outbox.join(pipeline_runs)
    if scope == "call_cap":
        # BJ uses the same tag budget, with independent run rows and no consumer outbox.
        is_bj_history = pipeline_runs.c.step == BJ_HISTORY_STEP
        attempted_at = case((is_bj_history, pipeline_runs.c.started_at),
                            else_=outbox.c.attempted_at)
        ledger = pipeline_runs.outerjoin(outbox)
    rows = select(
        attempted_at, stats["reserved"], stats["settled"], stats[scope]["max_calls"]
    ).select_from(ledger).where(stats[scope]["tag"].astext == tag)
    if scope == "call_cap":
        rows = rows.where(or_(outbox.c.id.is_not(None), is_bj_history))
    for attempted, reserved, settled, row_cap in conn.execute(rows):
        if reserved is None and attempted is None:
            reserved = 0
        if (
            type(reserved) is not int
            or reserved < 0
            or (attempted and not reserved)
            or (settled is not None and (type(settled) is not int or not 0 <= settled <= reserved))
            or (scope == "call_cap" and (type(row_cap) is not int or row_cap != cap))
        ):
            return False  # Unknown legacy charge cannot prove remaining budget.
        used += reserved
    return used + additional <= cap


def _verified_suspension(
    conn: Connection,
    row: Row[Any],
    owner: uuid.UUID,
    now: dt.datetime,
) -> bool:
    if row.volume not in (None, 0):  # Positive volume contradicts a suspension.
        return False
    daily_bars = effective_daily_bars(conn, now)
    v = daily_bars.c
    prior = (
        select(v.code)
        .join_from(
            daily_bars,
            trading_calendar,
            trading_calendar.c.date == v.trade_date,
        )
        .where(
            trading_calendar.c.is_open.is_(True),
            v.volume > 0,
            v.code == row.code,
            v.adj_type == "none",
            v.trade_date < row.trade_date,
            v.source == "mairui",
            v.source_licence_id == row.source_licence_id,
            v.is_suspended.is_(False),
            *(v[k].is_not(None) for k in ("open", "high", "low", "close")),
            v.fetched_at
            >= (v.trade_date + dt.time(15)).self_group().op("AT TIME ZONE")("Asia/Shanghai"),
            v.fetched_at <= now,
        )
    )
    if not conn.scalar(select(prior.exists())):
        return False
    runs = (
        select(pipeline_runs.c.stats)
        .join_from(outbox, pipeline_runs)
        .where(
            outbox.c.user_id == owner,
            outbox.c.source_licence_id == row.source_licence_id,
            outbox.c.trade_date == row.trade_date,
            outbox.c.status == "done",
            outbox.c.receipt_digest != "",
            pipeline_runs.c.kind == "daily_batch",
            pipeline_runs.c.step == "daily_bars.fetch",
            pipeline_runs.c.run_date == row.trade_date,
            pipeline_runs.c.stats["user_id"].astext == str(owner),
            outbox.c.attempted_at <= row.fetched_at,
            outbox.c.finished_at >= row.fetched_at,
            outbox.c.finished_at <= now,
            pipeline_runs.c.status.in_(("ok", "partial")),
        )
    )
    page = [row.code, row.trade_date.isoformat(), row.trade_date.isoformat()]
    for stats in conn.scalars(runs):
        settled, plan = stats.get("settled"), stats.get("plan")
        if (
            type(settled) is int
            and isinstance(plan, list)
            and 0 < settled <= len(plan)
            and settled == stats.get("reserved")
            and page in plan[:settled]
            and stats.get("inserted", 0) > 0
            and not stats.get("unchanged")
            and not stats.get("conflicts")
            and f"daily_bars_missing:{row.code}" not in stats.get("issues", [])
        ):
            return True
    return False


def bar_status(
    conn: Connection,
    row: Row[Any] | None,
    owner: uuid.UUID,
    licence: str | None,
    day: dt.date,
    now: dt.datetime,
) -> str:
    if licence is None:
        return "licence_unavailable"
    if row is None:
        return "missing"
    bound = row.source == "mairui" and str(row.source_licence_id) == licence
    visible = (
        row.fetched_at and dt.datetime.combine(day, dt.time(15), BEIJING) <= row.fetched_at <= now
    )
    if bound and row.fetched_at and row.fetched_at < final_at(day):
        bars = effective_daily_bars(conn, now)
        v = bars.c
        final = conn.execute(select(bars).where(
            v.code == row.code, v.trade_date == day, v.adj_type == "none",
            v.source == "mairui", v.source_licence_id == row.source_licence_id,
            v.fetched_at.between(final_at(day), now),
        )).first()
        if final is not None:
            row, visible = final, True
        elif visible and row.is_suspended is False:
            return "early_not_final"
    if row.is_suspended is True and bound:
        if visible and _verified_suspension(conn, row, owner, now):
            return "suspended_verified"
        return "suspension_unverified"
    if (
        bound
        and visible
        and row.is_suspended is False
        and None not in (row.open, row.high, row.low, row.close)
    ):
        return "readable"
    return "business_row_unreadable"
