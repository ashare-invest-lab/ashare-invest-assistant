"""Beijing-time finality threshold for a daily bar's own trade date."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Connection, and_, select

from app.db.tables.market import daily_bar_final_evidence, daily_bars

BAR_VALUES = ("open", "high", "low", "close", "pre_close", "volume", "amount", "is_suspended")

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


def final_owned_daily_bars(
    conn: Connection, *, codes: Sequence[str], start: dt.date, end: dt.date,
    licence_id: UUID | None, as_of: dt.datetime, adj_type: str = "none", source: str = "mairui",
) -> list[dict[str, Any]]:
    """Return visible owned rows, including early rows explicitly marked non-final."""
    if as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    if source not in {"mairui", "fake", "tdx_local"} or (
        (source == "mairui") != (licence_id is not None)
    ):
        return []
    b, e = daily_bars.c, daily_bar_final_evidence.c
    visible = daily_bars.outerjoin(daily_bar_final_evidence, and_(
        b.code == e.code, b.trade_date == e.trade_date, b.adj_type == e.adj_type,
        b.source == e.source, b.source_licence_id.is_not_distinct_from(e.source_licence_id),
        b.fetched_at == e.base_fetched_at, e.fetched_at <= as_of,
        final_daily_bar_clause(e.trade_date, e.fetched_at),
    ))
    rows = conn.execute(select(daily_bars, daily_bar_final_evidence).select_from(visible).where(
        b.code.in_(codes), b.trade_date.between(start, end), b.adj_type == adj_type,
        b.source == source, b.source_licence_id == licence_id, b.fetched_at <= as_of,
    ).order_by(b.code, b.trade_date))
    result = []
    for row in rows:
        data = row._mapping
        item = {col.name: data[col] for col in daily_bars.c}
        first = data[b.fetched_at]
        final = is_final_daily_bar(data[b.trade_date], first)
        item.update(first_seen_at=first, is_final=final, final_fetched_at=first if final else None,
                    final_via="original" if final else None)
        if not final and data[e.id] is not None:
            # Select the whole observation, never coalesce individual NULL fields.
            for key in BAR_VALUES:
                item[key] = data[e[key]]
            item.update(is_final=True, final_fetched_at=data[e.fetched_at],
                        final_via=data[e.relation], fetched_at=data[e.fetched_at])
        result.append(item)
    return result
