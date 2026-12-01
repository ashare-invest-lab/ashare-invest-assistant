"""G-DATA-AUTO-GAPFILL §ADMIN-t788：11-13 早于快照、终端可读的未接线夹具。

仿现网 2026-11-13 那 5 份（采集约北京 15:06，对应约 00:06 MST），用 00:07 MST
钉死取数时间，早于策略快照 02:10 MST（北京 17:10，`FINAL_AFTER`）。

本模块不是可收集用例：不含 test_ 前缀、不含 pytest.mark / skip / xfail。
待总管理员核对「终端可读」与 `quotes_read._daily_closes`（现用 17:10 门槛）
的出入后，再把底部草稿接到独立测试文件。不得把这 5 份送进真实补采。
只用虚构代码 999991–999995.SH。
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

# 2026-11-13 已入冬令时，固定 MST（UTC−7），避免 Denver 夏令时歧义。
MST = dt.timezone(dt.timedelta(hours=-7), "MST")
BEIJING = ZoneInfo("Asia/Shanghai")

TRADE_DATE = dt.date(2026, 11, 13)
FETCHED_AT_MST = dt.datetime(2026, 11, 13, 0, 7, tzinfo=MST)
SNAPSHOT_AT_MST = dt.datetime(2026, 11, 13, 2, 10, tzinfo=MST)
# 对照：00:07 MST == 15:07 北京；02:10 MST == 17:10 北京。
FETCHED_AT = FETCHED_AT_MST.astimezone(BEIJING)
SNAPSHOT_AT = SNAPSHOT_AT_MST.astimezone(BEIJING)

# 5 份对应现网差额；前 4 个与本仓库其它虚构夹具号段一致，第 5 个为 999995.SH。
CODES = (
    "999991.SH",
    "999992.SH",
    "999993.SH",
    "999994.SH",
    "999995.SH",
)


def t788_sample_rows() -> tuple[dict[str, Any], ...]:
    """返回 5 条虚构日线行：有完整 OHLC、未停牌、不复权、取数早于快照。"""
    px = Decimal("10.0000")
    rows = []
    for code in CODES:
        rows.append(
            {
                "code": code,
                "trade_date": TRADE_DATE,
                "adj_type": "none",
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "pre_close": px,
                "volume": Decimal("10000"),
                "amount": Decimal("100000.0000"),
                "is_suspended": False,
                "source": "mairui",
                "fetched_at": FETCHED_AT,
            }
        )
    return tuple(rows)


def assert_fetched_before_snapshot() -> None:
    """夹具自检：取数时间早于快照，不必等产品接线。"""
    assert FETCHED_AT_MST < SNAPSHOT_AT_MST
    assert FETCHED_AT.astimezone(BEIJING).date() == TRADE_DATE
    lower = dt.datetime.combine(TRADE_DATE, dt.time(15, 0), tzinfo=BEIJING)
    fetched_beijing = FETCHED_AT.astimezone(BEIJING)
    assert fetched_beijing >= lower, "取数时间须不早于交易日北京时间 15:00"
    assert fetched_beijing < SNAPSHOT_AT.astimezone(BEIJING)
    assert SNAPSHOT_AT.timetz().hour == 17 and SNAPSHOT_AT.timetz().minute == 10
    assert all(row["fetched_at"] < SNAPSHOT_AT for row in t788_sample_rows())


def draft_assert_terminal_readable_counts_present(
    closes: dict[str, Any],
) -> None:
    """待定断言①：按终端可读口径，这 5 份算「有」。

    候选接线位置（函数，不写行号）：
    - `app.marketdata.quotes_read._daily_closes`（t788 原话口径）
    - 若核对后改走其它终端读入口，再改到实际被终端调用的函数

    待核对：运维 19:53 指出 main 的 `is_final_daily_bar` /
    `final_daily_bar_clause`（`FINAL_AFTER` = 北京 17:10）会把 15:06/00:07 MST
    判为未定稿，与「_daily_closes 能读到」有出入。未接线，避免把未裁定口径写成绿例。
    """
    for code in CODES:
        assert code in closes, f"{code} 应按终端可读口径计为有"
        row = closes[code]
        trade_date = row["trade_date"] if isinstance(row, dict) else getattr(row, "trade_date", None)
        fetched_at = row["fetched_at"] if isinstance(row, dict) else getattr(row, "fetched_at", None)
        assert trade_date == TRADE_DATE, f"{code} 必须是当日行，不能用更早收盘冒充「有」"
        assert fetched_at is not None and fetched_at < SNAPSHOT_AT, (
            f"{code} 取数时间须早于快照 02:10 MST"
        )


def draft_assert_auto_gapfill_does_not_enqueue(
    queued_pairs: set[tuple[str, dt.date]],
) -> None:
    """草稿断言②：自动补拉不得把这 5 份入队（t788 已裁定，不需再裁是否重拉）。

    候选接线位置（函数，不写行号）：
    - `app.ingest.daily_bars_consumer.enqueue_listed_gaps`（现有 listed 回补入队）
    - N1 自动查缺入队一旦落地，以其实际入口为准（同一 5 份不得出现在 outbox）
    """
    forbidden = {(code, TRADE_DATE) for code in CODES}
    overlap = queued_pairs & forbidden
    assert not overlap, f"t788 样例不得进入自动补拉：{sorted(overlap)}"
