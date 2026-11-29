"""Offline close limit prices, evidence preflight and intraday compatibility."""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy import Connection

from app.aggregates import market_limits, market_overview
from app.aggregates.market_limits import _limit_prices
from app.aggregates.market_overview import _limit_counts
from app.marketdata import daily_snapshot

DAY = dt.date(2026, 7, 3)
AS_OF = dt.datetime(2026, 7, 3, 10, tzinfo=dt.UTC)
CODE = "TEST-A.SH"
LICENCE = UUID(int=1)
STOCK = {"board": "main", "exchange": "SH", "list_date": dt.date(2020, 1, 1)}
BAR = {
    "is_suspended": False,
    "volume": Decimal(100),
    "pre_close": Decimal(10),
    "close": Decimal(11),
}


def counts(conn: object, stocks: dict[str, object]) -> tuple[int | None, int | None]:
    return _limit_counts(
        [],
        True,
        conn=cast(Connection, conn),
        stocks=stocks,
        observed_day=DAY,
        licence=LICENCE,
        as_of=AS_OF,
    )


@pytest.mark.parametrize(
    ("previous", "pct", "up", "down"),
    [
        ("10", "10", "11.00", "9.00"),
        ("10", "20", "12.00", "8.00"),
        ("10.05", "10", "11.06", "9.05"),
        ("0.03", "10", "0.04", "0.02"),
        ("0.01", "10", "0.02", "0.01"),
        ("10", "5", "10.50", "9.50"),
    ],
    ids=["10pct", "20pct", "half-up", "one-tick", "floor", "old-main-st"],
)
def test_limit_prices(previous: str, pct: str, up: str, down: str) -> None:
    assert _limit_prices(Decimal(previous), Decimal(pct)) == (
        Decimal(up),
        Decimal(down),
    )


class NoQueries:
    def execute(self, statement: object) -> None:
        pytest.fail(f"local preflight issued a query: {statement}")


@pytest.mark.parametrize(
    ("code", "overrides"),
    [
        pytest.param(CODE, None, id="empty-pool"),
        pytest.param("TEST-A.BJ", {}, id="bj-code"),
        pytest.param(CODE, {"exchange": "BJ"}, id="bj-exchange"),
        pytest.param(CODE, {"board": None}, id="no-board"),
        pytest.param(CODE, {"board": "bse"}, id="bse"),
        pytest.param(CODE, {"list_date": None}, id="no-list-date"),
        pytest.param(CODE, {"list_date": DAY.replace(day=4)}, id="future-list-date"),
        pytest.param(CODE, {"risk_flag": "delisting"}, id="delisting"),
    ],
)
def test_pool_preflight_returns_none_before_querying(
    code: str, overrides: dict[str, object] | None
) -> None:
    pool = {} if overrides is None else {code: SimpleNamespace(_mapping=STOCK | overrides)}
    assert counts(NoQueries(), pool) == (None, None)


class BarsOnly:
    def __init__(self, overrides: dict[str, object] | None) -> None:
        self.rows = (
            [] if overrides is None else [SimpleNamespace(code=CODE, _mapping=BAR | overrides)]
        )
        self.queried = False

    def execute(self, statement: object) -> list[SimpleNamespace]:
        assert not self.queried
        assert "FROM market.daily_bars" in str(statement)
        self.queried = True
        return self.rows


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(None, id="no-row"),
        pytest.param({"is_suspended": None}, id="no-suspension"),
        pytest.param({"volume": None, "is_suspended": True}, id="no-volume"),
        pytest.param({"volume": Decimal("NaN")}, id="nan-volume"),
        pytest.param({"volume": -1}, id="negative-volume"),
        pytest.param({"pre_close": Decimal(0)}, id="zero-previous"),
        pytest.param({"pre_close": "10"}, id="nondecimal-previous"),
        pytest.param({"close": "11"}, id="nondecimal-close"),
        pytest.param({"close": Decimal("11.001")}, id="off-tick-close"),
    ],
)
def test_bar_preflight_returns_none_before_pit_queries(overrides: dict[str, object] | None) -> None:
    conn = BarsOnly(overrides)
    assert counts(conn, {CODE: SimpleNamespace(_mapping=STOCK)}) == (None, None)
    assert conn.queried


def test_final_after_matches_overview_and_daily_snapshot() -> None:
    assert market_limits.FINAL_AFTER == market_overview.FINAL_AFTER == daily_snapshot.FINAL_AFTER


def test_limit_counts_default_close_and_intraday_source_flags() -> None:
    quote = {
        "price": "10",
        "pct_change": "0",
        "amount": "1000",
        "volume": 100,
        "is_suspended": False,
        "limit_up": True,
        "limit_down": False,
    }
    rows: list[object] = [SimpleNamespace(_mapping=quote)]
    assert _limit_counts(rows, close_mode=True) == (None, None)
    assert _limit_counts([], close_mode=False) == (None, None)
    assert _limit_counts(rows, close_mode=False) == (1, 0)
    rows.append(SimpleNamespace(_mapping=quote | {"limit_down": None}))
    assert _limit_counts(rows, close_mode=False) == (None, None)
