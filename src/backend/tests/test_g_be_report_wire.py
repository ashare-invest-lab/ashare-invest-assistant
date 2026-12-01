"""虚构日报夹具，仅写入独立测试库。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Connection, Engine, create_engine, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from app.aggregates import pnl_day
from app.api.v1.portfolio import _Acc, _Pos, previous_open_day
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
from app.marketdata import daily_snapshot
from app.reports import comparison, dimensions, service
from app.schemas.enums import Dimension
from app.workers import daily

DAY = dt.date(2020, 1, 2)
OWNER = uuid.UUID(int=101)
LICENCE = uuid.UUID(int=102)
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")


def at(hour: int, minute: int) -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(hour, minute), daily_snapshot.BEIJING)


@pytest.fixture(scope="module")
def database() -> Iterator[Engine]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.skip("AIA_TEST_DATABASE_URL is required")
    base = make_url(preset).set(drivername="postgresql+psycopg")
    admin = create_engine(base, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 3})
    name = "g_be_report_wire_" + uuid.uuid4().hex
    try:
        try:
            connection = admin.connect()
        except OperationalError:
            pytest.skip("Cannot connect to PostgreSQL via AIA_TEST_DATABASE_URL")
        with connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        engine = create_engine(base.set(database=name))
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
    finally:
        admin.dispose()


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
    return cast(
        dict[str, Any],
        conn.execute(
            select(daily_reports.c.body).where(daily_reports.c.id == report_id)
        ).scalar_one(),
    )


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


def test_market_uses_same_day_coverage_beyond_watchlist(world: Connection) -> None:
    body = report_body(world)
    market = body["market"]
    assert market["regime"] is market["breadth"] is None
    assert market["data_status"] == "unavailable"
    gaps = {gap["key"]: gap for gap in market["gaps"]}
    assert set(gaps) == {"market.breadth", "market.regime", "market.turnover_total"}
    assert {gap["reason"] for gap in gaps.values()} == {"no_source"}
    top = [gap for gap in body["gaps"] if gap["key"].startswith("market")]
    assert len(top) == 1
    assert top[0]["key"] == "market"
    assert "2/4" in top[0]["message"]
    assert all(gap["message"] in top[0]["message"] for gap in gaps.values())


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


def test_close_projects_amount_and_trade_date(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MagicMock()
    conn.execute.return_value = [
        SimpleNamespace(
            code=CODES[0],
            close=Decimal(11),
            pre_close=Decimal(10),
            amount=Decimal("1234.5600"),
            trade_date=DAY,
        ),
        SimpleNamespace(
            code=CODES[1], close=Decimal(11), pre_close=None, amount=None, trade_date=DAY
        ),
    ]
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE))
    stocks: list[dict[str, Any]] = [
        {"security_code": code, "data_status": "unavailable"} for code in CODES[:2]
    ]
    service._fill_close(conn, OWNER, DAY, at(18, 0), stocks)
    assert [stock["amount"] for stock in stocks] == ["1234.5600", None]
    assert {stock["close_trade_date"] for stock in stocks} == {DAY.isoformat()}
    assert {stock["data_status"] for stock in stocks} == {"partial"}


def test_removed_stock_does_not_reuse_previous_daily_bar() -> None:
    conn = MagicMock()
    previous_day = DAY - dt.timedelta(days=1)
    conn.execute.return_value.scalar_one_or_none.side_effect = [
        previous_day,
        {
            "stocks": [
                {"security_code": CODES[0], "amount": "1234", "close_trade_date": str(previous_day)}
            ]
        },
    ]
    stocks: list[dict[str, Any]] = []
    assert comparison.apply(conn, OWNER, DAY, stocks)
    assert stocks[0]["change_from_previous"] == "removed"
    assert stocks[0]["amount"] is stocks[0]["close_trade_date"] is None


@pytest.mark.parametrize(
    ("licence", "observed", "expected"),
    [(LICENCE, 2, "2/4"), (LICENCE, 4, "4/4"), (None, 0, "本人数据证书不可用")],
)
def test_market_gap_reports_coverage_without_calculating_breadth(
    monkeypatch: pytest.MonkeyPatch, licence: uuid.UUID | None, observed: int, expected: str
) -> None:
    conn = MagicMock()
    conn.execute.return_value.all.side_effect = [
        [SimpleNamespace(_mapping={"code": code, "listing_status": "listed"}) for code in CODES],
        [],
    ]
    conn.execute.return_value.scalar_one.return_value = observed
    conn.execute.return_value.scalar_one_or_none.return_value = None
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=licence))
    monkeypatch.setattr(service, "select_account", Mock(return_value=None))
    monkeypatch.setattr(service, "apply_comparison", Mock(return_value=True))
    monkeypatch.setattr(service, "latest", Mock(return_value=None))
    service.build(conn, OWNER, DAY, at(18, 0))
    body = next(
        statement.compile().params["body"]
        for call in conn.execute.call_args_list
        if (statement := call.args[0]).is_insert and statement.table is daily_reports
    )
    assert body["market"]["breadth"] is None
    assert expected in next(gap["message"] for gap in body["gaps"] if gap["key"] == "market")
    assert body["market"]["gaps"][0]["key"] == "market.breadth"
    if observed == len(CODES):
        assert "未达" not in body["market"]["gaps"][0]["message"]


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


def test_report_pnl_day_uses_previous_close_and_net_flow(pnl_world: Connection) -> None:
    # Isolated test database only. Both bars and account records are synthetic fixtures.
    pnl_world.execute(
        insert(daily_bars).values(
            code=CODES[0],
            trade_date=DAY - dt.timedelta(days=1),
            open=10,
            high=11,
            low=10,
            close=Decimal("10.1234"),
            volume=100,
            source="mairui",
            source_licence_id=LICENCE,
            is_suspended=False,
            fetched_at=at(17, 20) - dt.timedelta(days=1),
        )
    )
    body = report_body(pnl_world)
    assert body["account"]["pnl_day"] == "88.54"
    assert all(gap["key"] != "account.pnl_day" for gap in body["gaps"])


def test_report_pnl_day_keeps_algorithm_gap_without_previous_close(pnl_world: Connection) -> None:
    body = report_body(pnl_world)
    assert body["account"]["pnl_day"] is None
    assert [gap for gap in body["gaps"] if gap["key"] == "account.pnl_day"] == [
        {
            "key": "account.pnl_day",
            "reason": "no_source",
            "message": "部分持仓缺少上一交易日的合格收盘价。",
        }
    ]


def test_report_valuations_use_previous_final_bar_when_today_is_intraday(
    pnl_world: Connection,
) -> None:
    # Only synthetic bars in the isolated test database.
    pnl_world.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODES[0], daily_bars.c.trade_date == DAY)
        .values(fetched_at=at(14, 30))
    )
    pnl_world.execute(
        insert(daily_bars).values(
            code=CODES[0],
            trade_date=DAY - dt.timedelta(days=1),
            close=10,
            source=None,
            fetched_at=at(17, 10) - dt.timedelta(days=1),
        )
    )

    body = report_body(pnl_world)
    assert body["account"]["total_assets"] == "2060.00"
    assert body["account"]["pnl_day"] is None


def test_report_valuations_exclude_final_tdx_bar(pnl_world: Connection) -> None:
    # Only synthetic bars and broker positions in the isolated test database.
    pnl_world.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODES[0], daily_bars.c.trade_date == DAY)
        .values(source="tdx_local", source_licence_id=None)
    )
    pnl_world.execute(
        update(broker_position_snapshot_items)
        .where(broker_position_snapshot_items.c.security_code == CODES[0])
        .values(broker_cost_price=None)
    )

    body = report_body(pnl_world)
    assert body["account"] is None
    assert [gap["key"] for gap in body["gaps"] if gap["key"].startswith("account")] == ["account"]


@pytest.mark.parametrize("bar_state", ["final", "suspended", "missing"])
def test_report_pnl_day_requires_final_prices_and_normalizes_rounded_zero(
    monkeypatch: pytest.MonkeyPatch, bar_state: str
) -> None:
    conn = MagicMock()
    code = CODES[0]
    bar = (
        SimpleNamespace(
            trade_date=DAY,
            close=11,
            source="mairui",
            source_licence_id=LICENCE,
            is_suspended=bar_state == "suspended",
        )
        if bar_state != "missing"
        else None
    )
    conn.execute.return_value.__iter__.return_value = [SimpleNamespace(code=code, name="虚构证券")]
    conn.execute.return_value.first.side_effect = [bar, None]
    conn.execute.return_value.scalar_one_or_none.return_value = None
    account_id = uuid.UUID(int=104)
    now = at(18, 0)
    cash = Decimal("1000")
    account = _Acc(cash=cash, positions={code: _Pos(qty=Decimal(100), cost_total=Decimal(900))})
    calculate = Mock(return_value=(Decimal("-0.004"), None))
    empty_dimensions = [
        {
            "dimension": dimension.value,
            "facts": [],
            "feature_refs": [],
            "data_status": "unavailable",
            "data_as_of": None,
            "gaps": [],
        }
        for dimension in Dimension
    ]
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE))
    monkeypatch.setattr(
        dimensions,
        "build_with_suspension",
        Mock(return_value=(uuid.UUID(int=105), empty_dimensions, [], False)),
    )
    monkeypatch.setattr(service, "select_account", Mock(return_value=account_id))
    monkeypatch.setattr(service, "_account", Mock(return_value=account))
    monkeypatch.setattr(service, "_ledger_as_of", Mock(return_value=None))
    monkeypatch.setattr(service, "_market_gaps", Mock(return_value=[]))
    monkeypatch.setattr(service, "_fill_close", Mock(return_value=[]))
    monkeypatch.setattr(service, "apply_comparison", Mock(return_value=True))
    monkeypatch.setattr(service, "latest", Mock(return_value=None))
    monkeypatch.setattr(pnl_day, "account_pnl_day", calculate)

    service.build(conn, OWNER, DAY, now)
    # Read the persisted payload from the INSERT rather than mocking its contents.
    body = next(
        statement.compile().params["body"]
        for call in conn.execute.call_args_list
        if (statement := call.args[0]).is_insert and statement.table is daily_reports
    )
    day_gaps = [gap["message"] for gap in body["gaps"] if gap["key"] == "account.pnl_day"]
    if bar_state == "final":
        assert body["account"]["pnl_day"] == "0.00"
        assert day_gaps == []
        calculate.assert_called_once_with(
            conn, OWNER, account_id, DAY, now, cash, [(Decimal(1100), at(15, 0))], previous_open_day
        )
    else:
        assert body["account"]["pnl_day"] is None
        assert day_gaps == ["部分持仓缺少当日收盘价，日盈亏不计算。"]
        calculate.assert_not_called()
