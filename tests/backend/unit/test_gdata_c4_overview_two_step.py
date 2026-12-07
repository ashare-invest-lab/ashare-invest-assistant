"""Offline checks for the daily-bar fallback statement over fictional rows."""

# ruff: noqa: S101
import datetime as dt
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from sqlalchemy import Connection, Select
from sqlalchemy.dialects.postgresql.base import PGDialect

from app.aggregates.market_overview import _daily_rows, _latest_intraday

DAY = dt.date(2026, 11, 13)
LATEST_FINAL = dt.date(2026, 11, 11)
AS_OF = dt.datetime(2026, 11, 13, 2, tzinfo=dt.UTC)
CODES = ("TEST-A", "TEST-B", "TEST-C")
LICENCE_ID = UUID(int=4)


def pg_sql(statement: Select[tuple[object, ...]]) -> str:
    dialect = PGDialect()  # type: ignore[no-untyped-call]
    compiled = statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).replace("market.daily_bars.", "").split())


def bar(code: str, trade_day: dt.date, fetched: dt.datetime) -> SimpleNamespace:
    return SimpleNamespace(_mapping={"code": code, "trade_date": trade_day, "fetched_at": fetched})


def test_fallback_selects_and_reads_latest_final_day_in_one_statement() -> None:
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False, index_codes=(CODES[-1],))
    conn.execute.assert_called_once()

    sql = pg_sql(conn.execute.call_args.args[0])
    body, ordering = sql.rsplit(" ORDER BY ", 1)
    assert "trade_date IN (SELECT max(trade_date)" in body
    outer, subquery = body.split("trade_date IN (", 1)
    assert outer.startswith("SELECT code, trade_date, ")
    assert subquery.startswith("SELECT max(trade_date)")
    assert f"trade_date < '{DAY}'" in subquery
    assert "trade_date <" not in outer
    assert ordering == "code, trade_date DESC, fetched_at DESC"

    for query in (outer, subquery):
        assert "FROM market.daily_bars WHERE" in query
        assert "code IN ('TEST-A', 'TEST-B', 'TEST-C')" in query
        assert "adj_type = 'none'" in query
        assert "source = 'mairui'" in query
        assert f"source_licence_id = '{LICENCE_ID}'" in query
        assert "is_suspended IS false" in query
        assert "close IS NOT NULL" in query.split(" AND ")
        assert "(pre_close IS NOT NULL OR (code NOT IN ('TEST-C')) AND volume > 0)" in query
        assert f"fetched_at <= '{AS_OF}'" in query
        assert (
            "fetched_at >= timezone('Asia/Shanghai', "
            "CAST(trade_date AS TIMESTAMP WITHOUT TIME ZONE) + make_interval(secs=>61800.0))"
        ) in query


def test_fallback_filters_invisible_rows_before_deduplication() -> None:
    cutoff = dt.datetime.combine(LATEST_FINAL, dt.time(9, 10), dt.UTC)
    newest = bar("TEST-A", LATEST_FINAL, AS_OF)
    at_cutoff = bar("TEST-B", LATEST_FINAL, cutoff)
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = [
        bar("TEST-A", LATEST_FINAL, AS_OF + dt.timedelta(seconds=1)),
        newest,
        bar("TEST-A", LATEST_FINAL, AS_OF),
        bar("TEST-A", LATEST_FINAL, cutoff),
        at_cutoff,
        bar("TEST-C", LATEST_FINAL, cutoff - dt.timedelta(seconds=1)),
    ]

    chosen = _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False)

    assert chosen == [newest, at_cutoff]
    assert chosen[0] is newest


def test_fallback_filters_to_latest_final_day_when_connection_returns_whole_table() -> None:
    earlier = LATEST_FINAL - dt.timedelta(days=1)
    later = LATEST_FINAL + dt.timedelta(days=1)
    newest = bar("TEST-B", LATEST_FINAL, dt.datetime.combine(LATEST_FINAL, dt.time(9, 10), dt.UTC))
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = [
        bar("TEST-A", later, dt.datetime.combine(later, dt.time(9, 9), dt.UTC)),
        bar("TEST-A", earlier, dt.datetime.combine(earlier, dt.time(9, 10), dt.UTC)),
        newest,
    ]

    assert _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False) == [newest]


def test_empty_pool_does_not_execute() -> None:
    conn = Mock(spec=Connection)
    assert _daily_rows(conn, (), LICENCE_ID, DAY, AS_OF, exact_day=False) == []
    conn.execute.assert_not_called()


def test_empty_pool_does_not_execute_latest_intraday() -> None:
    conn = Mock(spec=Connection)
    assert _latest_intraday(conn, (), LICENCE_ID, DAY, AS_OF) == []
    conn.execute.assert_not_called()


def test_fallback_without_any_row_returns_empty() -> None:
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    assert _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False) == []
    conn.execute.assert_called_once()
