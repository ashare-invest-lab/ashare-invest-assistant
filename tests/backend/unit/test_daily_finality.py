"""Daily finality checks using fictional dates and read-only isolated PostgreSQL."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from app.aggregates import market_overview
from app.db.tables.market import daily_bars
from app.marketdata import daily_finality, daily_snapshot, quotes_read
from sqlalchemy import Date, DateTime, create_engine, literal, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BinaryExpression

TRADE_DATE = dt.date(2026, 1, 5)
BEIJING = ZoneInfo("Asia/Shanghai")
BEFORE_FINAL = dt.datetime(2026, 1, 5, 17, 9, 59, 999999, tzinfo=BEIJING)
AT_FINAL = dt.datetime(2026, 1, 5, 17, 10, tzinfo=BEIJING)
NEXT_DAY = dt.datetime(2026, 1, 6, 10, tzinfo=BEIJING)
AT_FINAL_UTC = dt.datetime(2026, 1, 5, 9, 10, tzinfo=dt.UTC)


def test_is_final_boundary_1710_inclusive() -> None:
    assert daily_finality.final_at(TRADE_DATE) == AT_FINAL
    assert daily_finality.final_at(TRADE_DATE).tzinfo == BEIJING
    assert not daily_finality.is_final_daily_bar(TRADE_DATE, BEFORE_FINAL)
    assert daily_finality.is_final_daily_bar(TRADE_DATE, AT_FINAL)


def test_is_final_uses_row_trade_date_not_run_date() -> None:
    assert daily_finality.is_final_daily_bar(TRADE_DATE, NEXT_DAY)


def test_is_final_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        daily_finality.is_final_daily_bar(TRADE_DATE, AT_FINAL.replace(tzinfo=None))


def test_is_final_compares_instants_across_utc() -> None:
    assert daily_finality.is_final_daily_bar(TRADE_DATE, AT_FINAL_UTC)


def test_final_after_reexports_share_one_object() -> None:
    assert daily_snapshot.FINAL_AFTER is daily_finality.FINAL_AFTER
    assert market_overview.FINAL_AFTER is daily_finality.FINAL_AFTER


def test_final_clause_has_same_sql_shape_as_daily_closes() -> None:
    conn = Mock()
    conn.execute.return_value.all.return_value = []
    quotes_read._daily_closes(conn, ("fictional",), uuid.UUID(int=0), AT_FINAL)
    (query,) = conn.execute.call_args.args
    cols = daily_bars.c
    (close_clause,) = (
        clause
        for clause in query.whereclause.get_children()
        if isinstance(clause, BinaryExpression)
        and clause.operator is operators.ge
        and clause.left.compare(cols.fetched_at)
    )

    dialect = postgresql.dialect()
    close_sql = close_clause.compile(dialect=dialect)
    final_sql = daily_finality.final_daily_bar_clause(
        cols.trade_date, cols.fetched_at
    ).compile(dialect=dialect)
    assert str(final_sql) == str(close_sql)
    assert close_sql.params == {
        "trade_date_1": dt.time(17, 10),
        "param_1": "Asia/Shanghai",
    }
    assert final_sql.params == close_sql.params


def test_final_clause_matches_python_on_real_pg() -> None:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    try:
        url = make_url(dsn).set(drivername="postgresql+psycopg")
    except ArgumentError:
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG", pytrace=False)
        with conn:
            trade_date = literal(TRADE_DATE, type_=Date())
            for fetched_at in (BEFORE_FINAL, AT_FINAL, NEXT_DAY, AT_FINAL_UTC):
                fetched = literal(fetched_at, type_=DateTime(timezone=True))
                clause = daily_finality.final_daily_bar_clause(trade_date, fetched)
                assert conn.scalar(select(clause)) is daily_finality.is_final_daily_bar(
                    TRADE_DATE, fetched_at
                )
    finally:
        engine.dispose()
