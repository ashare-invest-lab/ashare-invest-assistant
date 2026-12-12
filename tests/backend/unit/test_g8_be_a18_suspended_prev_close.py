"""停牌前收契约，复用隔离测试 PG 上回滚的虚构行情夹具。"""

from __future__ import annotations

import datetime as dt

import pytest
from app.db.tables.market import securities
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit.test_rt03_adj01_quotes_pg import (
    DAY,
    ETF,
    NULL_QUOTE_FIELDS,
    PREVIOUS,
    WATCH,
    World,
    business_config,
    world,
)
from tests.backend.unit.test_slice1_dailyuse import at

__all__ = ["business_config", "world"]

PREVIOUS_CLOSE = at(PREVIOUS, "15:00").isoformat()
SUSPENSION_GAP = {"key": "quotes", "reason": "suspended", "message": f"{DAY} 停牌"}


def test_suspended_uses_previous_close_even_with_fresh_snapshot(world: World) -> None:
    """丢失前收、优先采用快照、用错时间或状态、带出涨跌量额或改动停牌缺口均会失败。"""
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 21)
    world.daily(WATCH, DAY, at(DAY, "09:40"), None, pre_close=21, suspended=True)
    tick = at(DAY, "09:59:50")
    world.snapshot(WATCH, tick, tick, 14)

    item = world.quote()

    assert item["price"] == "21.0000"
    assert item["t"] == item["data_as_of"] == PREVIOUS_CLOSE
    assert item["data_status"] == "stale"
    assert item["change_pct"] is None
    assert item["volume"] is None
    assert item["amount"] is None
    assert item["gaps"] == [SUSPENSION_GAP]


def test_suspended_without_previous_close_remains_unavailable(world: World) -> None:
    """把停牌当日的昨收字段或时间填进行情，或改动不可用状态和唯一缺口，都会失败。"""
    world.daily(WATCH, DAY, at(DAY, "09:40"), None, pre_close=21, suspended=True)

    item = world.quote()

    assert all(item[field] is None for field in NULL_QUOTE_FIELDS)
    assert item["data_status"] == "unavailable"
    assert item["gaps"] == [SUSPENSION_GAP]


@pytest.mark.parametrize("source", ["daily", "snapshot"])
def test_trading_quote_keeps_original_fields(world: World, source: str) -> None:
    """把正常行情标成停牌，或改变日线和实时快照的价格、时间、状态、涨跌量额均会失败。"""
    if source == "daily":
        world.now = at(DAY, "17:10")
        world.daily(WATCH, DAY, world.now, 4, pre_close=3)
        price, change_pct, stamp = "4.0000", "33.3333", at(DAY, "15:00")
        volume = "20.0000"
    else:
        stamp = at(DAY, "09:59:50")
        world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 21)
        world.snapshot(WATCH, stamp, stamp, 14)
        price, change_pct, volume = "14.0000", "1", "20"

    item = world.quote()

    assert item["price"] == price
    assert item["change_pct"] == change_pct
    assert (item["volume"], item["amount"]) == (volume, "200.0000")
    assert item["t"] == item["data_as_of"] == stamp.isoformat()
    assert item["data_status"] == "fresh"
    assert item["gaps"] == []


def test_suspended_etf_keeps_three_price_decimals(world: World) -> None:
    """停牌 ETF 缺价、沿用四位小数或移除尾零都会失败。"""
    world.conn.execute(
        pg_insert(securities)
        .values(
            code=ETF,
            type="etf",
            name=f"虚构 {ETF}",
            exchange="SH",
            listing_status="listed",
        )
        .on_conflict_do_nothing()
    )
    world.daily(ETF, PREVIOUS, at(PREVIOUS, "17:10"), "4.0197")
    world.daily(ETF, DAY, at(DAY, "09:40"), None, suspended=True)

    assert world.quote(ETF)["price"] == "4.020"


def test_consecutive_suspensions_skip_prior_suspended_bar(world: World) -> None:
    """误用带价的前一日停牌行、丢失更早有效收盘或返回错误交易日都会失败。"""
    earlier = PREVIOUS - dt.timedelta(days=1)
    world.daily(WATCH, earlier, at(earlier, "17:10"), 20)
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 99, suspended=True)
    world.daily(WATCH, DAY, at(DAY, "09:40"), None, suspended=True)

    item = world.quote()

    assert item["price"] == "20.0000"
    assert item["t"] == item["data_as_of"] == at(earlier, "15:00").isoformat()


@pytest.mark.parametrize("path", ["/terminal", "/today"])
def test_aggregate_includes_suspended_watchlist_quote(world: World, path: str) -> None:
    """聚合抛错、丢掉自选行情行或把停牌日当成前收日期都会失败。"""
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 21)
    world.daily(WATCH, DAY, at(DAY, "09:40"), None, suspended=True)

    if path == "/terminal":
        (row,) = world.get(path, scope="watchlist")["rows"]
    else:
        (row,) = world.get(path)["focus"]["items"]

    assert row["security_code"] == WATCH
    assert row["quote"] is not None
    assert dt.datetime.fromisoformat(row["quote"]["t"]) == at(PREVIOUS, "15:00")
