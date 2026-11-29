"""Run quote and aggregate HTTP routes against synthetic rows, without network I/O."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import socket
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Select

from app.aggregates import models, service
from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.config import BusinessConfig, Settings, load_yaml_dir
from app.marketdata import daily_snapshot, quotes_read
from app.schemas.enums import MarketSession

USER, LICENCE, BATCH = (uuid.UUID(int=value) for value in (4891, 4892, 4893))
WITH_CLOSE, WITHOUT_CLOSE = "999991.SH", "999992.SH"
CODES = (WITH_CLOSE, WITHOUT_CLOSE)


@pytest.fixture
def world(
    monkeypatch: pytest.MonkeyPatch, fixed_aggregate_clock: dt.datetime, repo_root: Path
) -> Iterator[SimpleNamespace]:
    now = fixed_aggregate_clock
    stamp = now - dt.timedelta(seconds=1)
    prior_day = now.date() - dt.timedelta(days=1)
    clock = models.MarketClock(trade_date=now.date(), session=MarketSession.MORNING)
    state = SimpleNamespace(
        source="fake", now=now, stamp=stamp, clock=clock, reads=[],
        business=BusinessConfig.model_validate(load_yaml_dir(repo_root / "config")),
    )
    securities = [SimpleNamespace(code=code, name="合成行情", type="stock") for code in CODES]
    snapshots = [
        SimpleNamespace(
            code=code, ts=stamp, fetched_at=now, batch_id=BATCH, revision=0,
            price=Decimal(price), pct_change=None, volume=None, amount=None,
        )
        for code, price in zip(CODES, ("11.25", "12.50"), strict=True)
    ]
    close = SimpleNamespace(
        code=WITH_CLOSE, trade_date=prior_day,
        fetched_at=dt.datetime.combine(prior_day, dt.time(9), dt.UTC),
        close=Decimal("10.00"), pre_close=None, volume=None, amount=None,
    )

    def execute(statement: Select[tuple[object, ...]]) -> MagicMock:
        (source,) = statement.get_final_froms()
        table = source.fullname
        state.reads.append(table)
        result = MagicMock()
        result.scalar_one_or_none.return_value = None
        if table == "market.securities":
            result.all.return_value = securities
            result.__iter__.return_value = securities
        elif table == "app.watchlist_items":
            result.all.return_value = [SimpleNamespace(security_code=code) for code in CODES]
        elif table == "app.user_realtime_prefs":
            result.scalar_one_or_none.return_value = list(CODES)
        elif table == "market.quotes_snapshot":
            result.all.return_value = snapshots
        elif table == "market.daily_bars":
            result.all.return_value = [close]
        elif table == "market.trading_calendar":
            result.scalar_one_or_none.return_value = True
        elif table in {"app.notifications", "app.action_plans", "app.risk_events"}:
            result.scalar_one.return_value = 0
        elif table in {"app.suggestions", "app.plan_drafts"}:
            result.all.return_value = []
            result.scalar_one.return_value = 0
        elif table == "app.alerts":
            result.__enter__.return_value = []
        elif table == "app.daily_reports":
            result.scalars.return_value.all.return_value = []
        elif table != "app.accounts":
            pytest.fail(f"Unexpected query to {table}")
        return result

    conn = MagicMock(spec=Connection)
    conn.execute.side_effect = execute
    state.conn = conn

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return now.astimezone(tz) if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(
        quotes_read, "dt",
        SimpleNamespace(datetime=FixedDateTime, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC),
    )
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE))
    monkeypatch.setattr(aggregates, "market_clock", Mock(return_value=clock))
    app = FastAPI()
    app.include_router(aggregates.router, prefix="/api/v1")
    app.include_router(quotes.router, prefix="/api/v1")
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=USER)
    engine = SimpleNamespace(connect=lambda: nullcontext(conn))
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.get_settings] = lambda: Settings.model_construct(
        app_env="test", realtime_quotes_source=state.source, business=state.business,
    )

    with TestClient(app) as client:
        # Start the ASGI portal before blocking sockets so Windows can create its self-pipe.
        denied = Mock(side_effect=AssertionError("Aggregate quote tests must stay offline"))
        monkeypatch.setattr(socket.socket, "connect", denied)
        monkeypatch.setattr(socket.socket, "connect_ex", denied)
        monkeypatch.setattr(socket, "create_connection", denied)
        monkeypatch.setattr(socket, "getaddrinfo", denied)
        state.client = client
        yield state
        denied.assert_not_called()


def get(
    world: SimpleNamespace, endpoint: str, *, params: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = world.client.get(f"/api/v1/{endpoint}", params=params)
    assert response.status_code == 200
    return response.json()


def test_terminal_and_today_read_enabled_snapshots_with_or_without_a_prior_close(
    world: SimpleNamespace,
) -> None:
    terminal = get(world, "terminal")
    today = get(world, "today")
    prices = {WITH_CLOSE: "11.25", WITHOUT_CLOSE: "12.50"}
    for rows in (terminal["rows"], today["focus"]["items"]):
        assert {row["security_code"] for row in rows} == prices.keys()
        for row in rows:
            quote = row["quote"]
            assert quote is not None
            assert quote["price"] == prices[row["security_code"]]
            assert row["data_status"] == "fresh"
            assert row["data_as_of"] == quote["t"]
            assert dt.datetime.fromisoformat(row["data_as_of"]) == world.stamp
            assert quote["change_pct"] is None
            assert quote["amount"] is None
    assert world.reads.count("market.quotes_snapshot") == 2


def test_off_routes_match_omitted_settings_without_reading_snapshots(
    world: SimpleNamespace,
) -> None:
    world.source = "off"
    args = (world.conn, USER, None, world.clock, world.now)
    terminal = service.terminal(*args, "all")
    today = service.today(*args, interval_s=world.business.realtime.intervals.pro_tier1_interval_s)
    assert get(world, "terminal") == terminal.model_dump(mode="json")
    assert get(world, "today") == today.model_dump(mode="json")
    rows = {row.security_code: row for row in terminal.rows}
    assert rows[WITH_CLOSE].data_status == "stale"
    quote = rows[WITH_CLOSE].quote
    assert quote is not None
    assert quote.price == "10.00"
    assert rows[WITHOUT_CLOSE].data_status == "unavailable"
    assert rows[WITHOUT_CLOSE].quote is None
    assert not {"market.quotes_snapshot", "market.realtime_quotes"}.intersection(world.reads)


def test_mairui_replay_routes_match_off_without_reading_snapshots(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    for endpoint in ("quotes", "terminal", "today"):
        params = {"codes": ",".join(CODES)} if endpoint == "quotes" else None
        world.source = "mairui"
        world.reads.clear()
        actual = get(world, endpoint, params=params)

        assert world.reads.count("market.quotes_snapshot") == 0
        assert world.reads.count("market.daily_bars") == 1
        world.source = "off"
        assert actual == get(world, endpoint, params=params)


def test_online_mairui_routes_still_read_snapshots(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.source = "mairui"
    monkeypatch.setattr(quotes_read, "verification_is_offline", lambda: False)

    items = get(world, "quotes", params={"codes": ",".join(CODES)})["items"]
    terminal = get(world, "terminal")["rows"]
    today = get(world, "today")["focus"]["items"]

    expected = {WITH_CLOSE: "11.25", WITHOUT_CLOSE: "12.50"}
    assert {item["security_code"]: item["price"] for item in items} == expected
    for rows in (terminal, today):
        assert {row["security_code"]: row["quote"]["price"] for row in rows} == expected
    assert all(row["data_status"] == "fresh" for row in [*items, *terminal, *today])
    assert world.reads.count("market.quotes_snapshot") == 3


@pytest.mark.parametrize("source", ["fake", "off"])
def test_today_reuses_terminal_quote_reading(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    world.source = source
    expected = get(world, "terminal")["rows"]
    terminal = Mock(wraps=service.terminal)
    monkeypatch.setattr(service, "terminal", terminal)

    actual = get(world, "today")["focus"]["items"]

    terminal.assert_called_once()
    assert terminal.call_args.kwargs["settings"].realtime_quotes_source == source
    quote_keys = ("security_code", "quote", "data_status", "data_as_of")
    assert [tuple(row[key] for key in quote_keys) for row in actual] == [
        tuple(row[key] for key in quote_keys) for row in expected
    ]
