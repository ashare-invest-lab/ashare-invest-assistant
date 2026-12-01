"""钉住 t_view 的 VWAP/偏离：分钟量存的是手，算均价前必须换成股。

当前实现（app/aggregates/t_view.py::build 的 vwap_exact = amt / vol）
把库里按“手”存的 volume 当“股”除，10 手、12000 元得到 1200 元、
末价 12 的偏离 -99%。为保持 CI 绿，用 strict xfail 钉红；持笔人修复后
会 XPASS 提醒删掉 xfail。
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from app.aggregates import t_view
from app.schemas.enums import SecurityType

BEIJING = dt.timezone(dt.timedelta(hours=8))
DAY = dt.date(2026, 11, 12)


def at(hour: int, minute: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(hour, minute), BEIJING)


@pytest.mark.xfail(
    strict=True,
    reason="t_view vwap uses stored lots without x100; owner fix in G-FIX-MIN-UNIT",
)
@pytest.mark.parametrize(
    ("lots", "amount", "close", "vwap", "dev"),
    [
        (1, 1000, 10, "10.00", "0.0000"),
        (10, 12000, 12, "12.00", "0.0000"),
    ],
)
def test_tview_vwap_and_deviation_use_shares(
    lots: int, amount: int, close: int, vwap: str, dev: str
) -> None:
    bars = [
        t_view.Bar(
            ts=at(9, 31),
            close=Decimal(close),
            volume=Decimal(lots),
            amount=Decimal(amount),
        )
    ]
    view = t_view.build(
        code="999991.SZ",
        security_type=SecurityType.STOCK,
        base_qty=Decimal("100"),
        sold_today=Decimal("0"),
        holding_sellable=None,
        bars=bars,
        history=[Decimal("10")] * 5,
        now=at(10, 0),
        trading_day=True,
        scheduled=False,
        interval_s=60,
        thresholds=None,
    )
    assert view.vwap == vwap
    assert view.dev_pct == dev
