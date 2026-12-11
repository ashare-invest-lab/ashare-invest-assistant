"""t_view.history_volumes 换到另一个交易日时，清掉模块级 ``_HISTORY`` 里别的交易日的条目。

独立直测：自己摆好缓存、用空日历的假连接，不靠同进程里别的测试先查过另一天
（CI-EFF-C3-COV-SWAP-1211）。证券代码只用虚构的 999991、999992。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from types import SimpleNamespace

import pytest
from app.aggregates import t_view
from app.aggregates.t_view import History, history_volumes

LICENCE = uuid.UUID(int=71)
DAY = date(2026, 11, 25)
EARLIER_DAY = date(2026, 11, 24)
NOW = datetime(2026, 11, 25, 17, 20, tzinfo=t_view.BEIJING)
EMPTY = History(())


def test_history_cache_drops_other_days_before_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = (LICENCE, "999991.SH", EARLIER_DAY)
    neighbour = (LICENCE, "999992.SH", DAY)
    monkeypatch.setattr(t_view, "_HISTORY", {stale: (NOW, EMPTY), neighbour: (NOW, EMPTY)})
    # 空日历：函数在淘汰缓存之后才读库，这里读不到任何交易日。
    conn = SimpleNamespace(scalar=lambda _statement: None)

    got = history_volumes(conn, "999991.SH", DAY, NOW, licence=LICENCE)

    assert got == EMPTY
    assert stale not in t_view._HISTORY
    assert neighbour in t_view._HISTORY
