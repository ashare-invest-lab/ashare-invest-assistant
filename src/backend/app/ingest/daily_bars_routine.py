"""Shared outbox query and routine daily-bar classification."""

from __future__ import annotations

import datetime as dt
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, select
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs

BEIJING = ZoneInfo("Asia/Shanghai")
B1_START = dt.time(17, 19)
B1_DEADLINE = dt.time(17, 20, 30)

ITEMS = select(outbox, pipeline_runs.c.stats, pipeline_runs.c.kind.label("run_kind"),
               pipeline_runs.c.step, pipeline_runs.c.run_date).join(pipeline_runs)


def routine(conn: Connection, item: RowMapping) -> bool:
    day = item["trade_date"]
    stats = item["stats"]
    return bool(
        item["batch_kind"] == "daily"
        and item["window_trading_days"] is None
        and not stats.get("universe")
        and "codes_filter" not in stats
        and item["created_at"].astimezone(BEIJING).date() == day
        and item["idempotency_key"] == f"{item['user_id']}:{day}:None:daily:{item['batch_seq']}"
        and conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day))
    )


def is_b1_1719(item: RowMapping) -> bool:
    stats = item.get("stats")
    if not isinstance(stats, dict):
        return False
    meta, codes = stats.get("b1_retry"), stats.get("codes_filter")
    day = item["trade_date"]
    return (
        item["batch_kind"] == "daily" and item["batch_seq"] == 1
        and item["window_trading_days"] is None
        and item["created_at"].astimezone(BEIJING).date() == day
        and isinstance(codes, list) and len(codes) == 1 and isinstance(codes[0], str)
        and isinstance(meta, dict) and meta.get("slot") == "17:19"
        and meta.get("wire_deadline") == dt.datetime.combine(day, B1_DEADLINE, BEIJING).isoformat()
        and item["idempotency_key"] == (
            f"{item['user_id']}:{day}:None:daily:1:b1_slot=1719:codes={codes[0]}"
        )
    )


def personal_close(conn: Connection, item: RowMapping) -> bool:
    return is_b1_1719(item) or routine(conn, item)


def routine_close_pending(
    conn: Connection,
    now: dt.datetime,
    *,
    owner: UUID | None = None,
    licence: UUID | None = None,
    code: str | None = None,
) -> bool:
    """Check the personal close queue, optionally scoped to a missing reference bar."""
    from app.master.vendor import licence_available

    query = ITEMS.where(
        outbox.c.trade_date == now.astimezone(BEIJING).date(), outbox.c.batch_kind == "daily",
        outbox.c.status.in_(("pending", "running")),
    )
    if owner is not None:
        query = query.where(outbox.c.user_id == owner)
    if licence is not None:
        query = query.where(outbox.c.source_licence_id == licence)
    return any(
        (code is None or row["stats"]["codes_filter"] == [code]) if is_b1_1719(row)
        else (routine(conn, row) and licence_available(conn, row["source_licence_id"], now))
        for row in conn.execute(query).mappings()
    )
