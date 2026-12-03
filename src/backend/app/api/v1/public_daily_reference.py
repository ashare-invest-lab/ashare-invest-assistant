"""单证券、单日公共通达信未复权价。只读当前仍有来源凭据的本机记录。"""

from __future__ import annotations

import datetime as dt
import re
from typing import Literal

from fastapi import APIRouter, Request, Response
from sqlalchemy import func, select

from app.auth.deps import AuthDep, EngineDep
from app.db.tables.market import daily_bars, securities
from app.marketdata.subresource_read import DecimalText, Shape, one
from app.master.search import invalid

router = APIRouter(tags=["market"])


class ReferencePrices(Shape):
    source: Literal["tdx_local"] = "tdx_local"
    adj_type: Literal["none"] = "none"
    first_registered_at: dt.datetime
    open: DecimalText
    high: DecimalText
    low: DecimalText
    close: DecimalText


class DayReference(Shape):
    code: str
    trade_date: dt.date
    reference: ReferencePrices | None


@router.get("/market/local-daily-reference")
def public_daily_reference(
    request: Request, response: Response, _auth: AuthDep, engine: EngineDep, code: str, day: dt.date
) -> DayReference:
    params = request.query_params
    if set(params) != {"code", "day"}:
        raise invalid("query", "expected only code and day")
    if not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", one(params, "code") or ""):
        raise invalid("code", "expected a Shanghai or Shenzhen stock code")
    if one(params, "day") != day.isoformat():
        raise invalid("day", "expected YYYY-MM-DD")

    response.headers["Cache-Control"] = "no-store"
    bar, stock = daily_bars.c, securities.c
    with engine.connect() as conn:
        row = conn.execute(
            select(bar.open, bar.high, bar.low, bar.close, bar.fetched_at)
            .join(securities, stock.code == bar.code)
            .where(
                bar.code == code,
                stock.type == "stock",
                stock.exchange == code[-2:],
                bar.trade_date == day,
                bar.adj_type == "none",
                bar.source == "tdx_local",
                bar.source_licence_id.is_(None),
                bar.fetched_at <= func.now(),
            )
        ).one_or_none()
    result = DayReference(code=code, trade_date=day, reference=None)
    if row is None:
        return result
    prices = (row.open, row.high, row.low, row.close)
    if not all(p is not None and p.is_finite() and p > 0 for p in prices):
        return result
    if not row.low <= min(row.open, row.close) <= max(row.open, row.close) <= row.high:
        return result
    result.reference = ReferencePrices(
        first_registered_at=row.fetched_at,
        open=format(row.open, "f"),
        high=format(row.high, "f"),
        low=format(row.low, "f"),
        close=format(row.close, "f"),
    )
    return result
