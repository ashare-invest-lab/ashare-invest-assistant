"""按有来源的交易日历计算到期收盘时刻。"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Connection, select

from app.db.tables.market import trading_calendar

BJT = dt.timezone(dt.timedelta(hours=8))
CLOSE = dt.time(15)


def trading_day_expiry(
    conn: Connection, started_at: dt.datetime, days: int
) -> dt.datetime | None:
    """起点在开市日且早于收盘时，从当天开始计数。"""
    local = started_at.astimezone(BJT)
    start = local.date()
    if days <= 0:
        return dt.datetime.combine(start, CLOSE, BJT)
    rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open)
        .where(trading_calendar.c.date >= start)
        .order_by(trading_calendar.c.date)
    ).all()
    if not rows or rows[0].date != start:
        return None
    count_from = start if rows[0].is_open and local.time() < CLOSE else start + dt.timedelta(days=1)
    open_days = 0
    for row in rows:
        if row.date >= count_from and row.is_open:
            open_days += 1
            if open_days == days:
                return dt.datetime.combine(row.date, CLOSE, BJT)
    return None
