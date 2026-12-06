"""Authenticated factor views with coverage and version checks."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from sqlalchemy import Engine
from starlette.datastructures import QueryParams

from app.api.v1.imports import etag_response
from app.auth.deps import AuthDep, EngineDep
from app.common.errors import AppError, ErrorCode
from app.marketdata import owned_readers
from app.marketdata.daily_finality import BEIJING
from app.marketdata.subresource_read import (
    DecimalText,
    NamedResponse,
    ResourceReader,
    Shape,
    choices,
    day,
    one,
    project_read,
)
from app.schemas.enums import DataProvider, DataStatus, FactorCategory

router = APIRouter(prefix="/securities", tags=["securities"])


class FactorValue(Shape):
    factor_id: str
    feature_key: str | None
    name: str
    category: str  # Values come from a verified factor set; query vocabulary still awaits T003.
    value: DecimalText | None
    unit: str | None
    market_rank: int | None
    market_rank_pct: DecimalText | None


class Counts(Shape):
    total: int
    by_category: dict[str, int]


class FactorsResponse(NamedResponse):
    trade_date: str | None
    factor_set_version: str | None
    counts: Counts
    items: list[FactorValue]


@dataclass(frozen=True)
class FactorsQuery:
    trade_date: str | None
    categories: tuple[str, ...]

    @classmethod
    def parse(cls, params: QueryParams) -> FactorsQuery:
        requested = one(params, "trade_date")
        if requested is not None:
            day(requested, "trade_date")  # Validate without replacing the requested view date.
        return cls(requested, choices(params, "category", {v.value for v in FactorCategory}))


class _CoveredFactors(dict[str, Any]):
    """Internal payload produced after validating owned coverage evidence."""


def _visible(stamp: dt.datetime, as_of: dt.datetime) -> bool:
    return stamp.utcoffset() is not None and stamp <= as_of


def _covered_factors(
    result: owned_readers.SecurityRead[owned_readers.FactorObservation],
    scope: owned_readers.ReadScope,
    window: owned_readers.FactorWindow,
) -> _CoveredFactors:
    evidence = result.coverage_evidence
    as_of = scope.checked_at
    covered_status = (
        {DataStatus.PARTIAL}
        if result.coverage == "partial"
        else {DataStatus.FRESH, DataStatus.STALE}
    )
    if (
        scope.licence_id is None
        or result.coverage == "unavailable"
        or result.as_of != as_of
        or result.status not in covered_status
        or evidence is None
        or evidence.window != window
        or not evidence.version_id
        or not _visible(evidence.available_at, as_of)
        or result.data_as_of is None
        or not _visible(result.data_as_of, as_of)
        or not result.provenance
    ):
        raise AppError(ErrorCode.INTERNAL_ERROR)

    trade_date = result.items[0].trade_date
    if (
        trade_date not in evidence.covered_dates
        or trade_date > as_of.astimezone(BEIJING).date()
        or (window.trade_date is not None and trade_date != window.trade_date)
    ):
        raise AppError(ErrorCode.INTERNAL_ERROR)
    source_ids = {
        source.evidence_id
        for source in result.provenance
        if source.provider == DataProvider.MAIRUI
        and source.licence_id == scope.licence_id
        and _visible(source.fetched_at, as_of)
    }
    if "" in source_ids or len(source_ids) != len(result.provenance):
        raise AppError(ErrorCode.INTERNAL_ERROR)
    for item in result.items:
        row = item.evidence
        if (
            item.trade_date != trade_date
            or not item.category
            or row is None
            or not row.version_id
            or row.source_id not in source_ids
            or not _visible(row.first_seen_at, as_of)
            or not _visible(row.available_at, as_of)
            or row.first_seen_at > row.available_at
        ):
            raise AppError(ErrorCode.INTERNAL_ERROR)
    return _CoveredFactors(
        project_read(result, FactorValue),
        trade_date=trade_date.isoformat(),
        factor_set_version=evidence.version_id,
        counts={
            "total": len(result.items),
            "by_category": dict(Counter(item.category for item in result.items)),
        },
    )


class FactorsReader:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def read(self, owner: uuid.UUID, code: str, query: FactorsQuery) -> dict[str, Any]:
        now = dt.datetime.now(dt.UTC)
        window = owned_readers.FactorWindow(
            trade_date=dt.date.fromisoformat(query.trade_date) if query.trade_date else None,
            categories=query.categories,
        )
        with self.engine.connect() as conn:
            scope = owned_readers.ReadScope.for_owner(conn, owner, now)
            batch = owned_readers.read_factors(conn, scope, (code,), as_of=now, window=window)
        result = batch[code]
        if result.items:
            return _covered_factors(result, scope, window)
        value = project_read(result, FactorValue)
        value.update(
            trade_date=query.trade_date,
            factor_set_version=None,
            counts={"total": 0, "by_category": {}},
        )
        return value


def get_factors_reader(engine: EngineDep) -> ResourceReader[FactorsQuery]:
    return FactorsReader(engine)


ReaderDep = Annotated[ResourceReader[FactorsQuery], Depends(get_factors_reader)]


@router.get("/{code}/factors", response_model=FactorsResponse)
def factors(
    code: str,
    request: Request,
    auth: AuthDep,
    reader: ReaderDep,
    if_none_match: str | None = Header(default=None),
) -> Response:
    query = FactorsQuery.parse(request.query_params)
    payload = reader.read(auth.user_id, code, query)
    value = FactorsResponse.model_validate(payload)
    # Alternate HTTP readers may serve the T-A158 empty shape. Values need batch evidence.
    if not isinstance(payload, _CoveredFactors) and (
        value.items
        or value.factor_set_version is not None
        or value.counts.total != 0
        or value.counts.by_category
        or value.sources
        or value.data_as_of is not None
        or value.trade_date != query.trade_date
        or value.data_status not in {"pending", "unavailable"}
    ):
        raise AppError(ErrorCode.INTERNAL_ERROR)
    return etag_response(value.model_dump(mode="json"), if_none_match)
