"""Exercise report prices on PostgreSQL with fictional data in per-test databases."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Connection, create_engine, event, insert, select, text
from sqlalchemy.engine import make_url

from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import daily_reports
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata import daily_snapshot
from app.reports import dimensions, service
from app.schemas.enums import Dimension
from tests.backend.pg_drop_support import drop_database

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 18)
PREVIOUS_DAY = DAY - dt.timedelta(days=1)
CLOSE_AT = dt.datetime.combine(DAY, dt.time(15), BEIJING)
FINAL_AT = dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)
AS_OF = dt.datetime.combine(DAY, dt.time(17, 30), BEIJING)
NOW = dt.datetime.combine(DAY, dt.time(18), BEIJING).astimezone(dt.UTC)
ONE_SECOND = dt.timedelta(seconds=1)
OWNER = uuid.UUID(int=1)
LICENCE_ID = uuid.UUID(int=2)
OTHER_LICENCE_ID = uuid.UUID(int=3)
CURRENT = "999991.SH"
REMOVED = "999992.SH"


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    configured_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured_url:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    url = make_url(configured_url)
    # GitHub Actions uses 5432. A disposable local service can publish a random port.
    endpoint = (url.port, url.database)
    ci_service = os.environ.get("GITHUB_ACTIONS") == "true" and endpoint == (5432, "o67_aia_test")
    disposable_service = url.database == "o67_aia_test" and url.port not in (None, 5432)
    if (
        (url.host, url.username) != ("127.0.0.1", "aia")
        or url.query
        or not (ci_service or disposable_service or url.port == 55432)
    ):
        pytest.fail("G-DATA-C3 requires the isolated loopback PostgreSQL test service")

    name = "gdata_c3_" + uuid.uuid4().hex
    database = sql.Identifier(name)
    admin_url = url.set(drivername="postgresql")
    test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
        {"hostaddr": "127.0.0.1"}
    )
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False), hostaddr="127.0.0.1",
            connect_timeout=3, autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL", pytrace=False)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        engine = create_engine(test_url)
        try:
            config = Config()
            config.set_main_option(
                "script_location",
                str(Path(__file__).resolve().parents[3] / "src/backend/migrations"),
            )
            monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
            command.upgrade(config, "head")
            monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE_ID))
            with engine.begin() as db:
                yield db
        finally:
            engine.dispose()
            drop_database(admin, name)


def seed_bar(conn: Connection, code: str, **overrides: object) -> None:
    # Direct inserts are fictional fixtures for the isolated, disposable PG only.
    row = {
        "code": code,
        "trade_date": DAY,
        "adj_type": "none",
        "source": "mairui",
        "source_licence_id": LICENCE_ID,
        "fetched_at": FINAL_AT,
        "is_suspended": False,
        "close": Decimal("11"),
        "pre_close": Decimal("10"),
        "amount": Decimal("1000"),
    }
    conn.execute(insert(daily_bars).values(row | overrides))


@pytest.mark.parametrize(
    ("fetched_at", "expected_close"),
    [
        pytest.param(FINAL_AT - ONE_SECOND, None, id="17-09-59-excluded"),
        pytest.param(FINAL_AT, "11.0000", id="17-10-00-included"),
        pytest.param(AS_OF - dt.timedelta(minutes=1), "11.0000", id="17-29-included"),
        pytest.param(AS_OF, "11.0000", id="17-30-included"),
        pytest.param(AS_OF + dt.timedelta(minutes=1), None, id="17-31-excluded"),
        pytest.param(NOW, None, id="after-analysis-at-generation"),
        pytest.param(NOW + ONE_SECOND, None, id="future-excluded"),
    ],
)
def test_fetch_time_visibility(
    conn: Connection, fetched_at: dt.datetime, expected_close: str | None
) -> None:
    seed_bar(conn, CURRENT, fetched_at=fetched_at)
    stock = {"security_code": CURRENT, "data_status": "unavailable", "close": None, "change_pct": None}

    assert service._fill_close(conn, OWNER, DAY, NOW, [stock]) == (
        [CLOSE_AT] if expected_close is not None else []
    )
    assert stock["close"] == expected_close
    assert stock["change_pct"] == ("10.0" if expected_close is not None else None)
    assert stock.get("close_trade_date") == (DAY.isoformat() if expected_close is not None else None)
    assert stock["data_status"] == ("partial" if expected_close is not None else "unavailable")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"source_licence_id": OTHER_LICENCE_ID}, id="another-licence"),
        pytest.param({"source": "tdx_local"}, id="another-source"),
        pytest.param({"adj_type": "qfq"}, id="adjusted"),
        pytest.param({"is_suspended": True}, id="suspended"),
        pytest.param({"is_suspended": None}, id="unknown-suspension"),
        # The old bar was fetched late, so only the trade-date predicate excludes it.
        pytest.param({"trade_date": PREVIOUS_DAY}, id="old-trade-date"),
        pytest.param({"close": Decimal(0)}, id="zero-close"),
        pytest.param({"close": Decimal(-1)}, id="negative-close"),
    ],
)
def test_ineligible_bar_leaves_both_fields_null(
    conn: Connection, overrides: dict[str, object]
) -> None:
    seed_bar(conn, CURRENT, **overrides)
    stock = {"security_code": CURRENT, "close": None, "change_pct": None}

    assert service._fill_close(conn, OWNER, DAY, NOW, [stock]) == []
    assert (stock["close"], stock["change_pct"]) == (None, None)


def test_build_fills_current_stocks_in_one_query_and_keeps_removed_empty(
    conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn.execute(
        insert(users).values(
            id=OWNER,
            username="fictional_c3",
            role="user",
            status="approved",
            password_hash="unusable",  # noqa: S106 - fictional fixture
        )
    )
    conn.execute(insert(watchlist_items).values(user_id=OWNER, security_code=CURRENT))
    conn.execute(insert(trading_calendar).values(date=PREVIOUS_DAY, is_open=True))
    conn.execute(
        insert(daily_reports).values(
            user_id=OWNER,
            trade_date=PREVIOUS_DAY,
            status="partial",
            body={
                "stocks": [
                    {"security_code": REMOVED, "name": "Fictional", "data_status": "unavailable"}
                ]
            },
        )
    )
    # Allow multiple fetch versions only inside this test's disposable database.
    conn.execute(text("ALTER TABLE market.daily_bars DROP CONSTRAINT pk_daily_bars"))
    seed_bar(conn, CURRENT, fetched_at=AS_OF, close=Decimal("12.3457"))
    seed_bar(conn, CURRENT, fetched_at=FINAL_AT, close=Decimal("9"))
    seed_bar(conn, REMOVED, close=Decimal("9.50"))
    # Keep the unrelated dimension clocks empty while using the real report archive.
    facts = [
        {
            "dimension": dimension,
            "facts": [],
            "feature_refs": [],
            "data_status": "unavailable",
            "data_as_of": None,
            "gaps": [],
        }
        for dimension in Dimension
    ]
    monkeypatch.setattr(
        dimensions, "build_with_suspension", Mock(return_value=(uuid.UUID(int=4), facts, [], False))
    )

    bar_parameters: list[object] = []

    def record_query(
        _conn: Connection,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if "FROM market.daily_bars" in statement:
            bar_parameters.append(parameters)

    event.listen(conn, "before_cursor_execute", record_query)
    try:
        report_id = service.build(conn, OWNER, DAY, NOW)
    finally:
        event.remove(conn, "before_cursor_execute", record_query)

    body = conn.execute(
        select(daily_reports.c.body).where(daily_reports.c.id == report_id)
    ).scalar_one()
    assert len(bar_parameters) == 1
    assert CURRENT in repr(bar_parameters[0])
    assert REMOVED not in repr(bar_parameters[0])
    assert [
        (stock["security_code"], stock["change_from_previous"], stock["close"], stock["change_pct"])
        for stock in body["stocks"]
    ] == [
        (CURRENT, "new", "12.3457", "23.4570"),
        (REMOVED, "removed", None, None),
    ]
    current, removed = body["stocks"]
    assert Decimal(current["amount"]) == Decimal("1000")
    assert current["close_trade_date"] == DAY.isoformat()
    assert removed["amount"] is removed["close_trade_date"] is None
    assert body["data_as_of"] == CLOSE_AT.isoformat()
    assert body["data_status"] == "partial"
