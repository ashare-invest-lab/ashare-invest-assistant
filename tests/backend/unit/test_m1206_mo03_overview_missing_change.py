"""用虚构行情行验证涨跌家数与成交额。

_tally 的行已在内存，时区在读库边界覆盖。日线版本排序也由真 PG 读库用例覆盖。
"""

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
BEIJING = dt.timezone(dt.timedelta(hours=8))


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


@pytest.mark.parametrize("negative_first", [False, True], ids=["positive-first", "negative-first"])
def test_negative_amount_without_previous_close_invalidates_turnover(negative_first: bool) -> None:
    rows: list[object] = [
        daily_row("999991.SH", "9", "100"),
        daily_row("999992.SZ", None, "-10"),
    ]
    if negative_first:
        rows.reverse()

    tally = market._tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (2, 1)
    assert tally.breadth is not None
    assert (tally.breadth.up, tally.breadth.missing_change) == (1, 1)


def test_negative_amount_with_previous_close_keeps_direction() -> None:
    row = daily_row("999991.SH", "11", "-10")

    tally = market._tally([row], close=True, full_market=False, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (1, 1)
    assert tally.breadth is not None
    assert (tally.breadth.down, tally.breadth.missing_change) == (1, 0)


@pytest.mark.parametrize(
    ("amounts", "expected"),
    [
        (("0",), Decimal(0)),
        (("100", "0"), Decimal(100)),
        (("100", None), None),
    ],
    ids=["zero", "positive-and-zero", "positive-and-null"],
)
def test_positive_volume_close_amounts(
    amounts: tuple[str | None, ...], expected: Decimal | None,
) -> None:
    rows: list[object] = [
        daily_row(f"99999{i}.SH", "9", amount) for i, amount in enumerate(amounts, start=1)
    ]

    tally = market._tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover == expected
    if expected == 0:
        assert market._text(tally.turnover) == "0"
    assert tally.trading == tally.direction_count == len(amounts)


def test_ordinary_intraday_negative_amount_keeps_direction_and_invalidates_turnover() -> None:
    row = quote("999991.SH", "-1", "-10")

    tally = market._tally([row], close=False, full_market=False, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (1, 1)
    assert tally.breadth is not None
    assert (tally.breadth.down, tally.breadth.missing_change) == (1, 0)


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
    conn.scalar.return_value = None
    conn.scalars.return_value.all.return_value = []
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
    gate, = (g for g in result.gaps if g.key == "market.breadth.bj_gate")
    assert gate.message == "BJ 门闩待 T-A172 §10 可信证据（本人池无北交所标的，沪深口径照常统计）"
    assert "BJ" not in gap.message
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


@pytest.mark.parametrize("close", [False, True], ids=["intraday", "close"])
@pytest.mark.parametrize("full_market", [False, True], ids=["legacy", "full-market"])
@pytest.mark.parametrize(
    ("complete", "expected_turnover"), [(False, None), (True, Decimal(0))],
    ids=["incomplete", "complete"],
)
def test_empty_tally_preserves_breadth_and_turnover(
    close: bool, full_market: bool, complete: bool, expected_turnover: Decimal | None,
) -> None:
    tally = market._tally([], close=close, full_market=full_market, complete=complete)

    assert tally.breadth is None
    assert tally.turnover == expected_turnover
    assert (tally.trading, tally.direction_count, tally.suspended) == (0, 0, 0)


def test_overview_with_no_daily_rows_reports_no_turnover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    day = AS_OF.date()
    as_of = dt.datetime.combine(day, dt.time(17, 20), BEIJING)
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    conn.execute.return_value.scalar_one_or_none.return_value = None
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: UUID(int=2))
    monkeypatch.setattr(market, "_stock_rows", lambda *_: [{"code": "999991.SH"}])
    clock = MarketClock(trade_date=day, session=MarketSession.CLOSED)

    result = market.build_market_overview(conn, UUID(int=1), clock, as_of)

    assert result.breadth is None
    assert result.turnover_total is None


@pytest.mark.parametrize("zone", [dt.UTC, BEIJING], ids=["UTC", "UTC+08"])
def test_overview_uses_close_at_same_instant_in_both_timezones(
    monkeypatch: pytest.MonkeyPatch, zone: dt.tzinfo,
) -> None:
    day = AS_OF.date()
    as_of = dt.datetime.combine(day, dt.time(17, 10), BEIJING).astimezone(zone)
    code = "999991.SH"
    licence = UUID(int=2)
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    conn.execute.return_value.scalar_one_or_none.return_value = None
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: licence)
    monkeypatch.setattr(market, "_stock_rows", lambda *_: [{"code": code}])
    read_daily = Mock(return_value=[{**daily_row(code, None, "100"), "trade_date": day}])
    monkeypatch.setattr(market, "_daily_rows", read_daily)
    clock = MarketClock(trade_date=day, session=MarketSession.CLOSED)

    result = market.build_market_overview(conn, UUID(int=1), clock, as_of)

    read_daily.assert_called_once_with(
        conn, (code,), licence, day, as_of, exact_day=True, index_codes=(),
    )
    assert result.basis is not None
    assert result.basis.mode == "close"
    assert result.turnover_total == "100"
    assert result.breadth is not None
    assert result.breadth.missing_change == 1
