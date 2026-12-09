"""T-B77 contract routes with a DB-only market clock and shared account selection."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Response
from sqlalchemy import Connection

from app.aggregates import models, service
from app.aggregates.calendar import market_clock, next_market_session_check
from app.aggregates.market_overview import MarketOverview
from app.auth.deps import AuthDep, EngineDep, SettingsDep
from app.db.read_snapshot import repeatable_read

router = APIRouter(tags=["aggregates"])


def response(
    model: models.Model, match: str | None, *, terminal_session_until: dt.datetime | None = None
) -> Response:
    content = model.model_dump(mode="json")
    # server_time is volatile presentation metadata, not business-state identity.
    stable = {key: value for key, value in content.items() if key != "server_time"}
    headers = {"Cache-Control": "private, no-cache"}
    if terminal_session_until is not None:
        until = terminal_session_until.isoformat()
        # A new calendar day can leave the session label unchanged (e.g. Sunday).
        stable["terminal_session_until"] = until
        headers["X-Terminal-Session-Until"] = until
        headers["X-Terminal-Session-Checked-At"] = content["server_time"]
    tag = 'W/"' + hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest() + '"'
    headers["ETag"] = tag
    if match and any(candidate.strip() in {tag, tag[2:], "*"} for candidate in match.split(",")):
        return Response(status_code=304, headers=headers)
    return Response(
        json.dumps(content, ensure_ascii=False), media_type="application/json", headers=headers
    )


def terminal_connection(engine: EngineDep) -> Iterator[Connection]:
    with repeatable_read(engine) as conn:
        yield conn


@router.get("/terminal", response_model=models.Terminal)
def terminal(
    auth: AuthDep,
    conn: Annotated[Connection, Depends(terminal_connection)],
    settings: SettingsDep,
    scope: Literal["all", "watchlist", "holdings"] = "all",
    account_id: uuid.UUID | None = None,
    if_none_match: str | None = Header(default=None),
) -> Response:
    now = dt.datetime.now(dt.UTC)
    identifier = service.select_account(conn, auth.user_id, account_id, at=now)
    rules = settings.business.market_rules
    clock = market_clock(conn, now, rules)
    value = service.terminal(
        conn,
        auth.user_id,
        identifier,
        clock,
        now,
        scope,
        stale_threshold_s=settings.business.realtime.intervals.effective_stale_threshold_s,
        quote_as_of=now,
    )
    return response(
        value, if_none_match, terminal_session_until=next_market_session_check(now, clock, rules)
    )


@router.get("/today", response_model=models.Today)
def today(
    auth: AuthDep,
    engine: EngineDep,
    settings: SettingsDep,
    account_id: uuid.UUID | None = None,
    if_none_match: str | None = Header(default=None),
) -> Response:
    now = dt.datetime.now(dt.UTC)
    with engine.connect() as conn:
        identifier = service.select_account(conn, auth.user_id, account_id, at=now)
        value = service.today(
            conn,
            auth.user_id,
            identifier,
            market_clock(conn, now, settings.business.market_rules),
            now,
            # 持仓分钟线走 Tier-1，见 config/realtime.yaml tier1_priority。
            interval_s=settings.business.realtime.intervals.pro_tier1_interval_s,
            stale_threshold_s=settings.business.realtime.intervals.effective_stale_threshold_s,
        )
    return response(value, if_none_match)


@router.get("/market/overview", response_model=MarketOverview)
def overview(
    auth: AuthDep,
    engine: EngineDep,
    settings: SettingsDep,
    if_none_match: str | None = Header(default=None),
) -> Response:
    query_as_of = dt.datetime.now(dt.UTC)
    with engine.connect() as conn:
        value = service.market(
            conn,
            auth.user_id,
            market_clock(conn, query_as_of, settings.business.market_rules),
            query_as_of,
            settings.business.realtime.intervals.effective_stale_threshold_s,
            market_rules=settings.business.market_rules,
            all_market_interval_s=settings.business.realtime.intervals.all_market_interval_s,
        )
    return response(value, if_none_match)


@router.get("/reconciliation")
def reconciliation(
    auth: AuthDep, engine: EngineDep, account_id: uuid.UUID | None = None
) -> models.ReconciliationResult:
    from app.aggregates.reconciliation import read

    now = dt.datetime.now(dt.UTC)
    with engine.connect() as conn:
        identifier = service.select_account(conn, auth.user_id, account_id, at=now)
        result = read(conn, identifier, now)
    return models.ReconciliationResult.model_validate_json(
        json.dumps(
            {
                "status": result["status"],
                "as_of": result["as_of"],
                "items": result["items"],
                "account_snapshot_as_of": result["account_snapshot_as_of"],
                "account_snapshot_stale": result["account_snapshot_stale"],
            },
            default=str,
        )
    )
