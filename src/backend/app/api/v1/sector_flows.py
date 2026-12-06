"""Authenticated sector-flow view: what the caller's licence received, or the empty state.

The GET only reads. Rows are recorded per fetching licence by
:mod:`app.marketdata.sector_fund_flows`; nothing is fetched or scheduled here.
"""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Header, Request, Response
from sqlalchemy import Connection, or_, select

from app.api.v1.imports import etag_response
from app.auth.deps import AuthDep, EngineDep
from app.db.tables.licences import user_data_licence_holds as holds
from app.db.tables.licences import user_data_licence_status as licences
from app.marketdata.sector_fund_flows import read_sector_fund_flows
from app.marketdata.subresource_read import DecimalText, Gap, Shape, SourcedResponse, integer, one
from app.master.search import invalid
from app.schemas.enums import DataStatus, GapReason, IndustryTaxonomy, SectorKind, SectorSort

router = APIRouter(tags=["market"])


class SectorLeader(Shape):
    security_code: str
    name: str
    change_pct: DecimalText | None


class SectorFlow(Shape):
    sector_code: str
    name: str
    change_pct: DecimalText | None
    #: 来源没有主力口径、成交额和涨跌家数：保持 null，不以 0 代替。
    main_net: DecimalText | None
    amount: DecimalText | None
    up_count: int | None
    down_count: int | None
    leader: SectorLeader | None
    #: 兼容新增字段，原值不换算：jlr 净流入（元）、jlrl 净流入率（%）、
    #: lrzj 流入（元）、lczj 流出（元）。
    net_inflow: DecimalText | None
    net_inflow_pct: DecimalText | None
    inflow: DecimalText | None
    outflow: DecimalText | None
    #: 本版本实际到达时刻；``is_revision`` 表示它晚于首个版本。
    received_at: str
    is_revision: bool


class SectorFlowsResponse(SourcedResponse):
    kind: SectorKind
    taxonomy: IndustryTaxonomy | None
    trade_date: dt.date | None
    items: list[SectorFlow]
    #: 查询截至时点；本人从未取到时为 null，且该键不出现在响应里（空态保持原有八个键）。
    query_as_of: str | None = None


def parse_query(request: Request) -> tuple[SectorKind, SectorSort, int]:
    params = request.query_params
    try:
        kind = SectorKind(one(params, "kind") or "")
    except ValueError as exc:
        raise invalid("kind", "must be industry or concept") from exc
    try:
        sort = SectorSort(one(params, "sort", SectorSort.MAIN_NET_DESC) or "")
    except ValueError as exc:
        raise invalid("sort", "must be a sector_sort value") from exc
    limit = integer(one(params, "limit", "20") or "", "limit", 100)
    return kind, sort, limit


def active_licence(conn: Connection, owner: uuid.UUID, now: dt.datetime) -> uuid.UUID | None:
    v = licences.c
    return conn.execute(
        select(v.id)
        .select_from(licences.outerjoin(holds, holds.c.user_id == v.user_id))
        .where(
            v.user_id == owner,
            v.deleted_at.is_(None),
            v.status == "active",
            holds.c.user_id.is_(None),
            or_(v.paused_until.is_(None), v.paused_until <= now),
            or_(v.expires_on.is_(None), v.expires_on >= (now + dt.timedelta(hours=8)).date()),
        )
    ).scalar_one_or_none()


def empty_sector_flows(kind: SectorKind, reason: GapReason) -> SectorFlowsResponse:
    return SectorFlowsResponse(
        kind=kind,
        taxonomy=None,
        trade_date=None,
        items=[],
        sources=[],
        data_status=DataStatus.UNAVAILABLE,
        data_as_of=None,
        gaps=[
            Gap(
                key=f"sector_flows.{kind.value}",
                reason=reason,
                message="本人板块资金缓存尚无可用读取源"
                if reason is GapReason.NO_SOURCE
                else "本人数据证书不可用",
            )
        ],
    )


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@router.get("/market/sector-flows", response_model=SectorFlowsResponse)
def sector_flows(
    request: Request,
    auth: AuthDep,
    engine: EngineDep,
    if_none_match: str | None = Header(default=None),
) -> Response:
    kind, sort, limit = parse_query(request)
    now = _now()
    with engine.connect() as conn:
        licence = active_licence(conn, auth.user_id, now)
        served = (
            read_sector_fund_flows(
                conn, licence_id=licence, kind=kind, sort=sort, limit=limit, now=now
            )
            if licence is not None
            else None
        )
        content = (
            SectorFlowsResponse.model_validate(served)
            if served is not None
            else empty_sector_flows(
                kind,
                GapReason.NO_SOURCE
                if licence is not None
                else GapReason.DATA_LICENCE_UNAVAILABLE,
            )
        )
    empty = content.query_as_of is None
    return etag_response(
        content.model_dump(mode="json", exclude={"query_as_of"} if empty else set()), if_none_match
    )
