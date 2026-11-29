"""Offline close limit prices, evidence preflight and intraday compatibility."""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import Connection

from app.aggregates.market_limits import _limit_prices, close_limit_counts
from app.aggregates.market_overview import _limit_counts

DAY = dt.date(2026, 7, 3)
AS_OF = dt.datetime(2026, 7, 3, 10, tzinfo=dt.UTC)
CODE = "TEST-A.SH"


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
    assert _limit_prices(Decimal(previous), Decimal(pct)) == (Decimal(up), Decimal(down))


class NoQueries:
    def execute(self, statement: object) -> None:
        pytest.fail(f"local preflight issued a query: {statement}")


@pytest.mark.parametrize(
    ("bar_overrides", "stock_overrides"),
    [
        ({"is_suspended": None}, {}),
        ({"volume": None}, {}),
        ({"volume": 0}, {}),
        ({"is_suspended": True}, {}),
        ({"code": "TEST-MISSING.SH"}, {}),
        ({"code": "TEST-A.BJ"}, {}),
        ({}, {"exchange": "BJ"}),
        ({}, {"board": None}),
        ({}, {"board": "bse"}),
        ({}, {"list_date": None}),
        ({}, {"list_date": DAY + dt.timedelta(days=1)}),
        ({"pre_close": Decimal("0")}, {}),
        ({"pre_close": "10"}, {}),
        ({"close": "11"}, {}),
        ({"close": Decimal("11.001")}, {}),
    ],
    ids=[
        "no-suspension",
        "no-volume",
        "only-zero-volume",
        "only-suspended",
        "no-security",
        "bj-code",
        "bj-exchange",
        "no-board",
        "bse",
        "no-list-date",
        "future-list-date",
        "zero-previous",
        "nondecimal-previous",
        "nondecimal-close",
        "off-tick-close",
    ],
)
def test_preflight_returns_none_before_querying(
    bar_overrides: dict[str, object], stock_overrides: dict[str, object]
) -> None:
    bar = {
        "code": CODE,
        "trade_date": DAY,
        "is_suspended": False,
        "volume": Decimal(100),
        "pre_close": Decimal(10),
        "close": Decimal(11),
    }
    stock = {"board": "main", "exchange": "SH", "list_date": dt.date(2020, 1, 1), "risk_flag": None}
    # 同一个 BJ 代码即使配了沪深板块，也必须闭门。
    row = SimpleNamespace(_mapping=bar | bar_overrides)
    stocks = {CODE: SimpleNamespace(_mapping=stock | stock_overrides)}
    stocks["TEST-A.BJ"] = stocks[CODE]
    assert (
        close_limit_counts(cast(Connection, NoQueries()), rows=[row], stocks=stocks, as_of=AS_OF)
        is None
    )


def test_mixed_trade_dates_fail_preflight_even_with_suspended_row() -> None:
    bar = {
        "code": CODE,
        "trade_date": DAY,
        "is_suspended": False,
        "volume": Decimal(100),
        "pre_close": Decimal(10),
        "close": Decimal(11),
    }
    rows = [
        SimpleNamespace(_mapping=bar),
        SimpleNamespace(
            _mapping=bar | {"trade_date": DAY - dt.timedelta(days=1), "is_suspended": True}
        ),
    ]
    stocks = {CODE: SimpleNamespace(_mapping={"board": "main", "list_date": dt.date(2020, 1, 1)})}
    assert (
        close_limit_counts(cast(Connection, NoQueries()), rows=rows, stocks=stocks, as_of=AS_OF)
        is None
    )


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
    assert _limit_counts(rows, close_mode=False) == (1, 0)
    rows.append(SimpleNamespace(_mapping=quote | {"limit_down": None}))
    assert _limit_counts(rows, close_mode=False) == (None, None)
