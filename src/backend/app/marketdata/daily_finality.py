"""Beijing-time finality threshold for a daily bar's own trade date."""

from __future__ import annotations

import datetime as dt
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement
from sqlalchemy.engine import RowMapping

EARLY_FINAL = "daily_early_final_unverified"
FINAL_AFTER: Final = dt.time(17, 10)
BEIJING = ZoneInfo("Asia/Shanghai")


DAILY_FIELDS = ("open", "high", "low", "close", "volume", "amount")


def missing_daily_fields(row: RowMapping) -> tuple[str, ...]:
    return tuple(field for field in DAILY_FIELDS if row[field] is None)


def final_at(trade_date: dt.date) -> dt.datetime:
    return dt.datetime.combine(trade_date, FINAL_AFTER, BEIJING)


def is_final_daily_bar(trade_date: dt.date, fetched_at: dt.datetime) -> bool:
    if fetched_at.utcoffset() is None:
        raise ValueError("fetched_at must be timezone-aware")
    return fetched_at >= final_at(trade_date)


def final_daily_bar_clause(
    trade_date_col: ColumnElement[dt.date], fetched_at_col: ColumnElement[dt.datetime]
) -> ColumnElement[bool]:
    return fetched_at_col >= (trade_date_col + FINAL_AFTER).self_group().op("AT TIME ZONE")(
        BEIJING.key
    )
