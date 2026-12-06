"""市场概览缺比较值时的虚构行回归测试。"""

# ruff: noqa: S101
from decimal import Decimal

from app.aggregates.market_overview import _tally
from tests.backend.unit.test_m1206_mo03_overview_missing_change import daily_row, quote


def test_non_numeric_and_non_finite_previous_closes_preserve_turnover() -> None:
    rows: list[object] = [
        daily_row("999991.SH", "无效", "100"),
        daily_row("999992.SH", "NaN", "200"),
        daily_row("999993.SH", "Infinity", "300"),
    ]

    tally = _tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover == Decimal("600")
    assert (tally.trading, tally.direction_count) == (3, 0)
    assert tally.breadth is not None
    assert tally.breadth.missing_change == 3
    assert (tally.breadth.up, tally.breadth.down, tally.breadth.flat) == (None, None, None)


def test_full_market_turnover_requires_unit_key_in_payload() -> None:
    row = quote("999991.SH", None, "100")
    row["payload"] = {"endpoint": "mairui.ssjy_all"}

    tally = _tally([row], close=False, full_market=True, complete=True)

    assert tally.turnover is None
    assert tally.trading == 0
    assert tally.breadth is not None
    assert tally.breadth.missing_change == 0


def test_negative_amount_without_previous_close_does_not_reduce_total() -> None:
    rows: list[object] = [
        daily_row("999991.SH", "9", "100"),
        daily_row("999992.SH", None, "-10"),
    ]

    tally = _tally(rows, close=True, full_market=False, complete=True)

    assert tally.turnover is None
