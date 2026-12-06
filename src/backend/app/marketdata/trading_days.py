"""按有来源的交易日历计算到期收盘时刻。"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import Connection, select

from app.db.tables.market import trading_calendar

BJT = dt.timezone(dt.timedelta(hours=8))
CLOSE = dt.time(15)


def trading_day_expiry(
    conn: Connection, started_at: dt.datetime, days: int, *, include_start: bool = True
) -> dt.datetime | None:
    """逐日核对日历，起点仅在允许且开市未收盘时计入。"""
    local = started_at.astimezone(BJT)
    start = local.date()
    if days <= 0:
        # RS-02 沿用当日收盘；RS-03 只接受正数个后续开市日。
        return dt.datetime.combine(start, CLOSE, BJT) if include_start else None
    rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open)
        .where(trading_calendar.c.date >= start)
        .order_by(trading_calendar.c.date)
    ).all()
    count_start = include_start and local.time() < CLOSE
    open_days = 0
    for offset, row in enumerate(rows):
        if (row.date - start).days != offset:
            return None
        if row.is_open and (row.date != start or count_start):
            open_days += 1
            if open_days == days:
                return dt.datetime.combine(row.date, CLOSE, BJT)
    return None
