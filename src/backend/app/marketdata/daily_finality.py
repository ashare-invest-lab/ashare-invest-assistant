"""Beijing-time finality threshold for a daily bar's own trade date."""

from __future__ import annotations

import datetime as dt
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement

EARLY_FINAL = "daily_early_final_unverified"
FINAL_AFTER: Final = dt.time(17, 10)
# 默认生效；推导出处：契约 §9.3（T-A150 / PR #131）；2000×2s≈67min，取整 75min。
# 2 秒依据 t1080s3653、t1088s3682；单次耗时未经实测，故待实测校准。
# 含 22:45:00，编排者已裁定。
BACKFILL_LATEST_START: Final = dt.time(22, 45)
BEIJING = ZoneInfo("Asia/Shanghai")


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
