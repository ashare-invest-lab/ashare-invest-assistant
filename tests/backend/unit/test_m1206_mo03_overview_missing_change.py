"""Fictional market overview rows for breadth and turnover regression tests."""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import Connection

from app.aggregates import market_overview as market
from app.aggregates.models import MarketClock
from app.marketdata import daily_snapshot
from app.schemas.enums import GapReason, MarketSession

AS_OF = dt.datetime(2026, 11, 13, 2, tzinfo=dt.UTC)


def daily_row(
    code: str,
    previous: str | None,
    amount: str | None,
    *,
    suspended: bool | None = False,
) -> dict[str, object]:
    return {
        "code": code,
        "close": "10",
        "pre_close": previous,
        "volume": "100",
        "amount": amount,
        "is_suspended": suspended,
    }


def quote(code: str, change: str | None, amount: str) -> dict[str, object]:
    return {
        "code": code,
        "ts": AS_OF,
        "price": "10",
        "pct_change": change,
        "volume": "100",
        "amount": amount,
        "is_suspended": False,
        "limit_up": False,
        "limit_down": False,
        "payload": {"endpoint": market.FULL_MARKET_ENDPOINT, "shares_per_unit": "100"},
    }


def test_all_changes_missing_keeps_turnover_and_excludes_suspended_row() -> None:
    rows: list[object] = [
        daily_row("999991.SH", None, "100"),
        daily_row("999992.SZ", "0", "200"),
        daily_row("999993.SH", "-1", "300"),
        daily_row("999994.SH", None, None, suspended=True),
    ]

    tally = market._tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover == Decimal("600")
    assert (tally.trading, tally.suspended) == (3, 1)
    breadth = tally.breadth
    assert breadth is not None
    assert breadth.missing_change == 3
    assert (breadth.up, breadth.down, breadth.flat) == (None, None, None)
    assert (breadth.up_ratio, breadth.down_ratio, breadth.flat_ratio) == (None, None, None)


def test_full_market_turnover_and_observation_count_missing_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        quote("999991.SH", "1", "100"),
        quote("999992.SZ", "-1", "200"),
        quote("999993.SH", "0", "300"),
        quote("999994.SZ", None, "400"),
        quote("999995.BJ", None, "500"),
    ]
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: UUID(int=2))
    monkeypatch.setattr(market, "_stock_rows", lambda *_: rows)
    monkeypatch.setattr(market, "_latest_full_market", lambda *_: rows)
    clock = MarketClock(trade_date=AS_OF.date(), session=MarketSession.MORNING)

    result = market.build_market_overview(conn, UUID(int=1), clock, AS_OF)

    assert result.turnover_total == "1000"
    assert result.basis is not None
    assert result.basis.trading == 4
    observation = result.intraday_observation
    assert observation is not None
    assert observation.trading == 5
    for breadth, missing in ((result.breadth, 1), (observation.breadth, 2)):
        assert breadth is not None
        assert breadth.missing_change == missing
        assert (breadth.up, breadth.down, breadth.flat) == (1, 1, 1)
        assert (breadth.up_ratio, breadth.down_ratio, breadth.flat_ratio) == ("0.3333",) * 3
    gap, = (gap for gap in result.gaps if gap.key == "market.breadth")
    assert gap.reason is GapReason.NO_SOURCE
    assert "BJ 门闩待 T-A172 §10 可信证据" in gap.message
    assert "1 行缺涨跌幅比较值，未计入涨跌家数" in gap.message
    assert "2 行缺涨跌幅比较值，未计入涨跌家数" in gap.message


def test_no_missing_changes_keeps_intraday_turnover_and_reports_zero() -> None:
    rows: list[object] = [quote("999991.SH", "1", "120"), quote("999992.SZ", "-2", "230")]

    tally = market._tally(rows, close=False, full_market=True, complete=True)

    assert tally.turnover == Decimal("350")
    breadth = tally.breadth
    assert breadth is not None
    assert breadth.missing_change == 0
    assert (breadth.up, breadth.down, breadth.flat) == (1, 1, 0)
    assert (breadth.up_ratio, breadth.down_ratio, breadth.flat_ratio) == (
        "0.5000", "0.5000", "0.0000",
    )


@pytest.mark.parametrize("full_market", [False, True], ids=["legacy", "full-market"])
@pytest.mark.parametrize("field", ["amount", "is_suspended"])
def test_intraday_turnover_stays_null_without_amount_or_suspension_status(
    full_market: bool, field: str,
) -> None:
    row = quote("999991.SH", None, "100")
    row[field] = None

    tally = market._tally([row], close=False, full_market=full_market, complete=True)

    assert tally.turnover is None
