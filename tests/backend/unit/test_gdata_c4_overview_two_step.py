"""Offline daily-bar fallback queries over fictional rows."""

# ruff: noqa: S101
import datetime as dt
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import Connection, Select
from sqlalchemy.dialects.postgresql.base import PGDialect

from app.aggregates.market_overview import _daily_rows

DAY = dt.date(2026, 11, 13)
LATEST_FINAL = dt.date(2026, 11, 11)
AS_OF = dt.datetime(2026, 11, 13, 2, tzinfo=dt.UTC)
CODES = ("TEST-A", "TEST-B", "TEST-C")
LICENCE_ID = UUID(int=4)


def pg_sql(statement: Select[tuple[object, ...]]) -> str:
    dialect = PGDialect()  # type: ignore[no-untyped-call]
    compiled = statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).replace("market.daily_bars.", "").split())


def probe(day: dt.date, fetched: dt.datetime) -> Mock:
    row = SimpleNamespace(_mapping={"trade_date": day, "fetched_at": fetched})
    return Mock(all=Mock(return_value=[row]))


FINAL_FETCH = dt.datetime(2026, 11, 11, 9, 10, tzinfo=dt.UTC)  # 11-11 17:10 北京


def test_fallback_probes_latest_final_day_then_reads_only_that_day() -> None:
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [
        probe(LATEST_FINAL, FINAL_FETCH),
        Mock(all=Mock(return_value=[])),
    ]
    _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False)
    probe_sql, rows_sql = (pg_sql(call.args[0]) for call in conn.execute.call_args_list)

    assert probe_sql.startswith("SELECT trade_date, fetched_at FROM")
    assert f"trade_date < '{DAY}'" in probe_sql
    assert probe_sql.endswith("ORDER BY trade_date DESC, fetched_at DESC LIMIT 1")
    for sql in (probe_sql, rows_sql):
        assert "code IN ('TEST-A', 'TEST-B', 'TEST-C')" in sql
        assert "adj_type = 'none'" in sql
        assert "source = 'mairui'" in sql
        assert f"source_licence_id = '{LICENCE_ID}'" in sql
        assert "is_suspended IS false" in sql
        assert "close IS NOT NULL" in sql.split(" AND ")
        assert "pre_close IS NOT NULL" in sql.split(" AND ")
        assert f"fetched_at <= '{AS_OF}'" in sql
    assert f"trade_date = '{LATEST_FINAL}'" in rows_sql
    assert "trade_date <" not in rows_sql
    assert f"fetched_at >= '{LATEST_FINAL} 17:10:00+08:00'" in rows_sql
    assert rows_sql.endswith("ORDER BY code, trade_date DESC, fetched_at DESC")


def test_fallback_skips_day_whose_latest_fetch_is_before_final_cutoff() -> None:
    # 11-12 最晚一次抓取只到 17:09 北京：当日无终值，游标前移到 11-12 再探
    nov12 = dt.date(2026, 11, 12)
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [
        probe(nov12, dt.datetime(2026, 11, 12, 9, 9, tzinfo=dt.UTC)),
        probe(LATEST_FINAL, FINAL_FETCH),
        Mock(all=Mock(return_value=[])),
    ]
    _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False)
    sqls = [pg_sql(call.args[0]) for call in conn.execute.call_args_list]
    assert f"trade_date < '{DAY}'" in sqls[0]
    assert f"trade_date < '{nov12}'" in sqls[1]
    assert f"trade_date = '{LATEST_FINAL}'" in sqls[2]


def test_fallback_reaches_final_day_after_twelve_nonfinal_days() -> None:
    conn = Mock(spec=Connection)
    days = [DAY - dt.timedelta(days=i) for i in range(1, 13)]
    final_day = days[-1] - dt.timedelta(days=1)
    fetched = dt.datetime.combine(final_day, dt.time(9, 10), dt.UTC)
    bar = SimpleNamespace(
        _mapping={"code": CODES[0], "trade_date": final_day, "fetched_at": fetched}
    )
    conn.execute.side_effect = [
        *(probe(d, dt.datetime.combine(d, dt.time(9, 9), dt.UTC)) for d in days),
        probe(final_day, fetched),
        Mock(all=Mock(return_value=[bar])),
    ]
    assert _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False) == [bar]
    sqls = [pg_sql(call.args[0]) for call in conn.execute.call_args_list]
    assert len(sqls) == 13 + 1
    for sql, cursor in zip(sqls[:-1], [DAY, *days], strict=True):
        assert f"trade_date < '{cursor}'" in sql
    assert f"trade_date = '{final_day}'" in sqls[-1]


@pytest.mark.parametrize("days_ahead", [0, 1], ids=["same-day", "future-day"])
def test_fallback_stops_when_a_probe_does_not_move_cursor(days_ahead: int) -> None:
    conn = Mock(spec=Connection)
    stalled_day = DAY - dt.timedelta(days=1)
    conn.execute.side_effect = [
        probe(stalled_day, dt.datetime.combine(stalled_day, dt.time(9), dt.UTC)),
        probe(stalled_day + dt.timedelta(days=days_ahead), AS_OF),
    ]
    assert _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False) == []
    assert conn.execute.call_count == 2


def test_fallback_filters_invisible_rows_before_deduplication() -> None:
    def bar(code: str, fetched: dt.datetime) -> SimpleNamespace:
        return SimpleNamespace(
            _mapping={"code": code, "trade_date": LATEST_FINAL, "fetched_at": fetched}
        )

    cutoff = dt.datetime(2026, 11, 11, 9, 10, tzinfo=dt.UTC)
    newest = bar("TEST-A", AS_OF)
    at_cutoff = bar("TEST-B", cutoff)
    rows = [
        bar("TEST-A", AS_OF + dt.timedelta(seconds=1)),
        newest,
        bar("TEST-A", AS_OF),
        bar("TEST-A", cutoff),
        at_cutoff,
        bar("TEST-C", cutoff - dt.timedelta(seconds=1)),
    ]
    conn = Mock(spec=Connection)
    conn.execute.side_effect = [
        probe(LATEST_FINAL, FINAL_FETCH),
        Mock(all=Mock(return_value=rows)),
    ]
    chosen = _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False)
    assert chosen == [newest, at_cutoff]
    assert chosen[0] is newest


def test_fallback_without_any_row_stops_after_one_probe() -> None:
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    assert _daily_rows(conn, CODES, LICENCE_ID, DAY, AS_OF, exact_day=False) == []
    conn.execute.assert_called_once()
