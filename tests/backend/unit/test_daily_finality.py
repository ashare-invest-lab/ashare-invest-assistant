"""BE-FIN-0：日线终值公共判定（G-ARCH-1710-READERS §3）。"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator
from importlib import import_module
from types import ModuleType
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import ColumnElement, create_engine, insert, select, tuple_
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine, make_url

from app.aggregates import market_overview
from app.db.tables.market import daily_bars
from app.marketdata import daily_snapshot

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2041, 5, 9)
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")


def at(day: dt.date, clock: dt.time, tz: dt.tzinfo = BEIJING) -> dt.datetime:
    return dt.datetime.combine(day, clock, tz)


@pytest.fixture(scope="module")
def daily_finality() -> ModuleType:
    # 基线未实现该模块时，仍可收集并执行 tracking 验收。
    return import_module("app.marketdata.daily_finality")


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    database_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL 验收")
    url = make_url(database_url).set(drivername="postgresql+psycopg")
    engine = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        yield engine
    finally:
        engine.dispose()


def test_is_final_boundary_1710_inclusive(daily_finality: ModuleType) -> None:
    assert daily_finality.is_final_daily_bar(DAY, at(DAY, dt.time(17, 9, 59, 999999))) is False
    assert daily_finality.is_final_daily_bar(DAY, at(DAY, dt.time(17, 10))) is True


def test_is_final_uses_row_trade_date_not_run_date(daily_finality: ModuleType) -> None:
    fetched = at(DAY + dt.timedelta(days=1), dt.time(10, 0))
    assert daily_finality.is_final_daily_bar(DAY, fetched) is True
    assert daily_finality.is_final_daily_bar(DAY + dt.timedelta(days=1), fetched) is False


def test_is_final_rejects_naive_datetime(daily_finality: ModuleType) -> None:
    with pytest.raises(ValueError):
        daily_finality.is_final_daily_bar(DAY, dt.datetime(2041, 5, 9, 17, 10))


def test_is_final_compares_instants_across_utc(daily_finality: ModuleType) -> None:
    assert daily_finality.is_final_daily_bar(DAY, at(DAY, dt.time(9, 10), dt.UTC)) is True
    assert (
        daily_finality.is_final_daily_bar(DAY, at(DAY, dt.time(9, 9, 59, 999999), dt.UTC)) is False
    )


def test_final_after_is_reexported_from_the_leaf_module(daily_finality: ModuleType) -> None:
    assert daily_snapshot.FINAL_AFTER is daily_finality.FINAL_AFTER
    assert market_overview.FINAL_AFTER is daily_finality.FINAL_AFTER
    assert dt.time(17, 10) == daily_finality.FINAL_AFTER
    assert daily_finality.BEIJING == BEIJING
    threshold = daily_finality.final_at(DAY)
    assert threshold.tzinfo == BEIJING
    assert threshold.date() == DAY
    assert threshold.time() == dt.time(17, 10)


def _compiled(expression: ColumnElement[bool]) -> str:
    return str(
        expression.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    )


def test_final_clause_is_isomorphic_to_quotes_read_1500_expression(
    daily_finality: ModuleType,
) -> None:
    trade_date, fetched_at = daily_bars.c.trade_date, daily_bars.c.fetched_at
    # 固定 quotes_read._daily_closes 的 15:00 基线表达式，供门槛迁移后继续比较。
    fifteen = fetched_at >= (trade_date + dt.time(15)).self_group().op("AT TIME ZONE")(
        "Asia/Shanghai"
    )
    actual = daily_finality.final_daily_bar_clause(trade_date, fetched_at)
    got, reference = _compiled(actual), _compiled(fifteen)
    assert got.count("'17:10:00'") == 1
    assert got.replace("'17:10:00'", "'15:00:00'") == reference


def test_final_clause_matches_python_on_real_pg(
    db_engine: Engine, daily_finality: ModuleType
) -> None:
    next_day = DAY + dt.timedelta(days=1)
    backfill = at(next_day, dt.time(10))
    samples = (
        (DAY, at(DAY, dt.time(17, 9, 59, 999999)), False),
        (DAY, at(DAY, dt.time(9, 10), dt.UTC), True),
        (DAY, backfill, True),
        (next_day, backfill, False),
    )
    expected = {
        (code, day): (fetched, is_final)
        for code, (day, fetched, is_final) in zip(CODES, samples, strict=True)
    }
    # 仅在隔离 PostgreSQL 事务中直插虚构夹具，结束后回滚。
    with db_engine.connect() as conn:
        transaction = conn.begin()
        try:
            for (code, day), (fetched, _) in expected.items():
                conn.execute(
                    insert(daily_bars).values(
                        code=code,
                        trade_date=day,
                        adj_type="none",
                        open=10,
                        high=11,
                        low=9,
                        close=10,
                        volume=100,
                        amount=1000,
                        source="fake",
                        is_suspended=False,
                        fetched_at=fetched,
                    )
                )
            clause = daily_finality.final_daily_bar_clause(
                daily_bars.c.trade_date, daily_bars.c.fetched_at
            )
            cols = daily_bars.c
            rows = conn.execute(
                select(cols.code, cols.trade_date, cols.fetched_at, clause.label("is_final"))
                .where(tuple_(cols.code, cols.trade_date).in_(list(expected)))
                .where(cols.adj_type == "none")
            ).all()
            assert len(rows) == len(expected)
            for row in rows:
                mapping = row._mapping
                day = mapping["trade_date"]
                fetched, is_final = expected[(mapping["code"], day)]
                assert mapping["fetched_at"] == fetched
                assert mapping["is_final"] is is_final
                assert mapping["is_final"] is daily_finality.is_final_daily_bar(
                    day, mapping["fetched_at"]
                )
        finally:
            transaction.rollback()
