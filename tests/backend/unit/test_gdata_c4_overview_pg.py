"""Market overview reads against a fresh, isolated PostgreSQL database per test."""

# ruff: noqa: S101
import datetime as dt
import os
from argparse import Namespace
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Connection, create_engine, event, insert, text
from sqlalchemy.engine import ExecutionContext, Row, RowMapping, make_url

from app.aggregates.market_overview import _daily_rows
from app.db.tables.market import daily_bars

BEIJING = ZoneInfo("Asia/Shanghai")
NOV_11 = dt.date(2026, 11, 11)
NOV_12 = dt.date(2026, 11, 12)
DAY = dt.date(2026, 11, 13)
AS_OF = dt.datetime.combine(DAY, dt.time(10), BEIJING)
LICENCE_A, LICENCE_B = UUID(int=1), UUID(int=2)
CODE_A, CODE_B, CODE_C = "TEST-A", "TEST-B", "TEST-C"


@pytest.fixture
def pg() -> Iterator[Connection]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    url = make_url(preset)
    # The hosted CI job provisions its own loopback service on port 5432.
    endpoint = (url.port, url.database)
    ci_service = os.environ.get("GITHUB_ACTIONS") == "true" and endpoint == (5432, "o67_aia_test")
    if (
        url.host != "127.0.0.1"
        or url.username != "aia"
        or url.query
        or (url.port != 55432 and not ci_service)
    ):
        pytest.fail("G-DATA-C4 需要隔离的回环 PostgreSQL 测试服务")

    name = "gdata_c4_" + uuid4().hex
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
        {"hostaddr": "127.0.0.1"}
    )
    engine = create_engine(test_url)
    with psycopg.connect(admin_url, hostaddr="127.0.0.1", autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migration_url = test_url.render_as_string(hide_password=False)
            config = Config(cmd_opts=Namespace(x=[f"url={migration_url}"]))
            config.set_main_option(
                "script_location",
                str(Path(__file__).resolve().parents[3] / "src" / "backend" / "migrations"),
            )
            command.upgrade(config, "head")
            with engine.begin() as conn:
                yield conn
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def at(day: dt.date, hour: int = 17, minute: int = 11, second: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute, second), BEIJING)


def seed(
    pg: Connection,
    code: str,
    day: dt.date,
    fetched_at: dt.datetime | None = None,
    *,
    licence: UUID = LICENCE_A,
    suspended: bool = False,
    close: int | None = 12,
    pre_close: int | None = 11,
) -> None:
    # Direct INSERT is only for fictional fixtures in the isolated temporary database.
    pg.execute(
        insert(daily_bars).values(
            code=code,
            trade_date=day,
            adj_type="none",
            source="mairui",
            source_licence_id=licence,
            fetched_at=fetched_at if fetched_at is not None else at(day),
            is_suspended=suspended,
            close=close,
            pre_close=pre_close,
        )
    )


def read(
    pg: Connection,
    codes: tuple[str, ...] = (CODE_A, CODE_B),
    *,
    day: dt.date = DAY,
    as_of: dt.datetime = AS_OF,
    exact_day: bool = False,
) -> list[RowMapping]:
    return [
        cast(Row[tuple[object, ...]], row)._mapping
        for row in _daily_rows(pg, codes, LICENCE_A, day, as_of, exact_day=exact_day)
    ]


def code_dates(rows: list[RowMapping]) -> list[tuple[object, object]]:
    return [(row["code"], row["trade_date"]) for row in rows]


@dataclass
class DailyQuery:
    statement: str
    params: Mapping[str, object]
    rowcount: int = -1


@pytest.fixture
def queries(pg: Connection) -> Iterator[list[DailyQuery]]:
    observed: list[DailyQuery] = []

    def before(
        conn: Connection,
        cursor: psycopg.Cursor[object],
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        if statement.startswith("SELECT") and "FROM market.daily_bars" in statement:
            observed.append(
                DailyQuery(
                    " ".join(statement.replace("market.daily_bars.", "").split()),
                    cast(Mapping[str, object], parameters),
                )
            )

    def after(
        conn: Connection,
        cursor: psycopg.Cursor[object],
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        if statement.startswith("SELECT") and "FROM market.daily_bars" in statement:
            observed[-1].rowcount = cursor.rowcount

    event.listen(pg, "before_cursor_execute", before)
    event.listen(pg, "after_cursor_execute", after)
    try:
        yield observed
    finally:
        event.remove(pg, "before_cursor_execute", before)
        event.remove(pg, "after_cursor_execute", after)


def test_fallback_skips_a_day_with_only_nonfinal_bars(pg: Connection) -> None:
    seed(pg, CODE_A, NOV_12, at(NOV_12, 17, 9))
    seed(pg, CODE_A, NOV_11)

    assert code_dates(read(pg)) == [(CODE_A, NOV_11)]


def test_fallback_isolates_licences(pg: Connection) -> None:
    seed(pg, CODE_A, NOV_11)
    seed(pg, CODE_A, NOV_12, licence=LICENCE_B)
    seed(pg, CODE_B, NOV_11, licence=LICENCE_B)

    rows = read(pg)

    assert code_dates(rows) == [(CODE_A, NOV_11)]
    assert rows[0]["source_licence_id"] == LICENCE_A


def test_fallback_only_uses_rows_visible_as_of(pg: Connection) -> None:
    as_of = at(NOV_12, 17, 10)
    seed(pg, CODE_A, NOV_11, as_of)
    seed(pg, CODE_B, NOV_11, as_of + dt.timedelta(seconds=1))
    seed(pg, CODE_A, NOV_12, as_of + dt.timedelta(seconds=1))

    rows = read(pg, as_of=as_of)

    assert code_dates(rows) == [(CODE_A, NOV_11)]
    assert rows[0]["fetched_at"] == as_of


def test_fallback_includes_171000_and_excludes_170959_beijing(pg: Connection) -> None:
    boundary = at(NOV_11, 17, 10)
    seed(pg, CODE_A, NOV_11, boundary)
    seed(pg, CODE_B, NOV_11, at(NOV_11, 17, 9, 59))
    seed(pg, CODE_A, NOV_12, at(NOV_12, 17, 9, 59))

    rows = read(pg)

    assert code_dates(rows) == [(CODE_A, NOV_11)]
    assert rows[0]["fetched_at"] == boundary


def test_fallback_does_not_fetch_earlier_bars_for_other_pool_members(
    pg: Connection, queries: list[DailyQuery]
) -> None:
    seed(pg, CODE_A, NOV_12)
    seed(pg, CODE_B, NOV_11)

    assert code_dates(read(pg)) == [(CODE_A, NOV_12)]
    assert queries[-1].rowcount == 1


def test_empty_pool_does_not_query_daily_bars(pg: Connection, queries: list[DailyQuery]) -> None:
    seed(pg, CODE_A, NOV_12)

    assert read(pg, ()) == []
    assert queries == []


def test_fallback_returns_empty_when_no_bars_are_final(pg: Connection) -> None:
    seed(pg, CODE_A, NOV_11, at(NOV_11, 17, 9, 59))

    assert read(pg) == []


def test_fallback_deduplicates_to_the_latest_fetch(pg: Connection) -> None:
    # The production PK prevents same-code/day duplicates. Remove it only in this disposable
    # fixture database so the reader can be exercised against two versions of the same bar.
    pg.execute(text("ALTER TABLE market.daily_bars DROP CONSTRAINT pk_daily_bars"))
    newest = at(NOV_12, 17, 20)
    seed(pg, CODE_A, NOV_12, at(NOV_12, 17, 10), close=12)
    seed(pg, CODE_A, NOV_12, newest, close=14)

    rows = read(pg)

    assert code_dates(rows) == [(CODE_A, NOV_12)]
    assert rows[0]["fetched_at"] == newest
    assert rows[0]["close"] == Decimal(14)


@pytest.mark.parametrize(
    ("suspended", "close", "pre_close"),
    [(True, 12, 11), (False, None, 11), (False, 12, None)],
    ids=["suspended", "missing-close", "missing-pre-close"],
)
def test_invalid_bar_cannot_qualify_a_day_or_be_returned(
    pg: Connection, suspended: bool, close: int | None, pre_close: int | None
) -> None:
    seed(pg, CODE_A, NOV_11)
    seed(pg, CODE_B, NOV_11, suspended=suspended, close=close, pre_close=pre_close)
    seed(pg, CODE_B, NOV_12, suspended=suspended, close=close, pre_close=pre_close)

    assert code_dates(read(pg)) == [(CODE_A, NOV_11)]


def test_exact_day_requires_equality_final_cutoff_and_visibility(pg: Connection) -> None:
    as_of = at(NOV_12, 17, 10)
    seed(pg, CODE_B, NOV_11, as_of)
    seed(pg, CODE_A, NOV_12, as_of)
    seed(pg, CODE_B, NOV_12, at(NOV_12, 17, 9, 59))
    seed(pg, CODE_C, NOV_12, at(NOV_12, 17, 10, 1))

    rows = read(pg, (CODE_A, CODE_B, CODE_C), day=NOV_12, as_of=as_of, exact_day=True)

    assert code_dates(rows) == [(CODE_A, NOV_12)]
    assert rows[0]["fetched_at"] == as_of


def test_fallback_uses_one_limit_one_probe_and_one_bounded_day_query(
    pg: Connection, queries: list[DailyQuery]
) -> None:
    seed(pg, CODE_A, NOV_12)
    seed(pg, CODE_B, NOV_12)
    seed(pg, CODE_C, NOV_12)
    for days_back in range(1, 8):
        seed(pg, CODE_A, NOV_12 - dt.timedelta(days=days_back))

    assert code_dates(read(pg)) == [(CODE_A, NOV_12), (CODE_B, NOV_12)]
    assert len(queries) == 2
    probe, fetch = queries
    assert "trade_date < %(trade_date_1)s" in probe.statement
    assert probe.params["trade_date_1"] == DAY
    assert "LIMIT %(param_1)s" in probe.statement
    assert probe.params["param_1"] == probe.rowcount == 1
    assert "trade_date = %(trade_date_1)s" in fetch.statement
    assert fetch.params["trade_date_1"] == NOV_12
    assert "trade_date <" not in fetch.statement
    assert fetch.rowcount == 2  # Exactly the two same-day rows inside the pool.
