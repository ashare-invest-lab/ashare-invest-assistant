"""Exercise the real aggregate and quote routes with synthetic, offline data."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import socket
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy import Connection, Result, Select

from app.aggregates.models import MarketClock
from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.config import get_settings
from app.config_files import RealtimeIntervals
from app.marketdata.quotes_read import QuoteItem, QuotesResponse
from app.schemas.enums import DataStatus, MarketSession

OWNER = uuid.UUID(int=1128)
CODE = "990001.SH"
NOW = dt.datetime(2026, 11, 13, 9, tzinfo=dt.UTC)


@pytest.fixture
def intervals(request: pytest.FixtureRequest) -> RealtimeIntervals:
    return RealtimeIntervals(
        quote_interval_s=23,
        all_market_interval_s=60,
        pro_tier1_interval_s=60,
        pro_tier2_interval_s=300,
        stale_threshold_s=getattr(request, "param", None),
    )


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, intervals: RealtimeIntervals) -> Iterator[TestClient]:
    def deny_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("G-FIX-1128c tests must not connect to any service")

    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)

    conn = MagicMock(spec=Connection)
    rows = MagicMock(spec=Result)
    rows.all.return_value = []
    rows.scalar_one_or_none.return_value = None
    rows.scalar_one.return_value = 0
    rows.scalars.return_value.all.return_value = []
    rows.__enter__.return_value = rows
    rows.__iter__.return_value = []

    def execute(statement: object) -> Result[tuple[object, ...]]:
        assert isinstance(statement, Select)
        return rows

    conn.execute.side_effect = execute

    clock = MarketClock(trade_date=NOW.date(), session=MarketSession.CLOSED)
    monkeypatch.setattr(aggregates, "market_clock", lambda *args: clock)

    def read_quotes(
        connection: Connection, owner: uuid.UUID, codes: tuple[str, ...]
    ) -> QuotesResponse:
        assert connection is conn
        assert owner == OWNER
        assert codes == (CODE,)
        return QuotesResponse(
            items=[
                QuoteItem(
                    security_code=CODE,
                    name="虚构证券",
                    price="1",
                    t=NOW.isoformat(),
                    data_status=DataStatus.STALE,
                    data_as_of=NOW.isoformat(),
                    gaps=[],
                )
            ]
        )

    monkeypatch.setattr(quotes, "read_quotes", read_quotes)
    engine = SimpleNamespace(connect=lambda: nullcontext(conn))
    settings = SimpleNamespace(
        business=SimpleNamespace(market_rules=None, realtime=SimpleNamespace(intervals=intervals))
    )
    app = FastAPI()
    app.include_router(aggregates.router, prefix="/api/v1")
    app.include_router(quotes.router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as test_client:
        yield test_client


@pytest.mark.parametrize("endpoint", ["terminal", "today"])
@pytest.mark.parametrize("intervals", [180, None], indirect=True, ids=["configured", "derived"])
def test_aggregate_uses_effective_threshold(
    client: TestClient, intervals: RealtimeIntervals, endpoint: str
) -> None:
    response = client.get(f"/api/v1/{endpoint}")
    assert response.status_code == 200
    value = response.json()["stale_threshold_s"]
    assert type(value) is int
    assert value >= 1
    expected = intervals.stale_threshold_s
    if expected is None:
        expected = 2 * intervals.quote_interval_s
    assert value == expected == intervals.effective_stale_threshold_s


def has_stale_threshold(value: JsonValue) -> bool:
    if isinstance(value, dict):
        return "stale_threshold_s" in value or any(
            has_stale_threshold(item) for item in value.values()
        )
    return isinstance(value, list) and any(has_stale_threshold(item) for item in value)


def test_quotes_omits_threshold_at_every_level(client: TestClient) -> None:
    response = client.get("/api/v1/quotes", params={"codes": CODE})
    assert response.status_code == 200
    payload = response.json()
    assert payload["items"][0]["security_code"] == CODE
    assert not has_stale_threshold(payload)


def test_openapi_requires_threshold_only_on_aggregate_responses(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schemas = response.json()["components"]["schemas"]
    for name in ("Terminal", "Today"):
        schema = schemas[name]
        assert "stale_threshold_s" in schema["required"]
        field = schema["properties"]["stale_threshold_s"]
        assert field["type"] == "integer"
        assert field["minimum"] == 1
    assert "stale_threshold_s" not in schemas["QuotesResponse"]["properties"]
