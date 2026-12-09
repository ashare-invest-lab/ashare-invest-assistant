"""Exercise the aggregate and quotes routes with synthetic, offline data."""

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
import yaml
from app.aggregates import models, products, service
from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.config_files import MarketRulesConfig, RealtimeIntervals
from app.marketdata import daily_snapshot, quotes_read
from app.schemas.enums import MarketSession
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Select
from sqlalchemy.sql.selectable import Join

OWNER, ACCOUNT, LICENCE = (uuid.UUID(int=i) for i in range(301, 304))
CODES = ("999991.SH", "999992.SH")
NOW = dt.datetime(2041, 5, 7, 2, tzinfo=dt.UTC)


@pytest.fixture
def configured_threshold() -> int | None:
    return 45


@pytest.fixture
def world(
    monkeypatch: pytest.MonkeyPatch, configured_threshold: int | None
) -> Iterator[SimpleNamespace]:
    forbidden = Mock(side_effect=AssertionError("External connections are forbidden"))
    monkeypatch.setattr(socket, "create_connection", forbidden)

    intervals = RealtimeIntervals(
        quote_interval_s=15,
        all_market_interval_s=180,
        pro_tier1_interval_s=60,
        pro_tier2_interval_s=120,
        stale_threshold_s=configured_threshold,
    )
    rules_path = Path(__file__).resolve().parents[3] / "config/market_rules.yaml"
    rules = MarketRulesConfig.model_validate(yaml.safe_load(rules_path.read_text(encoding="utf-8")))
    settings = SimpleNamespace(
        business=SimpleNamespace(
            market_rules=rules, realtime=SimpleNamespace(intervals=intervals)
        )
    )
    conn = MagicMock(spec=Connection)

    def execute(statement: Select[Any]) -> MagicMock:
        assert statement.is_select
        source = statement.get_final_froms()[0]
        table = source.left.fullname if isinstance(source, Join) else source.fullname
        result = MagicMock()
        if table == "app.accounts":
            params = statement.compile().params
            assert params["user_id_1"] == OWNER
            if "id_1" in params:
                assert params["id_1"] == ACCOUNT
                result.first.return_value = (ACCOUNT,)
            else:
                result.scalar_one_or_none.return_value = None
        elif table == "app.watchlist_items":
            result.all.return_value = [
                SimpleNamespace(security_code=code) for code in CODES
            ]
        elif table == "app.user_realtime_prefs":
            result.scalar_one_or_none.return_value = list(CODES)
        elif table == "market.securities":
            rows = [
                SimpleNamespace(code=code, name="合成行情", type="stock")
                for code in CODES
            ]
            result.all.return_value = rows
            result.__iter__.side_effect = lambda: iter(rows)
        elif table == "market.quotes_snapshot":
            result.all.return_value = [
                SimpleNamespace(
                    code=code,
                    ts=NOW - dt.timedelta(seconds=age),
                    fetched_at=NOW,
                    price=Decimal("1.25"),
                    pct_change=None,
                    volume=None,
                    amount=None,
                    batch_id=uuid.UUID(int=304),
                    revision=1,
                )
                for code, age in zip(CODES, (45, 46), strict=True)
            ]
        elif table == "market.daily_bars":
            result.all.return_value = []
        elif table == "market.trading_calendar":
            day = NOW.astimezone(quotes_read.BEIJING).date()
            assert statement.compile().params["date_1"] == day  # noqa: S101
            if list(statement.selected_columns.keys()) == ["is_open"]:
                result.scalar_one_or_none.return_value = True
            else:
                result.scalar_one_or_none.return_value = day - dt.timedelta(days=1)
        elif table == "app.notifications":
            result.scalar_one.return_value = 0
        elif table == "app.broker_position_snapshots":
            result.first.return_value = None
        elif table == "app.daily_reports":
            result.scalars.return_value.all.return_value = []
        else:
            pytest.fail(f"Unexpected read: {table}")
        return result

    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    conn.execute.side_effect = execute
    monkeypatch.setattr(
        quotes_read,
        "dt",
        SimpleNamespace(
            datetime=Frozen, UTC=dt.UTC, time=dt.time, timedelta=dt.timedelta
        ),
    )
    monkeypatch.setattr(aggregates, "dt", SimpleNamespace(datetime=Frozen, UTC=dt.UTC))
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE))
    reader = Mock(wraps=quotes_read.read_quotes)
    monkeypatch.setattr(quotes_read, "read_quotes", reader)
    monkeypatch.setattr(
        aggregates,
        "market_clock",
        Mock(
            return_value=models.MarketClock(
                trade_date=NOW.date(), session=MarketSession.MORNING
            )
        ),
    )
    monkeypatch.setattr(
        service,
        "_account",
        Mock(return_value=SimpleNamespace(positions={}, cash=Decimal(100))),
    )
    monkeypatch.setattr(products, "owned_suggestions", Mock(return_value={}))
    monkeypatch.setattr(products, "reasons", Mock(return_value=[]))
    empty = {"items": [], "more": False}
    block_names = (
        "pending_plan_drafts",
        "released_reasons",
        "risk_flags",
        "invalidations_today",
        "alerts",
    )
    monkeypatch.setattr(
        products,
        "blocks",
        Mock(
            return_value=dict.fromkeys(block_names, empty)
            | {"gaps": [], "evidence": []}
        ),
    )
    monkeypatch.setattr(
        service,
        "read_reconciliation",
        Mock(
            return_value={
                "status": "not_imported",
                "as_of": None,
                "diff_count": 0,
                "important_count": 0,
                "account_snapshot_as_of": None,
                "account_snapshot_stale": False,
            }
        ),
    )
    monkeypatch.setattr(service.t_view, "today_trades", Mock(return_value={}))
    monkeypatch.setattr(service.t_view, "snapshot_basis", Mock(return_value=None))

    app = FastAPI()
    app.include_router(aggregates.router)
    app.include_router(quotes.router)
    app.dependency_overrides[deps.get_engine] = lambda: SimpleNamespace(
        connect=lambda: nullcontext(conn)
    )
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    app.dependency_overrides[deps.get_settings] = lambda: settings
    with TestClient(app) as client:
        monkeypatch.setattr(socket.socket, "connect", forbidden)
        yield SimpleNamespace(
            client=client, conn=conn, intervals=intervals, reader=reader
        )


@pytest.mark.parametrize(("configured_threshold", "expected"), [(None, 30), (45, 45)])
@pytest.mark.parametrize("path", ["/terminal", "/today"])
def test_aggregate_projects_and_uses_effective_threshold(
    world: SimpleNamespace, path: str, configured_threshold: int | None, expected: int
) -> None:
    response = world.client.get(path, params={"account_id": str(ACCOUNT)})

    assert response.status_code == 200
    payload = response.json()
    threshold = payload["stale_threshold_s"]
    assert type(threshold) is int
    assert threshold >= 1
    assert threshold == world.intervals.effective_stale_threshold_s == expected
    assert threshold == (configured_threshold or 2 * world.intervals.quote_interval_s)
    world.reader.assert_called_once_with(
        world.conn, OWNER, CODES, stale_threshold_s=threshold, as_of=NOW,
    )
    rows = payload["rows"] if path == "/terminal" else payload["focus"]["items"]
    assert {row["security_code"]: row["data_status"] for row in rows} == {
        CODES[0]: "fresh" if expected == 45 else "stale",
        CODES[1]: "stale",
    }
    assert all("stale_threshold_s" not in row for row in rows)


@pytest.mark.parametrize("scope", ["all", "watchlist", "holdings"])
@pytest.mark.parametrize("account_id", [None, str(ACCOUNT)])
def test_terminal_scope_and_account_project_threshold(
    world: SimpleNamespace, scope: str, account_id: str | None
) -> None:
    params = {"scope": scope}
    if account_id is not None:
        params["account_id"] = account_id
    response = world.client.get("/terminal", params=params)

    assert response.status_code == 200
    assert response.json()["account_id"] == account_id
    assert (
        response.json()["stale_threshold_s"]
        == world.intervals.effective_stale_threshold_s
        == 45
    )


def test_quotes_omits_threshold_and_realtime_items_keep_market_timestamp(
    world: SimpleNamespace,
) -> None:
    response = world.client.get("/quotes", params={"codes": ",".join(CODES)})

    assert response.status_code == 200
    payload = response.json()
    assert "stale_threshold_s" not in payload
    assert [item["data_status"] for item in payload["items"]] == ["fresh", "stale"]
    for item, age in zip(payload["items"], (45, 46), strict=True):
        assert "stale_threshold_s" not in item
        assert "fetched_at" not in item
        assert dt.datetime.fromisoformat(item["t"]) == NOW - dt.timedelta(seconds=age)
        assert item["data_as_of"] == item["t"]
