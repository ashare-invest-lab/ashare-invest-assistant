"""B-05 fund flows read path; no collection and no cross-licence fallback."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import Engine, func, select
from starlette.datastructures import QueryParams

from app.api.v1.imports import etag_response
from app.auth.deps import AuthDep, EngineDep
from app.common.errors import AppError, ErrorCode
from app.db.tables.market import securities, trading_calendar
from app.marketdata import owned_fund_flows
from app.marketdata.daily_finality import BEIJING
from app.marketdata.datasets import empty_dataset
from app.marketdata.owned_fund_flows import ENDPOINT
from app.marketdata.subresource_read import (
    DecimalText,
    NamedResponse,
    ResourceReader,
    Shape,
    day,
    integer,
    one,
)
from app.master.search import invalid

router = APIRouter(prefix="/securities", tags=["securities"])


class FundFlowDay(Shape):
    trade_date: str
    amount: DecimalText | None
    main_net: DecimalText | None
    super_large_net: DecimalText | None
    large_net: DecimalText | None
    medium_net: DecimalText | None
    small_net: DecimalText | None
    main_net_pct: DecimalText | None
    is_final: bool


class FlowsResponse(NamedResponse):
    items: list[FundFlowDay]


@dataclass(frozen=True)
class FlowsQuery:
    days: int | None
    start: dt.date | None
    end: dt.date | None

    @classmethod
    def parse(cls, params: QueryParams) -> FlowsQuery:
        raw_days, start, end = one(params, "days"), one(params, "from"), one(params, "to")
        if start is not None or end is not None:
            if raw_days is not None:
                raise invalid("days", "must not be combined with from/to")
            if start is None or end is None:
                raise invalid("from", "from and to are required together")
            first, last = day(start, "from"), day(end, "to")
            if first > last:
                raise invalid("to", "must not precede from")
            return cls(None, first, last)
        return cls(integer(raw_days if raw_days is not None else "60", "days", 250), None, None)


def validate_range(engine: Engine, query: FlowsQuery) -> None:
    """Count actual reviewed open days, requiring coverage of every civil date in range."""
    if query.start is None or query.end is None:
        return
    with engine.connect() as conn:
        rows = conn.execute(
            select(trading_calendar.c.date, trading_calendar.c.is_open)
            .where(trading_calendar.c.date.between(query.start, query.end))
            .order_by(trading_calendar.c.date)
        ).all()
        if len(rows) != (query.end - query.start).days + 1:
            lo, hi = conn.execute(
                select(func.min(trading_calendar.c.date), func.max(trading_calendar.c.date))
            ).one()
            missing = query.start
            for row in rows:
                if row.date != missing:
                    break
                missing += dt.timedelta(days=1)
            raise AppError(
                ErrorCode.CALENDAR_NOT_COVERED,
                details={
                    "date": missing.isoformat(),
                    "coverage_start": lo.isoformat() if lo is not None else None,
                    "coverage_end": hi.isoformat() if hi is not None else None,
                },
            )
    if sum(bool(row.is_open) for row in rows) > 250:
        raise invalid("to", "range exceeds 250 trading days")


class OwnedFundFlowsReader:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def read(self, owner: uuid.UUID, code: str, query: FlowsQuery) -> dict[str, Any]:
        with self.engine.connect() as conn:
            result = empty_dataset(conn, owner, code, "fund-flows")
        validate_range(self.engine, query)
        if self.engine.dialect.name != "postgresql":
            return result
        from app.marketdata.daily_snapshot import active_licence_id

        cutoff = dt.datetime.now(BEIJING)
        with self.engine.connect() as conn:
            code = result["security_code"]
            if conn.scalar(select(securities.c.type).where(securities.c.code == code)) != "stock":
                return result
            licence = active_licence_id(conn, owner, cutoff)
            if licence is None:
                return result
            cal = trading_calendar.c
            stmt = select(cal.date).where(cal.is_open, cal.date <= cutoff.date())
            if query.start is not None:
                stmt = stmt.where(cal.date.between(query.start, query.end))
            dates = list(reversed(conn.scalars(
                stmt.order_by(cal.date.desc()).limit(query.days or 250)
            ).all()))
            if not dates:
                return result
            flows, bars = owned_fund_flows.load(conn, owner, licence, code, dates, cutoff)
        rows = []
        stamps = []
        expected = query.days or len(dates)
        for day_key in dates:
            bar = bars.get(day_key)
            if bar and bar.is_suspended is True:
                expected -= 1
                continue
            flow = flows.get(day_key)
            if flow is None:
                continue
            amount = owned_fund_flows.number(bar.amount) if bar else None
            rows.append(flow.display(day_key, amount))
            stamps.append(flow.received_at)
        if rows or flows:
            partial = len(rows) < expected or any(
                not row["is_final"] or row["main_net"] is None for row in rows
            )
            stamp = max(stamps).isoformat() if stamps else None
            conflicts = sum(flow is None for flow in flows.values())
            result.update(
                items=rows, data_as_of=stamp,
                sources=[{"provider": "mairui", "endpoint": ENDPOINT, "fetched_at": stamp}],
                data_status=("partial" if partial else "fresh") if rows else "unavailable",
                gaps=[{
                    "key": "fund_flows", "reason": "no_source",
                    "message": f"资金流覆盖 {len(rows)}/{expected} 日，冲突 {conflicts} 日，"
                               "盘中或缺失字段未计为完整终值。",
                }] if partial or not rows else [],
            )
        return result


def get_flows_reader(engine: EngineDep) -> ResourceReader[FlowsQuery]:
    return OwnedFundFlowsReader(engine)


ReaderDep = Annotated[ResourceReader[FlowsQuery], Depends(get_flows_reader)]


@router.get("/{code}/fund-flows", response_model=FlowsResponse)
def fund_flows(
    code: str,
    request: Request,
    auth: AuthDep,
    reader: ReaderDep,
    if_none_match: str | None = Header(default=None),
) -> Response:
    query = FlowsQuery.parse(request.query_params)
    value = FlowsResponse.model_validate(reader.read(auth.user_id, code, query))
    return etag_response(value.model_dump(mode="json"), if_none_match)
