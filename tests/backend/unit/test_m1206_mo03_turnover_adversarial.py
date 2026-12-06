"""用虚构投影行验证市场概览金额的边界和响应序列化。"""

# ruff: noqa: S101
from decimal import Decimal
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import Connection

from app.aggregates import market_overview as market
from app.aggregates.models import MarketClock
from app.marketdata import daily_snapshot
from app.schemas.enums import GapReason, MarketSession
from tests.backend.unit.test_m1206_mo03_overview_missing_change import AS_OF, daily_row, quote


def test_close_negative_amount_with_previous_close_cannot_leave_a_partial_total() -> None:
    rows: list[object] = [
        daily_row("999991.SH", "9", "100"),
        daily_row("999992.SH", "11", "-10"),
    ]

    tally = market._tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (2, 2)
    assert tally.breadth is not None
    assert (tally.breadth.up, tally.breadth.down, tally.breadth.missing_change) == (1, 1, 0)


@pytest.mark.parametrize("close", [False, True], ids=["intraday", "close"])
@pytest.mark.parametrize("invalid_amount", ["-10", "0"], ids=["negative", "zero"])
def test_full_market_requires_positive_raw_amount(
    close: bool, invalid_amount: str,
) -> None:
    positive = quote("999991.SH", "1", "100")
    invalid = quote("999992.SH", "-1", invalid_amount)
    invalid["payload"] = {
        "endpoint": market.FULL_MARKET_ENDPOINT,
        "shares_per_unit": "100",
        "amount": "200",
    }
    for row in (positive, invalid):
        row.update(close="10", pre_close="9")

    tally = market._tally([positive, invalid], close=close, full_market=True, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (1, 1)
    assert tally.breadth is not None
    assert (tally.breadth.up, tally.breadth.down, tally.breadth.missing_change) == (1, 0, 0)


@pytest.mark.parametrize("close", [False, True], ids=["intraday", "close"])
@pytest.mark.parametrize(
    "amount", [None, Decimal("NaN"), Decimal("Infinity"), "-Infinity", True, "无效"],
    ids=["null", "nan", "inf", "negative-inf-text", "bool", "invalid-text"],
)
def test_invalid_amount_preserves_direction_without_producing_turnover(
    close: bool, amount: object,
) -> None:
    row = daily_row("999991.SH", "9", "100") if close else quote("999991.SH", "1", "100")
    row["amount"] = amount

    tally = market._tally([row], close=close, full_market=False, complete=True)

    assert tally.turnover is None
    assert (tally.trading, tally.direction_count) == (1, 1)
    assert tally.breadth is not None
    assert (tally.breadth.up, tally.breadth.missing_change) == (1, 0)


@pytest.mark.parametrize(
    ("raw_amount", "payload_amount", "expected"),
    [(True, "100", Decimal(100)), (None, "-10", None), ("-10", "100", None)],
    ids=["bad-raw-falls-back", "negative-payload", "negative-raw-takes-priority"],
)
def test_ordinary_intraday_amount_fallback(
    raw_amount: object, payload_amount: str, expected: Decimal | None,
) -> None:
    row = quote("999991.SH", "1", "100")
    row.update(amount=raw_amount, payload={"amount": payload_amount})

    tally = market._tally([row], close=False, full_market=False, complete=True)

    assert tally.turnover == expected
    assert (tally.trading, tally.direction_count) == (1, 1)


def test_incomplete_projected_row_is_distinct_from_null_amount() -> None:
    row = daily_row("999991.SH", "9", None)
    del row["amount"]

    with pytest.raises(KeyError, match="amount"):
        market._tally([row], close=True, full_market=False, complete=True)


@pytest.mark.parametrize(
    "stock_amount", ["0", Decimal("0.0000")], ids=["unscaled-zero", "pg-scale-zero"],
)
def test_close_serializes_confirmed_zero_turnover_and_excludes_index_amount(
    monkeypatch: pytest.MonkeyPatch, stock_amount: object,
) -> None:
    stock_code, index_code = "999991.SH", "999992.SH"
    day = AS_OF.date()
    as_of = AS_OF.replace(hour=9, minute=20)
    stock = {**daily_row(stock_code, None, "0"), "trade_date": day, "amount": stock_amount}
    index = {**daily_row(index_code, "9", "100"), "trade_date": day}
    card = market.MarketIndexQuote(
        security_code=index_code, name="虚构指数", price=None, change_pct=None, amount=None, t=None,
    )
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: UUID(int=2))
    monkeypatch.setattr(market, "_stock_rows", lambda *_: [{"code": stock_code}])
    monkeypatch.setattr(market, "_index_cards", lambda *_: [card])
    monkeypatch.setattr(market, "_index_daily_rows", lambda *_: [])
    monkeypatch.setattr(market, "_daily_rows", lambda *_args, **_kwargs: [stock, index])
    conn = Mock(spec=Connection)
    conn.execute.return_value.scalar_one_or_none.return_value = None
    clock = MarketClock(trade_date=day, session=MarketSession.CLOSED)

    overview = market.build_market_overview(conn, UUID(int=1), clock, as_of)

    assert overview.basis is not None
    assert overview.basis.trading == 1
    assert overview.breadth is not None
    assert overview.breadth.missing_change == 1
    assert overview.indices[0].amount == "100"
    assert ("market.turnover_total", GapReason.NO_SOURCE) not in {
        (gap.key, gap.reason) for gap in overview.gaps
    }
    assert overview.model_dump(mode="json")["turnover_total"] == "0"
