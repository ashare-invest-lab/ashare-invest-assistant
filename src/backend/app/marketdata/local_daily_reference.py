"""Storage identity for a public Shanghai/Shenzhen unadjusted TDX reference."""

from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_

from app.db.tables.market import daily_bars


def replaceable_local_day(b: Any = daily_bars.c) -> ColumnElement[bool]:  # noqa: ANN401
    return func.coalesce(
        and_(
            b.source == "tdx_local",
            b.source_licence_id.is_(None),
            b.adj_type == "none",
            or_(b.code.endswith(".SH"), b.code.endswith(".SZ")),
            b.pre_close.is_(None),
            b.is_suspended.is_(None),
            b.low > 0,
            b.low <= b.open,
            b.low <= b.close,
            b.high >= b.open,
            b.high >= b.close,
            b.volume >= 0,
            b.amount >= 0,
        ),
        False,
    )
