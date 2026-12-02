"""虚构日报夹具，仅写入独立测试库。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Connection, Engine, create_engine, event, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.db.base import SCHEMAS, metadata
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    import_batches,
)
from app.db.tables.licences import VIEW_COLUMNS, user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import daily_reports, pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.licences import service as licences
from app.marketdata import daily_snapshot
from app.reports import service
from app.workers import daily

DAY = dt.date(2020, 1, 2)
OWNER = uuid.UUID(int=101)
LICENCE = uuid.UUID(int=102)
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")


def at(hour: int, minute: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(hour, minute), daily_snapshot.BEIJING)


@pytest.fixture(scope="module")
def database() -> Iterator[Engine]:
    yield from _create_database()


def _create_database() -> Iterator[Engine]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.fail("AIA_TEST_DATABASE_URL is required", pytrace=False)
    # A query-string dbname would override the isolated database in psycopg.
    base = make_url(preset).set(drivername="postgresql+psycopg").difference_update_query(["dbname"])
    if not base.database:
        pytest.fail("AIA_TEST_DATABASE_URL must specify a database name", pytrace=False)
    suffix = f"_rw_{uuid.uuid4().hex[:8]}"
    prefix = re.sub(r"[^a-zA-Z0-9_]", "_", base.database)
    name = prefix[: 63 - len(suffix)] + suffix
    connect_args = {"connect_timeout": 3}
    admin = create_engine(base, isolation_level="AUTOCOMMIT", connect_args=connect_args)
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        engine = create_engine(base.set(database=name), connect_args=connect_args)
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE EXTENSION btree_gist"))
                conn.execute(text("CREATE EXTENSION pg_trgm"))
                for schema in SCHEMAS:
                    conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                metadata.create_all(conn)
                conn.execute(
                    text(
                        "CREATE VIEW app.user_data_licence_status AS SELECT "  # noqa: S608
                        + ", ".join(VIEW_COLUMNS)
                        + " FROM app.user_data_licences"
                    )
                )
            yield engine
        finally:
            engine.dispose()
            with admin.connect() as conn:
                conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    except OperationalError:
        raise pytest.fail.Exception(
            "Cannot connect to PostgreSQL via AIA_TEST_DATABASE_URL", pytrace=False
        ) from None
    finally:
        admin.dispose()


def test_database_requires_explicit_test_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIA_TEST_DATABASE_URL", raising=False)
    # Capture pytest's outcome so a fixture skip makes this test fail.
    with pytest.raises(BaseException, match="AIA_TEST_DATABASE_URL is required") as outcome:
        next(_create_database())
    assert outcome.type is pytest.fail.Exception


@pytest.fixture
def world(database: Engine) -> Iterator[Connection]:
    with database.connect() as conn, conn.begin() as transaction:
        conn.execute(
            insert(users).values(
                id=OWNER,
                username="report_fixture",
                password_hash=uuid.uuid4().hex,
                role="user",
                status="approved",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=OWNER,
                seal_key_version=1,
                tier="free",
                status="active",
                ciphertext=b"",
                licence_hmac=b"",
            )
        )
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        conn.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "name": "虚构证券",
                    "type": "stock",
                    "exchange": "SH",
                    "board": "main",
                    "listing_status": "listed",
                }
                for code in CODES
            ],
        )
        conn.execute(
            insert(watchlist_items),
            [{"user_id": OWNER, "security_code": code} for code in CODES[:2]],
        )
        conn.execute(
            insert(daily_bars),
            [
                {
                    "code": code,
                    "trade_date": DAY,
                    "open": 10,
                    "high": 11,
                    "low": 10,
                    "close": 11,
                    "pre_close": 10,
                    "amount": Decimal("1234.56"),
                    "volume": 100,
                    "source": "mairui",
                    "source_licence_id": LICENCE,
                    "is_suspended": False,
                    "fetched_at": fetched_at,
                }
                for code, fetched_at in zip(
                    CODES, (at(17, 10), at(17, 9), at(17, 20), at(18, 1)), strict=True
                )
            ],
        )
        conn.execute(
            insert(pipeline_runs).values(
                kind="daily_batch",
                run_date=DAY,
                step="daily_bars.fetch",
                status="ok",
                started_at=at(17, 10),
                finished_at=at(17, 25),
                stats={"user_id": str(OWNER)},
            )
        )
        yield conn
        transaction.rollback()


def report_body(conn: Connection) -> dict[str, Any]:
    report_id = service.build(conn, OWNER, DAY, at(18, 0))
    return stored_report_body(conn, report_id)


def stored_report_body(conn: Connection, report_id: uuid.UUID) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        conn.execute(
            select(daily_reports.c.body).where(daily_reports.c.id == report_id)
        ).scalar_one(),
    )


def analyzed_report_source(conn: Connection) -> uuid.UUID:
    daily.analyze(
        conn, cast(Settings, SimpleNamespace(daily_bars_source="mairui")), OWNER, DAY, "user"
    )
    # The fixture's trade date is historical. Place this newly created test snapshot
    # at that day's analysis slot so the report can select it by its creation time.
    return conn.execute(
        update(data_snapshots)
        .where(data_snapshots.c["items"]["schema_version"].astext == daily_snapshot.OWNED_VERSION)
        .values(created_at=at(17, 30))
        .returning(data_snapshots.c.id)
    ).scalar_one()


def report_amount(body: dict[str, Any], code: str) -> tuple[Any, Any, list[str]]:
    stock = next(s for s in body["stocks"] if s["security_code"] == code)
    evidence = next(e for e in body["evidence"] if e["id"] == code + ":dimension:f.amount")
    gaps = [g["message"] for g in body["gaps"] if g["key"] == f"stocks.{code}.capital.f.amount"]
    return stock["amount"], evidence["value"], gaps


@pytest.mark.parametrize("amount", [Decimal("0.0000"), Decimal("1234.5600")])
def test_report_normalized_amount_without_scoped_unit_evidence(
    world: Connection, amount: Decimal
) -> None:
    # Both sources carry the target unit. The licensed observation supports display,
    # but neither observation identifies a verified endpoint/market/version scope.
    world.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODES[0])
        .values(amount=amount, fetched_at=at(17, 30))
    )
    world.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODES[1])
        .values(source="fake", source_licence_id=None, fetched_at=at(17, 29))
    )
    analyzed_report_source(world)
    body = report_body(world)
    header, value, gaps = report_amount(body, CODES[0])
    assert (header, value) == (str(amount), str(amount))
    evidence = next(e for e in body["evidence"] if e["id"] == CODES[0] + ":dimension:f.amount")
    assert evidence["unit"] == "CNY"
    assert len(gaps) == 1
    assert gaps[0].endswith("documented_unit_scope_pending_live_verification")
    header, value, gaps = report_amount(body, CODES[1])
    assert header is None
    assert Decimal(value) == Decimal("1234.56")
    assert len(gaps) == 1
    assert gaps[0].endswith("documented_unit_scope_pending_live_verification")


def test_report_does_not_borrow_another_observations_amount_basis(world: Connection) -> None:
    analyzed_report_source(world)
    # Same day, licence and numerical amount, but not the observation in the snapshot.
    world.execute(
        update(daily_bars).where(daily_bars.c.code == CODES[0]).values(fetched_at=at(17, 29))
    )
    header, value, gaps = report_amount(report_body(world), CODES[0])
    assert Decimal(header) == Decimal("1234.56")
    assert value is None
    assert gaps


@pytest.mark.parametrize("operation", ["hold", "delete"])
def test_new_report_rechecks_licence_and_preserves_archive(
    world: Connection, operation: str
) -> None:
    source_id = analyzed_report_source(world)
    frozen = select(data_snapshots).where(data_snapshots.c.id == source_id)
    source = world.execute(frozen).one()
    first_id = service.build(world, OWNER, DAY, at(17, 45))
    first = stored_report_body(world, first_id)
    header, value, gaps = report_amount(first, CODES[0])
    assert (header, value) == ("1234.5600", "1234.5600")
    assert len(gaps) == 1
    assert gaps[0].endswith("documented_unit_scope_pending_live_verification")
    if operation == "hold":
        licences.hold(world, OWNER)
    else:
        assert licences.delete_licence(world, user_id=OWNER)
    header, value, gaps = report_amount(report_body(world), CODES[0])
    assert header is None
    assert value is None
    assert gaps
    assert world.execute(frozen).one() == source
    assert stored_report_body(world, first_id) == first


def test_analyze_persists_owned_snapshot_without_active_strategy(world: Connection) -> None:
    settings = cast(Settings, SimpleNamespace(daily_bars_source="mairui"))
    result = daily.analyze(world, settings, OWNER, DAY, "user")
    snapshot = world.execute(
        select(data_snapshots).where(
            data_snapshots.c.user_id == OWNER,
            data_snapshots.c["items"]["schema_version"].astext == "owned-daily-v1",
        )
    ).one()
    assert result["owned_snapshot_id"] == str(snapshot.id)
    assert result["evaluations"] == result["bindings"] == []
    assert snapshot.items["instruments"][0]["security_code"] == CODES[0]
    assert snapshot.items["instruments"][0]["bars"][0]["trade_date"] == DAY.isoformat()


def test_report_fills_only_final_close(world: Connection) -> None:
    stocks = {stock["security_code"]: stock for stock in report_body(world)["stocks"]}
    final = stocks[CODES[0]]
    assert Decimal(final["close"]) == Decimal("11")
    assert Decimal(final["change_pct"]) == Decimal("10")
    assert Decimal(final["amount"]) == Decimal("1234.56")
    assert final["close_trade_date"] == DAY.isoformat()
    assert final["data_status"] == "partial"
    early = stocks[CODES[1]]
    assert (
        early["close"]
        is early["change_pct"]
        is early["amount"]
        is early["close_trade_date"]
        is None
    )
    assert early["data_status"] == "unavailable"


@pytest.mark.parametrize(("source", "ready"), [("mairui", True), ("mairui", False), ("off", True)])
def test_analyze_without_instances(
    monkeypatch: pytest.MonkeyPatch, source: str, ready: bool
) -> None:
    conn = MagicMock()
    conn.execute.return_value.all.return_value = []
    settings = cast(Settings, SimpleNamespace(daily_bars_source=source, app_env="production"))
    snap_id = uuid.UUID(int=103)
    check = Mock(return_value=(ready, ("ready_issue",) if ready else ()))
    build = Mock(return_value=(snap_id, ("build_issue",)))
    monkeypatch.setattr(daily, "select_account", Mock(return_value=None))
    monkeypatch.setattr(daily, "daily_bars_ready", check)
    monkeypatch.setattr(daily, "build_owned_snapshot", build)
    result = daily.analyze(conn, settings, OWNER, DAY, "user")
    if source == "off":
        check.assert_not_called()
        build.assert_not_called()
        assert result["issues"] == ["active_instances_missing"]
        assert result.get("owned_snapshot_id") is None
    else:
        check.assert_called_once_with(conn, OWNER, DAY)
        if ready:
            build.assert_called_once_with(conn, OWNER, DAY)
            assert result["owned_snapshot_id"] == str(snap_id)
            assert result["issues"] == ["active_instances_missing", "build_issue", "ready_issue"]
        else:
            build.assert_not_called()
            assert result["owned_snapshot_id"] is None
            assert result["issues"] == ["active_instances_missing", "daily_bars_not_ready"]


@pytest.fixture
def pnl_world(world: Connection) -> Connection:
    previous = DAY - dt.timedelta(days=1)
    previous_at = at(17, 20) - dt.timedelta(days=1)
    account_id = world.execute(
        insert(accounts).values(user_id=OWNER, name="虚构账户").returning(accounts.c.id)
    ).scalar_one()
    world.execute(insert(trading_calendar).values(date=previous, is_open=True))
    for version, stamp, cash in [(1, previous_at, 1000), (2, at(17, 20), 1050)]:
        batch_id = world.execute(
            insert(import_batches)
            .values(user_id=OWNER, account_id=account_id, kind="positions", status="committed")
            .returning(import_batches.c.id)
        ).scalar_one()
        snapshot_id = world.execute(
            insert(broker_position_snapshots)
            .values(
                account_id=account_id,
                import_batch_id=batch_id,
                version_no=version,
                cash_balance=cash,
                as_of=stamp,
                created_at=stamp,
            )
            .returning(broker_position_snapshots.c.id)
        ).scalar_one()
        world.execute(
            insert(broker_position_snapshot_items).values(
                snapshot_id=snapshot_id,
                security_code=CODES[0],
                quantity=101,
                broker_cost_price=9,
            )
        )
    cash_batch = world.execute(
        insert(import_batches)
        .values(
            user_id=OWNER,
            account_id=account_id,
            kind="cash_movements",
            status="committed",
            coverage_from=DAY,
            coverage_to=DAY,
            coverage_source="declared",
        )
        .returning(import_batches.c.id)
    ).scalar_one()
    world.execute(
        insert(cash_movements).values(
            account_id=account_id,
            import_batch_id=cash_batch,
            kind="deposit",
            amount=50,
            occurred_at=at(10, 0),
        )
    )
    return world


@pytest.mark.parametrize(
    "provenance",
    ["another-owner", "missing-licence-id", "missing-source", "no-active-licence"],
)
def test_report_valuation_rejects_unapproved_closes(
    pnl_world: Connection, provenance: str,
) -> None:
    code = CODES[0]
    close = update(daily_bars).where(daily_bars.c.code == code, daily_bars.c.trade_date == DAY)
    values: dict[str, Any] = {"close": Decimal("700")}
    position_value = Decimal(909)  # 101 shares × broker cost 9
    if provenance == "another-owner":
        other_owner = uuid.UUID(int=106)
        other_licence = uuid.UUID(int=107)
        pnl_world.execute(
            insert(users).values(
                id=other_owner, username="other_report_fixture", password_hash=uuid.uuid4().hex,
                role="user", status="approved",
            )
        )
        pnl_world.execute(
            insert(user_data_licences).values(
                id=other_licence, user_id=other_owner, seal_key_version=1, tier="free",
                status="active", ciphertext=b"", licence_hmac=b"other",
            )
        )
        values["source_licence_id"] = other_licence
    elif provenance == "missing-licence-id":
        values["source_licence_id"] = None
    elif provenance == "missing-source":
        values["source"] = None
    else:
        pnl_world.execute(
            update(user_data_licences).where(user_data_licences.c.id == LICENCE)
            .values(status="invalid")
        )
        pnl_world.execute(
            update(broker_position_snapshot_items)
            .where(broker_position_snapshot_items.c.security_code == code)
            .values(last_price_ref=8)
        )
        position_value = Decimal(808)  # 101 shares × broker reference 8
    pnl_world.execute(close.values(values))

    bar_queries: list[str] = []

    def capture_bar_queries(
        _conn: Connection, _cursor: object, statement: str, _parameters: object,
        _context: object, _executemany: bool,
    ) -> None:
        if "FROM market.daily_bars" in statement:
            bar_queries.append(statement)

    event.listen(pnl_world, "before_cursor_execute", capture_bar_queries)
    try:
        body = report_body(pnl_world)
    finally:
        event.remove(pnl_world, "before_cursor_execute", capture_bar_queries)

    total = position_value + Decimal(1050)
    assert body["account"]["total_assets"] == f"{total:.2f}"
    assert Decimal(body["account"]["position_pct"]) == position_value / total * 100
    assert body["account"]["pnl_day"] is None
    assert any(gap["key"] == "account.pnl_day" for gap in body["gaps"])
    if provenance == "no-active-licence":
        assert bar_queries == []
    else:
        assert any(
            "ORDER BY market.daily_bars.trade_date DESC, market.daily_bars.fetched_at DESC"
            in statement
            for statement in bar_queries
        )
