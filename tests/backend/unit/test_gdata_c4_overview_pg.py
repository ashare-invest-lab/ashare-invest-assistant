"""Market overview reads against a fresh, isolated PostgreSQL database per test."""

# ruff: noqa: S101
import datetime as dt
import os
from argparse import Namespace
from collections.abc import Iterator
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
from sqlalchemy import Connection, Engine, create_engine, event, insert, text
from sqlalchemy.engine import URL, ExecutionContext, Row, RowMapping, make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from app.aggregates.market_overview import _daily_rows
from app.db.tables.market import daily_bars
from tests.backend.pg_drop_support import drop_database

BEIJING = ZoneInfo("Asia/Shanghai")
NOV_10 = dt.date(2026, 11, 10)
NOV_11 = dt.date(2026, 11, 11)
NOV_12 = dt.date(2026, 11, 12)
DAY = dt.date(2026, 11, 13)
AS_OF = dt.datetime.combine(DAY, dt.time(10), BEIJING)
LICENCE_A, LICENCE_B = UUID(int=1), UUID(int=2)
CODE_A, CODE_B, CODE_C = "999991.SH", "999992.SH", "999993.SH"


def _c4_database_url() -> URL:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL，无法验收 G-DATA-C4 隔离测试库", pytrace=False)

    port_text = os.environ.get("AIA_TEST_C4_PG_PORT")
    # RT-03 在 box 使用 55431，既有 55432 预检入口保持兼容。
    allowed_ports = {55431, 55432}
    if port_text is not None:
        # Bound the raw length before int() so padding cannot hide an oversized value.
        port_error = "AIA_TEST_C4_PG_PORT 必须是 1–65535 的 ASCII 端口号，最多 5 位"
        if not (port_text.isascii() and port_text.isdecimal() and len(port_text) <= 5):
            pytest.fail(port_error, pytrace=False)
        port = int(port_text)
        if not 1 <= port <= 65535:
            pytest.fail(port_error, pytrace=False)
        allowed_ports = {port}

    try:
        url = make_url(preset)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效，须指定隔离 PostgreSQL 测试库", pytrace=False)
    # The hosted CI job provisions its own loopback service on port 5432.
    endpoint = (url.port, url.database)
    ci_service = (
        port_text is None
        and os.environ.get("GITHUB_ACTIONS") == "true"
        and endpoint == (5432, "o67_aia_test")
    )
    if (
        url.get_backend_name() not in {"postgres", "postgresql"}
        or not url.database
        or url.host != "127.0.0.1"
        or url.username != "aia"
        or "?" in preset  # SQLAlchemy may discard an empty query string.
        or (url.port not in allowed_ports and not ci_service)
    ):
        pytest.fail("G-DATA-C4 需要隔离的回环 PostgreSQL 测试服务", pytrace=False)
    return url


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    url = _c4_database_url()
    name = "gdata_c4_" + uuid4().hex
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
        {"hostaddr": "127.0.0.1", "connect_timeout": "3"}
    )
    try:
        admin = psycopg.connect(
            admin_url, hostaddr="127.0.0.1", connect_timeout=3, autocommit=True
        )
    except (psycopg.OperationalError, psycopg.ProgrammingError):
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的 C4 测试 PostgreSQL", pytrace=False)

    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            migration_url = test_url.render_as_string(hide_password=False)
            config = Config(cmd_opts=Namespace(x=[f"url={migration_url}"]))
            config.set_main_option(
                "script_location",
                str(Path(__file__).resolve().parents[3] / "src" / "backend" / "migrations"),
            )
            try:
                command.upgrade(config, "head")
            except OperationalError:
                pytest.fail("C4 临时 PostgreSQL 测试库连接或迁移失败", pytrace=False)
            engine = create_engine(test_url)
            try:
                yield engine
            finally:
                engine.dispose()
        finally:
            drop_database(admin, name)


@pytest.fixture
def pg(pg_engine: Engine) -> Iterator[Connection]:
    try:
        conn = pg_engine.connect()
    except OperationalError:
        pytest.fail("无法连接 C4 临时 PostgreSQL 测试库", pytrace=False)
    with conn, conn.begin():
        yield conn


def at(day: dt.date, hour: int = 17, minute: int = 11, second: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute, second), BEIJING)


def seed(
    pg: Connection,
    code: str,
    day: dt.date,
    fetched_at: dt.datetime | None = None,
    *,
    licence: UUID = LICENCE_A,
    source: str = "mairui",
    suspended: bool | None = False,
    close: int | None = 12,
    pre_close: int | None = 11,
) -> None:
    # Direct INSERT is only for fictional fixtures in the isolated temporary database.
    pg.execute(
        insert(daily_bars).values(
            code=code,
            trade_date=day,
            adj_type="none",
            source=source,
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


def is_daily_select(statement: str) -> bool:
    return statement.startswith("SELECT") and "FROM market.daily_bars" in statement


@pytest.fixture
def query_rowcounts(pg: Connection) -> Iterator[list[int]]:
    observed: list[int] = []

    def after(
        conn: Connection,
        cursor: psycopg.Cursor[object],
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        if is_daily_select(statement):
            observed.append(cursor.rowcount)

    event.listen(pg, "after_cursor_execute", after)
    try:
        yield observed
    finally:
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
    pg: Connection, query_rowcounts: list[int]
) -> None:
    seed(pg, CODE_A, NOV_12)
    seed(pg, CODE_B, NOV_11)

    assert code_dates(read(pg)) == [(CODE_A, NOV_12)]
    assert query_rowcounts == [1]


def test_empty_pool_does_not_query_daily_bars(pg: Connection, query_rowcounts: list[int]) -> None:
    seed(pg, CODE_A, NOV_12)

    assert read(pg, ()) == []
    assert query_rowcounts == []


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


def test_exact_day_includes_suspended_but_excludes_unknown_status(pg: Connection) -> None:
    suspended_code, unknown_code, other_licence_code, other_source_code, early_code = (
        "999991.SH",
        "999992.SH",
        "999993.SH",
        "999994.SH",
        "999995.SH",
    )
    as_of = at(DAY, 17, 10)
    seed(pg, suspended_code, DAY, as_of, suspended=True)
    seed(pg, unknown_code, DAY, as_of, suspended=None)
    seed(pg, other_licence_code, DAY, as_of, licence=LICENCE_B)
    seed(pg, other_source_code, DAY, as_of, source="fake")
    seed(pg, early_code, DAY, at(DAY, 17, 9, 59))

    rows = read(
        pg,
        (suspended_code, unknown_code, other_licence_code, other_source_code, early_code),
        as_of=as_of,
        exact_day=True,
    )

    assert code_dates(rows) == [(suspended_code, DAY)]
    assert rows[0]["is_suspended"] is True


def test_exact_day_admits_only_stock_suspensions(pg: Connection) -> None:
    seed(pg, CODE_A, DAY, suspended=True, close=None, pre_close=None)
    seed(pg, CODE_B, DAY, suspended=True)
    seed(pg, CODE_C, DAY, suspended=False)
    rows = _daily_rows(
        pg, (CODE_A, CODE_B, CODE_C), LICENCE_A, DAY, at(DAY, 17, 15),
        exact_day=True, index_codes=(CODE_B, CODE_C),
    )
    assert [cast(Row[tuple[object, ...]], row)._mapping["code"] for row in rows] == [CODE_A, CODE_C]


def test_fallback_suspended_rows_neither_qualify_a_day_nor_return(pg: Connection) -> None:
    active_code, suspended_code = "999991.SH", "999992.SH"
    seed(pg, active_code, NOV_11)
    seed(pg, suspended_code, NOV_11, suspended=True)
    seed(pg, suspended_code, NOV_12, suspended=True)

    rows = read(pg, (active_code, suspended_code), exact_day=False)

    assert code_dates(rows) == [(active_code, NOV_11)]


def test_fallback_reaches_final_day_after_twelve_nonfinal_days(
    pg: Connection, query_rowcounts: list[int]
) -> None:
    for days_back in range(1, 13):
        trade_day = DAY - dt.timedelta(days=days_back)
        seed(pg, CODE_A, trade_day, at(trade_day, 17, 9))
    final_day = DAY - dt.timedelta(days=13)
    seed(pg, CODE_A, final_day)

    assert code_dates(read(pg)) == [(CODE_A, final_day)]
    assert query_rowcounts == [1]


def test_fallback_uses_one_query_returning_only_selected_pool_day(
    pg: Connection, query_rowcounts: list[int]
) -> None:
    seed(pg, CODE_A, NOV_12)
    seed(pg, CODE_B, NOV_12)
    seed(pg, CODE_C, NOV_12)
    for days_back in range(1, 8):
        seed(pg, CODE_A, NOV_12 - dt.timedelta(days=days_back))

    assert code_dates(read(pg)) == [(CODE_A, NOV_12), (CODE_B, NOV_12)]
    assert query_rowcounts == [2]


def test_fallback_uses_one_snapshot_when_final_bars_commit_during_read(pg_engine: Engine) -> None:
    with pg_engine.begin() as writer:
        seed(writer, CODE_A, NOV_12, at(NOV_12, 17, 9))
        seed(writer, CODE_A, NOV_10)

    selects = 0

    def commit_final_bars(
        conn: Connection,
        cursor: psycopg.Cursor[object],
        statement: str,
        parameters: object,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        nonlocal selects
        if is_daily_select(statement):
            selects += 1
            if selects == 1:
                with pg_engine.begin() as writer:
                    seed(writer, CODE_B, NOV_12)
                    seed(writer, CODE_A, NOV_11)

    with pg_engine.connect() as reader:
        assert reader.get_isolation_level() == "READ COMMITTED"
        event.listen(reader, "after_cursor_execute", commit_final_bars)
        try:
            rows = read(reader, as_of=AS_OF)
        finally:
            event.remove(reader, "after_cursor_execute", commit_final_bars)

        assert code_dates(rows) == [(CODE_A, NOV_10)]
        assert selects == 1
        # At the same as_of, the next statement sees the new committed snapshot in full.
        assert code_dates(read(reader, as_of=AS_OF)) == [(CODE_B, NOV_12)]
