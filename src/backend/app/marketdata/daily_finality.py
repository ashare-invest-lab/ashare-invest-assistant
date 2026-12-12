"""Beijing-time finality threshold for a daily bar's own trade date."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Connection, Subquery, Table, and_, case, inspect, select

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


def effective_daily_bars(
    conn: Connection, as_of: dt.datetime, *, recovery: tuple[dt.date, dt.datetime] | None = None,
    lock_raw: ColumnElement[bool] | None = None,
) -> Subquery | Table:
    """SQL projection for final_owned_daily_bars, before grouping, ranking or pagination.

    Consumers still constrain owner, calendar, raw visibility and completeness. Keep
    late originals for diagnostics. A missing migration cannot confer finality.
    """
    if as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    b, e = daily_bars.c, daily_bar_final_evidence.c
    first = b.fetched_at.label("first_seen_at")
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return daily_bars
    if not inspect(conn).has_table(
        daily_bar_final_evidence.name, schema=conn.schema_for_object(daily_bar_final_evidence),
    ):
        stmt = select(daily_bars, first)
    else:
        cutoff = (case((b.trade_date == recovery[0], recovery[1]), else_=as_of)
                  if recovery else as_of)
        joined = daily_bars.outerjoin(daily_bar_final_evidence, and_(
            b.code == e.code, b.trade_date == e.trade_date, b.adj_type == e.adj_type,
            b.source == e.source, b.source_licence_id.is_not_distinct_from(e.source_licence_id),
            b.fetched_at == e.base_fetched_at, e.fetched_at <= cutoff,
            ~final_daily_bar_clause(b.trade_date, b.fetched_at),
            final_daily_bar_clause(e.trade_date, e.fetched_at),
        ))
        # A revised NULL is meaningful: never coalesce individual fields.
        columns = [
            case((e.id.is_not(None), e[col.name]), else_=col).label(col.name)
            if col.name in (*BAR_VALUES, "fetched_at") else col for col in daily_bars.c
        ]
        stmt = select(*columns, first, e.relation.label("final_via")).select_from(joined)
    if lock_raw is not None:
        # Evidence is append-only. Lock only the preserved side of the outer join.
        stmt = stmt.where(lock_raw).with_for_update(of=daily_bars, read=True, nowait=True)
    return stmt.subquery()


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
    visible = effective_daily_bars(conn, as_of)
    b = visible.c
    rows = conn.execute(select(visible).where(
        b.code.in_(codes), b.trade_date.between(start, end), b.adj_type == adj_type,
        b.source == source, b.source_licence_id == licence_id, b.fetched_at <= as_of,
    ).order_by(b.code, b.trade_date))
    result = []
    for row in rows:
        item = dict(row._mapping)
        item.setdefault("first_seen_at", item["fetched_at"])
        stamp = item["fetched_at"]
        final = is_final_daily_bar(item["trade_date"], stamp)
        item.update(is_final=final, final_fetched_at=stamp if final else None,
                    final_via=(item.get("final_via") or "original") if final else None)
        result.append(item)
    return result
