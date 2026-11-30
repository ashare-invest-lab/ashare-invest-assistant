"""Read the frozen scope and close evidence for the one-day recovery plan."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Mapping
from typing import Any, TypedDict

from sqlalchemy import JSON, Connection, Date, Row, func, or_, select

from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest.daily_bars import KIND
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_snapshot import active_licence_id

DAY = dt.date(2026, 11, 30)
TAG = "d1-1130"


class OwnerTarget(TypedDict):
    codes: list[str]
    licence_id: str | None


def targets(conn: Connection, day: dt.date, now: dt.datetime) -> dict[str, OwnerTarget]:
    """Freeze the current universe and licence of the sole approved original owner."""
    stats = pipeline_runs.c.stats
    universe = stats["universe"]
    originals = (
        select(outbox.c.user_id)
        .join(pipeline_runs)
        .join_from(outbox, users)
        .join_from(outbox, trading_calendar, trading_calendar.c.date == outbox.c.trade_date)
        .where(
            outbox.c.kind == KIND,
            outbox.c.trade_date == day,
            outbox.c.batch_kind == "daily",
            outbox.c.window_trading_days.is_(None),
            func.timezone(BEIJING.key, outbox.c.created_at).cast(Date) == day,
            outbox.c.idempotency_key
            == func.concat(outbox.c.user_id, f":{day}:None:daily:", outbox.c.batch_seq),
            or_(universe.is_(None), universe.in_([JSON.NULL, [], {}, "", False, 0])),
            ~stats.has_key("codes_filter"),
            ~stats.has_key("recovery"),
            trading_calendar.c.is_open.is_(True),
            users.c.status == "approved",
        )
        .distinct()
        .limit(2)
    )
    owners = conn.scalars(originals).all()
    if len(owners) != 1:
        return {}

    owner = owners[0]
    licence = active_licence_id(conn, owner, now)
    return {
        str(owner): {
            "codes": daily_universe(conn, owner, day),
            "licence_id": str(licence) if licence is not None else None,
        }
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


def _verified_suspension(
    conn: Connection,
    row: Row[Any],
    owner: uuid.UUID,
    now: dt.datetime,
) -> bool:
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
