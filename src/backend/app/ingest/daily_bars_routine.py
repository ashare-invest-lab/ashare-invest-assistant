"""Shared outbox query and routine daily-bar classification."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, select
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs

BEIJING = ZoneInfo("Asia/Shanghai")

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


def routine_close_pending(conn: Connection, now: dt.datetime) -> bool:
    """Check the durable personal queue across licences at the same business time."""
    from app.master.vendor import licence_available

    rows = conn.execute(ITEMS.where(
        outbox.c.trade_date == now.astimezone(BEIJING).date(), outbox.c.batch_kind == "daily",
        outbox.c.status.in_(("pending", "running")),
    )).mappings()
    return any(
        routine(conn, row) and licence_available(conn, row["source_licence_id"], now)
        for row in rows
    )
