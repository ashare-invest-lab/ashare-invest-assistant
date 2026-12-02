"""用虚构分钟线验证做 T 视图的股数投影。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection

from app.aggregates import t_view
from app.aggregates.models import TView
from app.schemas.enums import DataStatus, GapReason, SecurityType

NOW = dt.datetime(2026, 12, 1, 9, 31, tzinfo=t_view.BEIJING)


def _build_from_source(
    price: int, volume: int | Decimal, amount: int | Decimal,
    thresholds: t_view.Thresholds | None = None,
) -> TView:
    conn = Mock(spec=Connection)
    conn.execute.return_value = [
        SimpleNamespace(
            ts=NOW,
            close=Decimal(price),
            low=Decimal(price),
            high=Decimal(price),
            volume=Decimal(volume),
            amount=Decimal(amount),
            fetched_at=NOW,
            is_final=True,
        )
    ]
    return t_view.build(
        code="999991.SH",
        security_type=SecurityType.STOCK,
        base_qty=Decimal(50),
        sold_today=Decimal(0),
        holding_sellable=None,
        bars=t_view.today_bars(conn, "999991.SH", NOW.date(), NOW, licence=uuid.UUID(int=1)),
        history=[Decimal(2400)] * t_view.HISTORY_DAYS,
        now=NOW,
        trading_day=True,
        scheduled=True,
        interval_s=60,
        thresholds=thresholds,
    )


@pytest.mark.parametrize(
    ("price", "volume", "amount", "expected_vwap", "expected_ratio"),
    [
        (12, 10, 12000, "12.00", "100.00"),
        (10, 1, 1000, "10.00", "10.00"),
        (10, 100, 1000, "10.00", "10.00"),
    ],
    ids=["编排者例", "任务单手量例", "任务单股量例"],
)
def test_build_with_projected_volume(
    price: int, volume: int, amount: int, expected_vwap: str, expected_ratio: str
) -> None:
    view = _build_from_source(price, volume, amount)
    assert (view.vwap, view.dev_pct) == (expected_vwap, "0.0000")
    assert view.volume_ratio == expected_ratio
    assert view.data_status is DataStatus.FRESH


def test_build_with_pending_units() -> None:
    view = _build_from_source(10, 1, 370)
    assert (view.vwap, view.dev_pct, view.volume_ratio) == (None, None, None)
    assert view.data_status is DataStatus.PARTIAL
    assert [(gap.key, gap.reason, gap.message) for gap in view.gaps] == [
        ("t_view.vwap", GapReason.NO_SOURCE, "单位待核"),
        ("t_view.volume_ratio", GapReason.NO_SOURCE, "单位待核"),
    ]
    serialized = view.model_dump_json()
    assert all(value not in serialized for value in ("1200.00", "1000.00", "370.00", "-99.0000"))


PRICE = Decimal(10)
HANDS = (PRICE, PRICE, Decimal(1), Decimal(1000))
SHARES = (PRICE, PRICE, Decimal(100), Decimal(1000))
ZERO = (PRICE, PRICE, Decimal(0), Decimal(0))


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([ZERO], 1),
        ([(None, PRICE, Decimal(1), Decimal(1000))], None),
        ([ZERO, (None, PRICE, Decimal(1), Decimal(1000))], None),
        ([HANDS, SHARES], None),
        ([HANDS] * 19 + [SHARES], None),
        ([HANDS] * 19 + [(PRICE, PRICE, Decimal(1), Decimal(1020))], 100),
        ([HANDS] * 18 + [SHARES], None),
        ([(PRICE, Decimal(1000), Decimal(1), Decimal(1000))], None),
        (
            [
                (PRICE, PRICE, Decimal(1), Decimal("9.9")),
                (PRICE, PRICE, Decimal(1), Decimal("10.1")),
            ],
            1,
        ),
    ],
    ids=[
        "零量",
        "缺最低价",
        "零量加缺价正量",
        "混杂",
        "少数异单位",
        "恰好百分之五",
        "超过百分之五",
        "双候选",
        "容差两端",
    ],
)
def test_share_factor(
    rows: list[tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]],
    expected: int | None,
) -> None:
    from app.marketdata.minute_units import share_factor

    assert share_factor(iter(rows)) == expected


def test_pick_factor() -> None:
    from app.marketdata.minute_units import pick_factor

    assert pick_factor(0, {1: 0, 100: 0}, positive=1) is None
    assert pick_factor(20, {1: 0, 100: 19}, positive=20) == 100
    assert pick_factor(20, {1: 1, 100: 19}, positive=20) is None
    assert pick_factor(20, {1: 19, 100: 19}, positive=20) is None
    assert pick_factor(20, {1: 18, 100: 18}, positive=20) is None


@pytest.mark.parametrize(("positive", "expected"), [(0, 1), (3, None)])
def test_pick_factor_with_no_checkable_rows(positive: int, expected: int | None) -> None:
    from app.marketdata.minute_units import pick_factor

    assert pick_factor(0, {}, positive=positive) == expected


def test_volume_ratio_with_pending_history() -> None:
    history = [Decimal(2400), Decimal(2400), None, Decimal(2400), Decimal(2400)]
    assert t_view.volume_ratio(Decimal(300), 30, history) == (None, "单位待核")


def test_volume_ratio_unchanged_when_all_volumes_use_the_same_factor() -> None:
    assert t_view.volume_ratio(Decimal(3), 30, [Decimal(24)] * 5) == ("1.00", None)
    assert t_view.volume_ratio(Decimal(300), 30, [Decimal(2400)] * 5) == ("1.00", None)


def test_inconsistent_amount_cannot_dominate_day() -> None:
    from app.marketdata.minute_units import share_factor

    huge = Decimal("9999999999999999.9999")
    consistent = _build_from_source(1, huge, huge, t_view.Thresholds(PRICE, PRICE, True))
    assert consistent.vwap == "1.00"
    assert consistent.volume_ratio_threshold is None
    assert consistent.dev_pct_threshold is None
    assert consistent.data_status is DataStatus.PARTIAL
    assert any("量比待核" in gap.message for gap in consistent.gaps)
    assert share_factor([SHARES, (PRICE, PRICE, Decimal(0), PRICE)]) is None
    assert share_factor([SHARES, (PRICE, PRICE, -PRICE, -PRICE)]) is None
    assert share_factor([SHARES] * 19 + [(huge, huge, huge, Decimal("0.0001"))]) is None
