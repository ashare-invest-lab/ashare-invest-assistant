"""Completed own daily reports only; building revisions never hide a completed one."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import Connection, Row, func, select

from app.aggregates.market_projection import project_daily_report_market
from app.auth.deps import AuthDep, EngineDep, SettingsDep
from app.common.errors import AppError, ErrorCode
from app.common.pagination import PageParams, build_page, decode_cursor, page_params
from app.db.read_snapshot import repeatable_read
from app.db.tables.market import daily_bars
from app.db.tables.realtime import daily_reports
from app.marketdata.daily_amount_unit import ENDPOINT, load_amount_unit, proved_amount_unit
from app.marketdata.daily_finality import final_at
from app.reports.fund_flow_observation import Observation, observe
from app.reports.models import (
    DailyReport,
    LateClose,
    LateCloses,
    LateMarketObservation,
    VerifiedDailyAmount,
)

router = APIRouter(tags=["daily-reports"])


@router.get("/daily-reports")
def listing(
    auth: AuthDep,
    engine: EngineDep,
    settings: SettingsDep,
    page: Annotated[PageParams, Depends(page_params)],
) -> dict[str, Any]:
    from app.reports.service import COMPLETE

    ranked = (
        select(
            daily_reports,
            func.row_number()
            .over(partition_by=daily_reports.c.trade_date, order_by=daily_reports.c.revision.desc())
            .label("rank"),
        )
        .where(daily_reports.c.user_id == auth.user_id, daily_reports.c.status.in_(COMPLETE))
        .subquery()
    )
    scope = "daily-reports:" + str(auth.user_id)
    query = select(ranked).where(ranked.c.rank == 1)
    if page.cursor:
        keys = decode_cursor(page.cursor, scope=scope, settings=settings)
        try:
            if len(keys) != 1:
                raise ValueError
            before = dt.date.fromisoformat(str(keys[0]))
        except ValueError:
            raise AppError(ErrorCode.INVALID_CURSOR) from None
        query = query.where(ranked.c.trade_date < before)
    with engine.connect() as conn:
        rows = conn.execute(query.order_by(ranked.c.trade_date.desc()).limit(page.limit + 1)).all()
    result = build_page(
        rows,
        limit=page.limit,
        scope=scope,
        settings=settings,
        key=lambda row: [str(row.trade_date)],
    )
    return {
        "items": [
            {
                "date": row.trade_date,
                "generated_at": row.generated_at,
                "regime": row.body["market"]["regime"],
                "reconciliation_status": row.body["reconciliation"]["status"],
                "stock_count": sum(
                    s.get("change_from_previous") != "removed" for s in row.body["stocks"]
                ),
            }
            for row in rows[: page.limit]
        ],
        "next_cursor": result.next_cursor,
    }


@router.get("/daily-reports/{date}", response_model=DailyReport)
def detail(date: dt.date, auth: AuthDep, engine: EngineDep) -> dict[str, Any]:
    from app.reports.service import latest

    with engine.connect() as conn:
        row = latest(conn, auth.user_id, date)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        body = dict(row.body)
        body.setdefault("data_as_of", None)
        # Read-only legacy projection, never overwrite archived report snapshots.
        account = body.get("account")
        if account is not None and any(account.get(k) is None for k in ("total_assets", "cash")):
            body["account"] = None
            gaps = body.get("gaps", [])
            if not any(
                g.get("message")
                and g.get("key") in {"account", "account.cash", "account.total_assets"}
                for g in gaps
            ):
                body["gaps"] = [
                    *gaps,
                    {
                        "key": "account",
                        "reason": "no_source",
                        "message": "缺少可核的账户估值依据。",
                    },
                ]
        body = project_component_clock(body, row.generated_at)
        body["gaps"] = project_legacy_pipeline_gaps(body.get("gaps", []))
        body["market"] = project_daily_report_market(body["market"])
        extension = (getattr(row, "summary", None) or {}).get("account_valuation")
        if extension:
            body["combined_account"] = extension["combined_account"]
            if body.get("account") is not None:
                body["account"] = {**body["account"], **extension.get("account", {})}
        return body


def _viewed_report(
    conn: Connection, owner: uuid.UUID, date: dt.date, generated_at: dt.datetime,
    account_id: uuid.UUID | None,
) -> Row[Any]:
    from app.reports.service import latest

    report: Row[Any] | None = latest(conn, owner, date)
    if report is None or report.generated_at != generated_at or report.account_id != account_id:
        raise AppError(ErrorCode.NOT_FOUND)
    return report


@router.get("/daily-reports/{date}/late-market-observation")
def late_market_observation(
    date: dt.date, viewer_id: uuid.UUID, generated_at: dt.datetime, auth: AuthDep,
    engine: EngineDep, account_id: uuid.UUID | None = None,
) -> LateMarketObservation | None:
    from app.reports.market_close import late_observation

    if viewer_id != auth.user_id:
        raise AppError(ErrorCode.NOT_FOUND)
    with repeatable_read(engine) as conn:
        report = _viewed_report(conn, auth.user_id, date, generated_at, account_id)
        now = dt.datetime.now(dt.UTC)
        return late_observation(conn, auth.user_id, date, report.generated_at, now)


@router.get("/daily-reports/{date}/late-closes")
def late_closes(
    date: dt.date, viewer_id: uuid.UUID, generated_at: dt.datetime, auth: AuthDep,
    engine: EngineDep, account_id: uuid.UUID | None = None,
) -> LateCloses:
    from app.marketdata.daily_snapshot import active_licence_id, report_bar_cutoff

    if viewer_id != auth.user_id:
        raise AppError(ErrorCode.NOT_FOUND)
    with repeatable_read(engine) as conn:
        now = dt.datetime.now(dt.UTC)
        report = _viewed_report(conn, auth.user_id, date, generated_at, account_id)
        licence = active_licence_id(conn, auth.user_id, now)
        result = LateCloses(checked_at=now, licence_available=licence is not None, items=[])
        stocks = {
            stock["security_code"]: stock.get("close")
            for stock in report.body["stocks"] if stock.get("change_from_previous") != "removed"
        }
        scope = load_amount_unit(now)
        codes = [code for code, close in stocks.items() if scope is not None or close is None]
        if licence is None or not codes:
            return result
        b = daily_bars.c
        cutoff = report_bar_cutoff(date, report.generated_at)
        rows = conn.execute(
            select(b.code, b.close, b.amount, b.fetched_at).where(
                b.code.in_(codes), b.trade_date == date, b.adj_type == "none",
                b.source == "mairui", b.source_licence_id == licence,
                b.is_suspended.is_(False), b.low > 0, b.low <= b.open, b.low <= b.close,
                b.high >= b.open, b.high >= b.close, b.high < Decimal("Infinity"),
                b.fetched_at >= final_at(date), b.fetched_at <= now,
            ).order_by(b.code)
        ).all()
        for row in rows:
            value = row.amount
            amount = (
                format(value, "f")
                if value is not None and value.is_finite() and value >= 0 else None
            )
            if stocks[row.code] is None and row.fetched_at > report.generated_at:
                result.items.append(LateClose(
                    security_code=row.code, close=format(row.close, "f"),
                    fetched_at=row.fetched_at, amount=amount,
                ))
            if amount is None or scope is None:
                continue
            proof = proved_amount_unit(
                conn, scope, auth.user_id, licence, row.code, date, row.fetched_at, as_of=now
            )
            if proof is not None and max(proof.completed_at, proof.unit.verified_at) > cutoff:
                result.amount_items.append(VerifiedDailyAmount(
                    security_code=row.code, amount=amount, endpoint=ENDPOINT,
                    fetched_at=row.fetched_at, verified_at=proof.unit.verified_at,
                ))
        return result


@router.get("/daily-reports/{date}/fund-flow-observation")
def fund_flow_observation(
    date: dt.date, code: str, viewer_id: uuid.UUID, generated_at: dt.datetime,
    auth: AuthDep, engine: EngineDep, account_id: uuid.UUID | None = None,
) -> Observation:
    from app.reports.service import latest

    if viewer_id != auth.user_id:
        raise AppError(ErrorCode.NOT_FOUND)
    with repeatable_read(engine) as conn:
        report = latest(conn, auth.user_id, date)
        if report is None or report.generated_at != generated_at or report.account_id != account_id:
            raise AppError(ErrorCode.NOT_FOUND)
        if not any(s["security_code"] == code and s.get("change_from_previous") != "removed"
                   for s in report.body["stocks"]):
            raise AppError(ErrorCode.NOT_FOUND)
        return observe(conn, auth.user_id, code, date, dt.datetime.now(dt.UTC))


def project_component_clock(body: dict[str, Any], generated_at: dt.datetime) -> dict[str, Any]:
    """Read-only repair from frozen component clocks; never query live evidence."""
    body = dict(body)
    times: list[dt.datetime] = []
    components = [body.get("market"), body.get("account")]
    for stock in body.get("stocks", []):
        if stock.get("change_from_previous") == "removed":
            continue
        components.append(stock)
        components.extend(stock.get("dimensions") or [])
    for component in components:
        value = component.get("data_as_of") if component else None
        if not isinstance(value, (str, dt.datetime)):
            continue
        try:
            stamp = dt.datetime.fromisoformat(value) if isinstance(value, str) else value
        except ValueError:
            continue
        if stamp.tzinfo is not None and stamp <= generated_at:
            times.append(stamp)
    known = min(times) if times else None
    previous = body.get("data_as_of")
    if isinstance(previous, str):
        try:
            previous = dt.datetime.fromisoformat(previous)
        except ValueError:
            previous = None
    # Non-null legacy aggregates can also be wrong (e.g. unrelated archived
    # suggestion evidence). The previous null-only repair missed that case.
    if known is not None and previous != known:
        body["data_as_of"] = known
        body["data_status"] = "partial"
        body["gaps"] = [
            *body.get("gaps", []),
            {
                "key": "legacy_aggregate_timestamp",
                "reason": "no_source",
                "message": "旧快照顶层时点缺失或不一致；仅投影已冻结组件时点，未重写存档。",
            },
        ]
    elif previous is None:
        body["data_as_of"] = None
        body["data_status"] = "unavailable"
    return body


def project_legacy_pipeline_gaps(gaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Read-only projection for archived daily-bar pipeline gaps with legacy strategy copy."""
    from app.reports.service import LEGACY_STRATEGY_GAP_MESSAGE, pipeline_gap_message

    projected: list[dict[str, Any]] = []
    for gap in gaps:
        key = gap.get("key")
        if (
            isinstance(key, str)
            and key.startswith("pipeline.")
            and gap.get("message") == LEGACY_STRATEGY_GAP_MESSAGE
        ):
            issue = key.removeprefix("pipeline.")
            message = pipeline_gap_message(issue)
            if message != LEGACY_STRATEGY_GAP_MESSAGE:
                projected.append({**gap, "message": message})
                continue
        projected.append(gap)
    return projected
