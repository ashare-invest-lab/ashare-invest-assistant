"""虚构日报夹具，仅写入独立测试库。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import (
    Connection,
    Engine,
    Select,
    create_engine,
    event,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from src.backend.tests.pg_fixture_cleanup import retry_drop_database

from app.aggregates import pnl_day
from app.aggregates.market_projection import project_daily_report_market
from app.api.v1.daily_reports import detail
from app.api.v1.portfolio import _Acc, _Pos, previous_open_day
from app.common.errors import AppError
from app.config import Settings
from app.db.base import SCHEMAS, metadata
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    holdings,
    import_batches,
)
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import VIEW_COLUMNS, user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports, pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.importing.pipeline import rebuild_holdings
from app.licences import service as licences
from app.marketdata import daily_snapshot
from app.reports import comparison, dimensions, service
from app.reports.models import DailyReport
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

    def drop_isolated_database() -> None:
        with admin.connect() as conn:
            statement = text(f'DROP DATABASE "{name}" WITH (FORCE)')
            retry_drop_database(lambda: conn.execute(statement))

    with ExitStack() as cleanup:
        cleanup.callback(admin.dispose)
        try:
            with admin.connect() as connection:
                connection.execute(text(f'CREATE DATABASE "{name}"'))
            cleanup.callback(drop_isolated_database)
            engine = create_engine(base.set(database=name), connect_args=connect_args)
            cleanup.callback(engine.dispose)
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
        except OperationalError:
            raise pytest.fail.Exception(
                "Cannot connect to PostgreSQL via AIA_TEST_DATABASE_URL", pytrace=False
            ) from None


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
                created_at=at(10, 0) - dt.timedelta(days=2),
                status_changed_at=at(10, 0) - dt.timedelta(days=2),
                updated_at=at(10, 0) - dt.timedelta(days=2),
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


@pytest.mark.parametrize(("verified_minute", "endpoint_key", "parser_marker", "should_resolve"), [
    (24, "daily_bars.history", None, True),
    (31, "daily_bars.history", None, False),
    (24, "realtime.quotes", None, False),
    (5, "daily_bars.history", None, False),
    (5, "daily_bars.history", "same", True),
    (5, "daily_bars.history", "wrong", False),
    (24, "daily_bars.history", "wrong", False),
])
def test_report_known_unit_is_frozen_only_when_proved_before_cutoff(
    world: Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    verified_minute: int, endpoint_key: str, parser_marker: str | None, should_resolve: bool,
) -> None:
    from app.ingest import daily_bars as native

    received = at(17, 10).astimezone(dt.UTC)
    item, run = uuid.uuid4(), uuid.uuid4()
    parser_sha = hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest()
    run_stats: dict[str, Any] = {"fetched_at": received.isoformat(), "inserted": 1}
    if parser_marker:
        run_stats["amount_parser_sha256"] = parser_sha if parser_marker == "same" else "0" * 64
    world.execute(insert(pipeline_runs).values(
        id=run, kind="daily_batch", run_date=DAY, step="daily_bars.fetch",
        status="ok", started_at=at(17, 9), finished_at=at(17, 10),
        stats=run_stats,
    ))
    world.execute(insert(outbox).values(
        id=item, pipeline_run_id=run, user_id=OWNER, source_licence_id=LICENCE,
        receipt_id=uuid.uuid4(), receipt_digest="0" * 64, kind="mairui_daily_bars",
        idempotency_key=str(item), trade_date=DAY, batch_kind="daily", batch_seq=0, status="done",
    ))
    world.execute(insert(ingest_request_log).values(
        id=uuid.uuid4(), priority="P0", requester="ingest", licence_id=LICENCE,
        dataset="daily_bars", endpoint_key=endpoint_key, symbols_count=1,
        dedup_key=f"transport:{item}:{CODES[0]}:{DAY}:{DAY}:{uuid.uuid4()}",
        status="done", http_status=200, requested_at=at(17, 9), finished_at=received,
    ))
    registry = tmp_path / "daily-amount-unit.json"
    registry.write_text(json.dumps({
        "source": "mairui", "endpoint": "/hsstock/history/{code}/d/n", "field": "a",
        "markets": ["SH", "SZ"], "unit": "CNY", "multiplier": 1,
        "parser_sha256": parser_sha,
        "verified_at": at(17, verified_minute).isoformat(),
        "received_from": at(17, 0).isoformat(), "evidence_sha256": "1" * 64,
    }), encoding="utf-8")
    monkeypatch.setenv("DAILY_AMOUNT_UNIT_EVIDENCE", str(registry))
    analyzed_report_source(world)
    body = report_body(world)
    _, value, gaps = report_amount(body, CODES[0])
    assert value == "1234.5600"
    proof = next(e for e in body["evidence"] if e["id"] == CODES[0] + ":dimension:f.amount")
    assert (gaps == []) == should_resolve
    assert (proof["provider"] == "mairui" and proof["epistemic_type"] == "fact") == should_resolve
    assert any(g["key"].endswith("capital.f.main_net_20d") for g in body["gaps"])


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


def test_market_keeps_snapshot_gaps_even_with_final_daily_bars(world: Connection) -> None:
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
    assert "独立市场快照未接入（T-A209 §3.2）" in gaps["market.breadth"]["message"]
    assert "覆盖" not in top[0]["message"]
    assert all(gap["message"] in top[0]["message"] for gap in gaps.values())


def _effective_bar_query(statement: str) -> tuple[str, str]:
    """Match the effective daily-bar projection and inspect only its outer clauses."""
    sql = " ".join(statement.replace('"', "").split())
    projection = re.search(
        r"\bmarket\.daily_bars\.fetched_at AS first_seen_at"
        r"(?:, market\.daily_bar_final_evidence\.relation AS final_via)? "
        r"FROM market\.daily_bars\b.*?\) AS (?P<alias>\w+) (?=WHERE\b)",
        sql,
        re.IGNORECASE,
    )
    assert projection is not None, statement
    return projection["alias"], sql[projection.end():]


def test_report_daily_bar_queries_stay_within_owned_universe(world: Connection) -> None:
    # world seeds this listed, unwatched code with a same-day 17:20 mairui bar.
    outside_code = CODES[2]
    bar_queries: list[tuple[str, dict[str, object]]] = []
    bar_table = r"\bmarket\s*\.\s*daily_bars\b"

    def capture_daily_bars(
        _conn: Connection,
        _cursor: object,
        statement: str,
        parameters: dict[str, object],
        _context: object,
        _executemany: bool,
    ) -> None:
        sql = statement.replace('"', "")
        if re.search(bar_table, sql, re.IGNORECASE):
            bar_queries.append((sql, parameters))

    event.listen(world, "before_cursor_execute", capture_daily_bars)
    try:
        report_id = service.build(world, OWNER, DAY, at(18, 0))
    finally:
        event.remove(world, "before_cursor_execute", capture_daily_bars)

    body = stored_report_body(world, report_id)
    assert outside_code not in json.dumps(body, ensure_ascii=False)
    assert bar_queries  # The two watched codes still use the owned close query.
    bind = r"%\(\w+\)s(?:::\w+)?"
    for statement, parameters in bar_queries:
        alias, outer = _effective_bar_query(statement)
        code_filter = re.search(
            rf"^WHERE\b.*?\b{re.escape(alias)}\.code\s*"
            rf"(IN\s*\({bind}(?:,\s*{bind})*\)|=\s*{bind})",
            outer,
            re.IGNORECASE,
        )
        assert code_filter is not None, statement
        code_parameters = re.findall(r"%\((\w+)\)s", code_filter[1])
        assert {parameters[key] for key in code_parameters} <= set(CODES[:2])
        assert outside_code not in parameters.values()
    assert all(
        not re.search(r"覆盖|\d+\s*/\s*\d+", gap["message"]) for gap in body["market"]["gaps"]
    )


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


def test_report_does_not_query_or_fill_close_for_removed_stock(world: Connection) -> None:
    # The isolated world fixture gives this unwatched code a fictitious 17:20 mairui bar.
    removed_code = CODES[2]
    previous_day = DAY - dt.timedelta(days=1)
    world.execute(insert(trading_calendar).values(date=previous_day, is_open=True))
    world.execute(
        insert(daily_reports).values(
            user_id=OWNER,
            trade_date=previous_day,
            status="ready",
            body={
                "stocks": [
                    {
                        "security_code": removed_code,
                        "name": "虚构证券",
                        "data_status": "partial",
                        "close": "10",
                        "change_pct": "0",
                        "amount": "1000",
                        "close_trade_date": previous_day.isoformat(),
                    }
                ]
            },
        )
    )
    bar_parameters: list[object] = []

    def capture_daily_bars(
        _conn: Connection,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if re.search(r"\bmarket\s*\.\s*daily_bars\b", statement.replace('"', ""), re.IGNORECASE):
            bar_parameters.append(parameters)

    event.listen(world, "before_cursor_execute", capture_daily_bars)
    try:
        report_id = service.build(world, OWNER, DAY, at(18, 0))
    finally:
        event.remove(world, "before_cursor_execute", capture_daily_bars)

    stocks = {
        stock["security_code"]: stock for stock in stored_report_body(world, report_id)["stocks"]
    }
    removed = stocks[removed_code]
    assert removed["change_from_previous"] == "removed"
    assert removed["close"] is removed["change_pct"] is removed["amount"] is None
    assert removed["close_trade_date"] is None
    assert bar_parameters  # The currently watched codes still query daily bars.
    assert all(removed_code not in repr(parameters) for parameters in bar_parameters)


@pytest.mark.parametrize(
    ("licence", "expected"),
    [(LICENCE, "独立市场快照未接入（T-A209 §3.2）"), (None, "本人数据证书不可用")],
)
def test_market_gap_reports_missing_input_without_calculating_breadth(
    monkeypatch: pytest.MonkeyPatch, licence: uuid.UUID | None, expected: str
) -> None:
    conn = MagicMock()
    conn.execute.return_value.all.return_value = []
    conn.execute.return_value.scalar_one.return_value = 0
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
    breadth_gap = body["market"]["gaps"][0]
    assert breadth_gap["key"] == "market.breadth"
    assert expected in breadth_gap["message"]


@pytest.fixture
def pnl_world(world: Connection) -> Connection:
    previous = DAY - dt.timedelta(days=1)
    previous_at = at(17, 20) - dt.timedelta(days=1)
    account_id = world.execute(
        insert(accounts).values(user_id=OWNER, name="虚构账户",
                                created_at=BROKER_BASE_AT).returning(accounts.c.id)
    ).scalar_one()
    world.execute(insert(trading_calendar).values(date=previous, is_open=True))
    for version, stamp, cash in [(1, previous_at, 1000), (2, at(17, 20), 1050)]:
        batch_id = world.execute(
            insert(import_batches)
            .values(
                user_id=OWNER,
                account_id=account_id,
                kind="positions",
                status="committed",
                created_at=stamp,
                committed_at=stamp,
                snapshot_as_of=stamp,
            )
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
            created_at=at(17, 19),
            committed_at=at(17, 20),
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


def _prior_bar(
    conn: Connection, day: dt.date, high: int, close: Decimal, seen: dt.datetime
) -> None:
    values = {"day": day, "high": high, "close": close, "t": seen, "code": CODES[0], "l": LICENCE}
    conn.execute(
        text("""
        INSERT INTO market.daily_bars (code,trade_date,open,high,low,close,volume,
          source,source_licence_id,is_suspended,fetched_at)
          VALUES (:code,:day,10,:high,10,:close,100,'mairui',:l,false,:t)
        """),
        values,
    )


def test_report_pnl_day_uses_previous_close_and_net_flow(pnl_world: Connection) -> None:
    previous = dt.timedelta(days=1)
    _prior_bar(pnl_world, DAY - previous, 11, Decimal("10.1234"), at(17, 20) - previous)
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
            open=10, high=10, low=10, close=10, is_suspended=False,
            source="mairui",
            source_licence_id=LICENCE,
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
    assert [gap["key"] for gap in body["gaps"] if gap["key"] == "account"] == ["account"]


@pytest.mark.parametrize(
    "provenance",
    ["another-owner", "missing-licence-id", "missing-source", "no-active-licence"],
)
def test_report_valuation_rejects_unapproved_closes(
    pnl_world: Connection,
    provenance: str,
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
                id=other_owner,
                username="other_report_fixture",
                password_hash=uuid.uuid4().hex,
                role="user",
                status="approved",
            )
        )
        pnl_world.execute(
            insert(user_data_licences).values(
                id=other_licence,
                user_id=other_owner,
                seal_key_version=1,
                tier="free",
                status="active",
                ciphertext=b"",
                licence_hmac=b"other",
            )
        )
        values["source_licence_id"] = other_licence
    elif provenance == "missing-licence-id":
        values["source_licence_id"] = None
    elif provenance == "missing-source":
        values["source"] = None
    else:
        pnl_world.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == LICENCE)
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
        _conn: Connection,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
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
            f"ORDER BY {alias}.code, {alias}.trade_date DESC" in outer
            for alias, outer in map(_effective_bar_query, bar_queries)
        )


@pytest.mark.parametrize(("prior", "change"), [(11, "0"), (0, None)])
def test_frozen_market_does_not_turn_personal_changes_into_breadth(
    world: Connection, prior: int, change: str | None
) -> None:
    world.execute(
        update(daily_bars).where(daily_bars.c.code == CODES[0]).values(pre_close=prior, amount=0)
    )
    rid = service.build(world, OWNER, DAY, at(17, 30))
    frozen = stored_report_body(world, rid)
    scoped = MagicMock()
    scoped.connect.side_effect = lambda: nullcontext(world)

    def read(owner: uuid.UUID) -> dict[str, Any]:
        body = detail(DAY, cast(Any, SimpleNamespace(user_id=owner)), scoped)
        return DailyReport.model_validate(body).model_dump(mode="json")

    own = read(OWNER)
    current = next(s for s in own["stocks"] if s["security_code"] == CODES[0])
    assert Decimal(current["amount"]) == 0
    if change is None:
        assert current["change_pct"] is None
    else:
        assert Decimal(current["change_pct"]) == Decimal(change)
    assert own["market"]["breadth"] is own["market"]["regime"] is own["market"]["basis"] is None
    assert own["market"]["gaps"] == frozen["market"]["gaps"]
    assert len(own["market"]["gaps"]) == 3
    # New personal bars and a licence state change cannot rewrite a completed revision.
    world.execute(
        update(daily_bars)
        .where(daily_bars.c.code == CODES[0])
        .values(close=22, amount=100, fetched_at=at(17, 31))
    )
    world.execute(
        update(user_data_licences)
        .where(user_data_licences.c.id == LICENCE)
        .values(status="invalid")
    )
    assert read(OWNER) == own
    assert stored_report_body(world, rid) == frozen
    with pytest.raises(AppError) as err:
        read(uuid.uuid4())
    assert err.value.status_code == 404


@pytest.mark.parametrize("trading", [0, 3])
def test_reader_preserves_frozen_market_zero_and_empty_denominator(trading: int) -> None:
    # Existing archived facts are readable, independent of the current market page.
    breadth = {"up": 0, "down": trading, "limit_up": 0, "limit_down": 0} if trading else None
    frozen = project_daily_report_market(
        {
            "regime": None,
            "regime_position_range": None,
            "summary": [],
            "breadth": breadth,
            "basis": {"eligible": trading, "observed": trading, "trading": trading},
        }
    )
    assert frozen.basis is not None
    assert frozen.basis.trading == trading
    if trading:
        assert frozen.breadth is not None
        assert frozen.breadth.up == 0
        assert frozen.breadth.down == 3
    else:
        assert frozen.breadth is None


@pytest.mark.parametrize("bar_state", ["final", "suspended", "missing"])
def test_report_pnl_day_requires_final_prices_and_normalizes_rounded_zero(
    monkeypatch: pytest.MonkeyPatch, bar_state: str
) -> None:
    conn = MagicMock()
    code = CODES[0]
    prices = {"open": 10, "high": 11, "low": 10, "close": 11}
    source = {"source": "mairui", "source_licence_id": LICENCE, "fetched_at": at(17, 10)}
    bar = SimpleNamespace(**prices, **source, trade_date=DAY, is_suspended=bar_state == "suspended")
    conn.execute.return_value.__iter__.return_value = [SimpleNamespace(code=code, name="虚构证券")]
    conn.execute.return_value.first.return_value = None
    conn.execute.return_value.scalar_one_or_none.return_value = None
    account_id = uuid.UUID(int=104)
    now = at(18, 0)
    cash = Decimal("1000")
    account = _Acc(cash=cash, positions={code: _Pos(qty=Decimal(100), cost_total=Decimal(900))})
    monkeypatch.setattr("app.reports.report_pnl_evidence.inputs_visible", Mock(return_value=True))
    from app.aggregates import account_valuation
    from app.marketdata import quotes_read

    monkeypatch.setattr(
        "app.aggregates.calendar.market_clock", lambda *_: SimpleNamespace(trade_date=DAY)
    )
    account.cash_as_of = at(17, 20)
    monkeypatch.setattr(account_valuation, "active_ids", lambda *_: [account_id])
    monkeypatch.setattr(account_valuation, "_visible", lambda *_: True)
    monkeypatch.setattr(account_valuation, "_account", lambda *_: account)
    conn.scalars.return_value = [code]
    bars = {code: bar} if bar_state == "final" else {}
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_: bars)
    monkeypatch.setattr(quotes_read, "read_quotes", lambda *a, **kw: SimpleNamespace(items=[]))
    calculate = Mock(return_value=(Decimal("-0.004"), None))
    empty = {"facts": [], "feature_refs": [], "gaps": [], "data_as_of": None}
    empty_dimensions = [
        dict(empty, dimension=d.value, data_status="unavailable") for d in Dimension
    ]
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE))
    monkeypatch.setattr(
        dimensions,
        "build_with_suspension",
        Mock(return_value=(uuid.UUID(int=105), empty_dimensions, [], False)),
    )
    reads = {
        "select_account": account_id,
        "_market_gaps": [],
        "_fill_close": [],
        "apply_comparison": True,
        "latest": None,
    }
    for attr, value in reads.items():
        monkeypatch.setattr(service, attr, Mock(return_value=value))
    monkeypatch.setattr(pnl_day, "account_pnl_day", calculate)

    service.build(conn, OWNER, DAY, now)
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
            conn, OWNER, account_id, DAY, at(17, 30), cash, [(Decimal(1100), at(15, 0))],
            previous_open_day
        )
    else:
        assert body["account"]["pnl_day"] is None
        assert day_gaps == ["部分持仓缺少当日收盘价，日盈亏不计算。"]
        calculate.assert_not_called()


BROKER_BASE_DAY = dt.date(2019, 12, 31)
BROKER_BASE_AT = dt.datetime.combine(BROKER_BASE_DAY, dt.time(17, 20), daily_snapshot.BEIJING)


def record_broker_snapshot(
    conn: Connection,
    account_id: uuid.UUID,
    version: int,
    stamp: dt.datetime,
    cash: int | None,
    positions: dict[str, int | None],
) -> None:
    binding = {"a": account_id, "u": OWNER, "t": stamp, "v": version, "cash": cash}
    snapshot_id = conn.execute(
        text("""
        WITH batch AS (INSERT INTO app.import_batches
          (user_id,account_id,kind,status,created_at,committed_at,snapshot_as_of)
          VALUES (:u,:a,'positions','committed',:t,:t,:t) RETURNING id)
        INSERT INTO app.broker_position_snapshots
          (account_id,import_batch_id,version_no,cash_balance,as_of,created_at)
          SELECT :a,id,:v,:cash,:t,:t FROM batch RETURNING id
        """),
        binding,
    ).scalar_one()
    for code, qty in positions.items():
        conn.execute(
            insert(broker_position_snapshot_items).values(
                snapshot_id=snapshot_id, security_code=code, quantity=qty, broker_cost_price=9
            )
        )


@pytest.fixture
def broker_pnl_world(world: Connection) -> tuple[uuid.UUID, uuid.UUID]:
    account_id = world.execute(
        insert(accounts).values(user_id=OWNER, name="虚构账户",
                                created_at=BROKER_BASE_AT).returning(accounts.c.id)
    ).scalar_one()
    holiday = DAY - dt.timedelta(days=1)
    world.execute(
        insert(trading_calendar),
        [{"date": BROKER_BASE_DAY, "is_open": True}, {"date": holiday, "is_open": False}],
    )
    _prior_bar(world, BROKER_BASE_DAY, 10, Decimal(10), BROKER_BASE_AT)
    cash_batch_id = world.execute(
        text("""
        INSERT INTO app.import_batches
          (user_id,account_id,kind,status,coverage_from,coverage_to,coverage_source,created_at,committed_at)
          VALUES (:u,:a,'cash_movements','committed',:lo,:hi,'declared',:c,:t) RETURNING id
        """),
        {"u": OWNER, "a": account_id, "lo": holiday, "hi": DAY, "c": at(17, 19), "t": at(17, 20)},
    ).scalar_one()
    return account_id, cash_batch_id


@pytest.mark.parametrize(
    ("side", "code", "base_qty", "trade_price", "stamp_tax", "cash", "assets", "pnl"),
    [
        ("buy", CODES[2], 100, 10, 0, 3995, "6195.00", "195.00"),
        ("sell", CODES[0], 200, 12, 1, 6194, "7294.00", "294.00"),
    ],
    ids=["buy", "sell"],
)
def test_report_broker_pnl_day_with_trade(
    world: Connection,
    broker_pnl_world: tuple[uuid.UUID, uuid.UUID],
    side: str,
    code: str,
    base_qty: int,
    trade_price: int,
    stamp_tax: int,
    cash: int,
    assets: str,
    pnl: str,
) -> None:
    account_id, _ = broker_pnl_world
    record_broker_snapshot(world, account_id, 1, BROKER_BASE_AT, 5000, {CODES[0]: base_qty})
    world.execute(
        text("""
        INSERT INTO app.opening_positions (account_id,security_code,quantity,cost_price,as_of_date)
          VALUES (:a,:code,:qty,9,:day)
        """),
        {"a": account_id, "code": CODES[0], "qty": base_qty, "day": BROKER_BASE_DAY},
    )
    batch, trade_id = uuid.uuid4(), uuid.uuid4()
    world.execute(insert(import_batches).values(
        id=batch, user_id=OWNER, account_id=account_id, kind="trades",
        status="committed", created_at=at(10, 0), committed_at=at(10, 1),
    ))
    trade_params = {"u": OWNER, "a": account_id, "code": code, "side": side, "price": trade_price}
    clocks = {"day": DAY, "t": at(10, 0), "c": at(10, 1)}
    world.execute(
        text("""
        INSERT INTO app.trades (user_id,account_id,security_code,side,quantity,price,commission,
          stamp_tax,cash_balance_after,trade_date,traded_at,created_at,source,
          id,import_batch_id,import_row_no,amount)
          VALUES (:u,:a,:code,:side,100,:price,5,:tax,:cash,:day,:t,:c,'import',:id,:b,1,:amt)
        """),
        {**trade_params, **clocks, "tax": stamp_tax, "cash": cash,
         "id": trade_id, "b": batch, "amt": trade_price * 100},
    )
    from app.db.tables.accounts import import_rows
    world.execute(
        insert(import_rows).values(
            batch_id=batch, row_no=1, kind="trade", status="ok", committed_trade_id=trade_id,
            normalized={"security_code": code, "side": side, "qty": "100",
                        "price": str(trade_price),
                        "_commission": "5", "_stamp_tax": str(stamp_tax), "_balance": str(cash),
                        "amount": str(trade_price * 100), "trade_date": str(DAY),
                        "trade_time": "10:00:00"},
        )
    )
    rebuild_holdings(world, account_id)
    # 重放默认盖上执行时钟，夹具将重建时间固定在历史日报可见范围内。
    world.execute(
        update(holdings).where(holdings.c.account_id == account_id).values(rebuilt_at=at(10, 1))
    )
    body = report_body(world)
    assert Decimal(body["account"]["cash"]) == Decimal(cash)
    assert body["account"]["total_assets"] == assets
    assert body["account"]["pnl_day"] == pnl
    assert all(gap["key"] != "account.pnl_day" for gap in body["gaps"])
    record_broker_snapshot(world, account_id, 2, at(9, 30), 5000, {CODES[0]: base_qty + 1})
    assert report_body(world)["account"] is None  # inconsistent morning quantity


@pytest.mark.parametrize(
    ("kind", "amount", "cash", "assets", "pnl"),
    [
        ("deposit", 10000, 15000, "16100.00", "100.00"),
        ("dividend", 30, 5030, "6130.00", "130.00"),
    ],
    ids=["deposit", "dividend"],
)
def test_report_broker_pnl_day_with_cash_movement(
    world: Connection,
    broker_pnl_world: tuple[uuid.UUID, uuid.UUID],
    kind: str,
    amount: int,
    cash: int,
    assets: str,
    pnl: str,
) -> None:
    account_id, cash_batch_id = broker_pnl_world
    record_broker_snapshot(world, account_id, 1, BROKER_BASE_AT, 5000, {CODES[0]: 100})
    record_broker_snapshot(world, account_id, 2, at(17, 20), cash, {CODES[0]: 100})
    world.execute(
        insert(cash_movements).values(
            account_id=account_id,
            import_batch_id=cash_batch_id,
            kind=kind,
            amount=amount,
            occurred_at=at(10, 0),
        )
    )
    body = report_body(world)
    assert Decimal(body["account"]["cash"]) == Decimal(cash)
    assert body["account"]["total_assets"] == assets
    assert body["account"]["pnl_day"] == pnl
    assert all(gap["key"] != "account.pnl_day" for gap in body["gaps"])


MISSING_INPUTS = [
    ("calendar", "no_source", "交易日历缺少严格上一交易日。"),
    (
        "active_licence",
        "data_licence_unavailable",
        "本人数据证书不可用，无法读取上一交易日收盘价。",
    ),
    ("base_snapshot", "user_input_missing", "缺少上一交易日持仓快照。"),
    ("base_cash", "user_input_missing", "上一交易日持仓快照缺少现金余额。"),
    ("base_quantity", "user_input_missing", "基准快照缺少持仓数量。"),
    ("base_close_licence", "no_source", "部分持仓缺少上一交易日的合格收盘价。"),
    pytest.param(
        "base_final_close",
        "no_source",
        "部分持仓缺少上一交易日的合格收盘价。",
    ),
    ("today_cash", "user_input_missing", "缺少当前现金余额。"),
    ("today_final_close", "no_source", "部分持仓缺少当日收盘价，日盈亏不计算。"),
    ("cash_coverage", "user_input_missing", "缺少窗口内完整银证流水覆盖。"),
]


@pytest.mark.parametrize(
    ("missing", "reason", "message"),
    MISSING_INPUTS,
    ids=[
        (case.values[0] if hasattr(case, "values") else case[0]).replace("_", "-")
        for case in MISSING_INPUTS
    ],
)
def test_report_broker_pnl_day_missing_input(
    world: Connection,
    broker_pnl_world: tuple[uuid.UUID, uuid.UUID],
    missing: str,
    reason: str,
    message: str,
) -> None:
    account_id, cash_batch_id = broker_pnl_world
    today_positions = {} if missing == "active_licence" else {CODES[0]: 100}
    base_positions = {CODES[0]: None} if missing == "base_quantity" else today_positions
    if missing != "base_snapshot":
        cash = None if missing == "base_cash" else 5000
        record_broker_snapshot(world, account_id, 1, BROKER_BASE_AT, cash, base_positions)
    record_broker_snapshot(
        world, account_id, 2, at(17, 20), None if missing == "today_cash" else 5000, today_positions
    )
    base_bar = update(daily_bars).where(
        daily_bars.c.code == CODES[0], daily_bars.c.trade_date == BROKER_BASE_DAY
    )
    targeted = {
        "calendar": update(trading_calendar)
        .where(trading_calendar.c.date == BROKER_BASE_DAY)
        .values(is_open=False),
        "active_licence": update(user_data_licences)
        .where(user_data_licences.c.id == LICENCE)
        .values(paused_until=at(19, 0)),
        "base_close_licence": base_bar.values(source_licence_id=uuid.UUID(int=106)),
        "base_final_close": base_bar.values(fetched_at=BROKER_BASE_AT.replace(minute=9)),
        "today_final_close": update(daily_bars)
        .where(daily_bars.c.code == CODES[0], daily_bars.c.trade_date == DAY)
        .values(fetched_at=at(17, 9)),
        "cash_coverage": update(import_batches)
        .where(import_batches.c.id == cash_batch_id)
        .values(coverage_from=None, coverage_to=None),
    }
    if missing in targeted:
        world.execute(targeted[missing])
    body = report_body(world)
    if missing == "today_cash":
        assert body["account"]["cash"] == "5000.00"
        assert body["account"]["total_assets"] == "6100.00"
    assert body["account"]["pnl_day"] is None
    assert [gap for gap in body["gaps"] if gap["key"] == "account.pnl_day"] == [
        {"key": "account.pnl_day", "reason": reason, "message": message}
    ]


def test_base_final_close_runs_without_expected_failure_or_skip() -> None:
    parametrize = next(
        mark
        for mark in test_report_broker_pnl_day_missing_input.pytestmark
        if mark.name == "parametrize"
    )
    cases = parametrize.args[1]
    case = next(
        case
        for case, case_id in zip(cases, parametrize.kwargs["ids"], strict=True)
        if case_id == "base-final-close"
    )
    assert all(mark.name not in {"xfail", "skip", "skipif"} for mark in case.marks)


VALID_SOURCE_CASES = ("timely", "withdrawal", "duplicate", "later-import-of-morning-base")
MISSING_SOURCE_CASES = [
    ("conflicting-duplicate", "inferred-only", "sibling-coverage"),
    ("late-coverage", "late-flow", "flow-after-endpoint", "flow-at-endpoint-no-balance"),
    ("late-licence", "licence-paused-at-cutoff"),
    ("late-current-close", "incomplete-current-bar", "incomplete-current-quantity"),
    ("late-base-snapshot", "intraday-base", "current-missing", "assumed-current-snapshot"),
]


@pytest.mark.parametrize(
    ("case", "expected"),
    [(name, "0.00") for name in VALID_SOURCE_CASES]
    + [(name, None) for group in MISSING_SOURCE_CASES for name in group],
)
def test_report_freezes_cash_inputs(
    world: Connection,
    broker_pnl_world: tuple[uuid.UUID, uuid.UUID],
    case: str,
    expected: str | None,
) -> None:
    account, batch = broker_pnl_world
    cash = 975 if case == "withdrawal" else 1025
    stamp = BROKER_BASE_AT.replace(hour=10) if case == "intraday-base" else BROKER_BASE_AT
    record_broker_snapshot(world, account, 1, stamp, 1000, {CODES[0]: 1})
    if case == "later-import-of-morning-base":
        record_broker_snapshot(
            world, account, 2, BROKER_BASE_AT.replace(hour=10), 700, {CODES[0]: 2}
        )
    if case != "current-missing":
        version = 3 if case == "later-import-of-morning-base" else 2
        record_broker_snapshot(world, account, version, at(17, 20), cash, {CODES[0]: 1})
    today = update(daily_bars).where(daily_bars.c.code == CODES[0], daily_bars.c.trade_date == DAY)
    world.execute(today.values(close=10))
    flow = {
        "account_id": account,
        "kind": "withdraw" if case == "withdrawal" else "deposit",
        "amount": 25,
        "dedup_key": "fixture-flow",
        "occurred_at": at(10, 0),
    }
    world.execute(insert(cash_movements).values(**flow, import_batch_id=batch))
    license_update = update(user_data_licences).where(user_data_licences.c.id == LICENCE)
    batch_update = update(import_batches).where(import_batches.c.id == batch)
    movement = update(cash_movements).where(cash_movements.c.import_batch_id == batch)
    snaps = broker_position_snapshots.c
    own = snaps.account_id == account

    def batch_for(version: int) -> Select[Any]:
        return select(snaps.import_batch_id).where(own, snaps.version_no == version)

    bad_snapshot = update(import_batches).where(import_batches.c.id.in_(batch_for(2)))
    bad_item = update(broker_position_snapshot_items).where(
        broker_position_snapshot_items.c.snapshot_id.in_(
            select(snaps.id).where(own, snaps.version_no == 2)
        )
    )
    cases = {
        "late-coverage": batch_update.values(committed_at=at(18, 1)),
        "late-flow": movement.values(occurred_at=at(18, 1)),
        "flow-after-endpoint": movement.values(occurred_at=at(17, 25)),
        "flow-at-endpoint-no-balance": movement.values(occurred_at=at(17, 20)),
        "late-current-close": today.values(fetched_at=at(17, 45)),
        "incomplete-current-bar": today.values(open=None),
        "late-base-snapshot": update(import_batches)
        .where(import_batches.c.id.in_(batch_for(1)))
        .values(committed_at=at(18, 1)),
        "assumed-current-snapshot": bad_snapshot.values(
            file_findings=[{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}], snapshot_as_of=None
        ),
        "incomplete-current-quantity": bad_item.values(quantity=None),
        "inferred-only": batch_update.values(coverage_source="inferred"),
        "late-licence": license_update.values(status_changed_at=at(17, 45)),
        "licence-paused-at-cutoff": license_update.values(paused_until=at(17, 45)),
    }
    if case in cases:
        world.execute(cases[case])
    elif case in ("duplicate", "conflicting-duplicate"):
        source = select(import_batches).where(import_batches.c.id == batch)
        original = world.execute(source).mappings().one()
        other = {**original, "id": uuid.uuid4()}
        world.execute(insert(import_batches), other)
        if case == "conflicting-duplicate":
            flow["amount"] = 26
        world.execute(insert(cash_movements).values(**flow, import_batch_id=other["id"]))
    elif case == "sibling-coverage":
        other_id = uuid.uuid4()
        world.execute(
            insert(accounts).values(
                id=other_id,
                user_id=OWNER,
                name="虚构第二账户",
                created_at=dt.datetime.now(dt.UTC) + dt.timedelta(days=1),
            )
        )
        world.execute(batch_update.values(account_id=other_id))
    body = report_body(world)
    if case in {"late-coverage", "late-flow", "late-base-snapshot", "sibling-coverage",
                "flow-after-endpoint",
                "flow-at-endpoint-no-balance", "assumed-current-snapshot", "current-missing",
                "incomplete-current-quantity"}:
        assert body["account"] is None
        assert any(g["key"] == "account" for g in body["gaps"])
        return
    assert body["account"]["pnl_day"] == expected
    assert any(g["key"] == "account.pnl_day" for g in body["gaps"]) == (expected is None)


@pytest.mark.parametrize(
    "case",
    [
        "confirmed",
        "missing-balance",
        "late-trade-commit",
        "late-trade-row",
        "wrong-owner",
        "wrong-stock",
        "wrong-currency",
        "wrong-quantity",
        "same-second",
        "ambiguous-trades",
        "late-source-flow",
        "later-flow",
        "same-second-flow",
        "wrong-close",
        "late-close",
        "sold",
        "sold-missing-balance",
        "sold-unknown-quantity",
        "sold-incomplete",
        "sold-no-licence",
    ],
)
def test_report_uses_only_corroborated_intraday_receipt(
    world: Connection, broker_pnl_world: tuple[uuid.UUID, uuid.UUID], case: str
) -> None:
    a, flow_batch = broker_pnl_world
    code = CODES[0]
    sale = case.startswith("sold")
    starting_cash = 1000 if sale else 2000
    starting_qty = 200 if sale else 0
    record_broker_snapshot(world, a, 1, BROKER_BASE_AT, starting_cash, {code: 200} if sale else {})
    morning: dict[str, int | None] = {code: 1 if case == "wrong-quantity" else starting_qty}
    if case == "sold-unknown-quantity":
        morning[code] = None
    if case == "sold-incomplete":
        morning[CODES[1]] = 100  # The empty ledger cannot explain this other holding.
    record_broker_snapshot(world, a, 2, at(10, 0), starting_cash, morning)
    if sale:
        world.execute(
            text("""INSERT INTO app.opening_positions
                (account_id,security_code,quantity,cost_price,as_of_date)
                VALUES (:a,:code,200,5,:day)"""),
            {"a": a, "code": code, "day": BROKER_BASE_DAY},
        )
        world.execute(
            update(daily_bars)
            .where(daily_bars.c.code == code, daily_bars.c.trade_date == BROKER_BASE_DAY)
            .values(open=5, high=5, low=5, close=5)
        )
    if case == "sold-no-licence":
        world.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == LICENCE)
            .values(paused_until=at(19, 0))
        )
    world.execute(
        update(broker_position_snapshots)
        .where(broker_position_snapshots.c.account_id == a)
        .values(currency="USD" if case == "wrong-currency" else "CNY")
    )
    market = update(daily_bars).where(daily_bars.c.code == code, daily_bars.c.trade_date == DAY)
    world.execute(market.values(open=5, high=5, low=5, close=5))
    if case == "wrong-close":
        world.execute(market.values(source_licence_id=uuid.UUID(int=106)))
    if case == "late-close":
        world.execute(market.values(fetched_at=at(18, 1)))
    owner = OWNER
    if case == "wrong-owner":
        owner = uuid.uuid4()
        world.execute(
            insert(users).values(
                id=owner,
                username="synthetic_receipt",
                password_hash=uuid.uuid4().hex,
                role="user",
                status="approved",
            )
        )
    stamp = at(10, 0) if case == "same-second" else at(14, 40)
    batch_id = world.execute(
        insert(import_batches)
        .values(
            user_id=owner,
            account_id=a,
            kind="trades",
            status="committed",
            created_at=at(15, 0),
            committed_at=at(18, 1) if case == "late-trade-commit" else at(15, 1),
        )
        .returning(import_batches.c.id)
    ).scalar_one()
    for n in range(2 if case == "ambiguous-trades" else 1):
        tid = uuid.uuid4()
        row = {
            "security_code": CODES[1] if case == "wrong-stock" else code,
            "side": "sell" if sale else "buy",
            "qty": "200", "price": "5", "amount": "1000",
            "_balance": None if case.endswith("missing-balance") else ("2000" if sale else "1000"),
            "trade_date": DAY.isoformat(),
            "trade_time": stamp.strftime("%H:%M:%S"),
        }
        world.execute(
            text("""INSERT INTO app.trades (id,user_id,account_id,security_code,side,
              quantity,price,amount,
              cash_balance_after,trade_date,traded_at,created_at,source,import_batch_id,import_row_no)
              VALUES (:id,:u,:a,:code,:side,200,5,1000,:cash,:day,
                      :stamp,:created,'import',:b,:n)"""),
            {
                "id": tid,
                "u": OWNER,
                "a": a,
                "code": code,
                "side": row["side"],
                "cash": row["_balance"],
                "day": DAY,
                "stamp": stamp,
                "created": at(18, 1) if case == "late-trade-row" else at(15, 1),
                "b": batch_id,
                "n": n + 1,
            },
        )
        world.execute(
            text("""INSERT INTO app.import_rows
               (batch_id,row_no,kind,status,normalized,committed_trade_id)
               VALUES (:b,:n,'trade','ok',CAST(:data AS jsonb),:id)"""),
            {"b": batch_id, "n": n + 1, "data": json.dumps(row), "id": tid},
        )
    rebuild_holdings(world, a)
    world.execute(update(holdings).where(holdings.c.account_id == a).values(rebuilt_at=at(15, 1)))
    if case in {"late-source-flow", "later-flow", "same-second-flow"}:
        if case == "late-source-flow":
            world.execute(
                update(import_batches)
                .where(import_batches.c.id == flow_batch)
                .values(committed_at=at(18, 1))
            )
        world.execute(
            insert(cash_movements).values(
                account_id=a,
                import_batch_id=flow_batch,
                amount=400,
                kind="deposit",
                occurred_at={
                    "late-source-flow": at(11, 0),
                    "later-flow": at(15, 0),
                    "same-second-flow": stamp,
                }[case],
            )
        )
    body = report_body(world)
    if case == "sold":
        summary = body["account"]
        assert summary["total_assets"] == summary["cash"] == "2000.00"
        assert Decimal(summary["position_pct"]) == 0
        assert summary["pnl_day"] == "0.00"
        assert not any(g["key"] == "account.pnl_day" for g in body["gaps"])
    elif case == "confirmed":
        summary = body["account"]
        assert [
            Decimal(summary[k]) for k in ("total_assets", "cash", "position_pct", "pnl_day")
        ] == [2000, 1000, 50, 0]
        assert not any(g["key"] == "account.pnl_day" for g in body["gaps"])
    elif case in {"wrong-close", "late-close", "sold-no-licence"}:
        # Independent broker evidence survives a price gap. P&L needs both closes.
        assert Decimal(body["account"]["cash"]) == (2000 if sale else 1000)
        assert body["account"]["pnl_day"] is None
        assert any(g["key"] == "account.pnl_day" for g in body["gaps"])
    else:
        assert body["account"] is None
        assert any(g["key"] == "account" for g in body["gaps"])
        assert any(g["key"] in {"cash", "positions.quantity", "account"}
                   and g["reason"] == "user_input_missing" for g in body["gaps"])
