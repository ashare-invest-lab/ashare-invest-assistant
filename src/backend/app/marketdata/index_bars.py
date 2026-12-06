"""M4 index source identity and publication time, without enabling collection."""

from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

SOURCE = "mairui_index"
DATASET = "index_daily_bars"
ENDPOINT = "/hsindex/history/{code}/d/"
ENDPOINT_KEY = "index_bars.history"
BEIJING = ZoneInfo("Asia/Shanghai")
FINAL_AFTER = dt.time(15, 30)


def final_at(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, FINAL_AFTER, BEIJING)
