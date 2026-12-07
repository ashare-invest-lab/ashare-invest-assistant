"""Tracking finality through run_one with fictional rows in an isolated PG."""

from __future__ import annotations

import datetime as dt
import os
import socket
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal

import pytest
from app.db.tables.accounts import accounts
from app.db.tables.market import daily_bars, minute_bars, trading_calendar
from app.db.tables.realtime import suggestion_threads, suggestion_tracking, suggestions
from app.db.tables.reviews import data_snapshots
from app.db.tables.strategy import strategies, strategy_instances, strategy_versions
from app.db.tables.users import users
from app.marketdata.daily_finality import BEIJING, final_at
from app.tracking import service
from app.tracking.models import Result
from sqlalchemy import Connection, RowMapping, create_engine, insert, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError

STOCK = "999991.SH"
BENCHMARK = "000300.SH"
CREATED_DAY = dt.date(2041, 5, 6)
DUE = CREATED_DAY + dt.timedelta(days=1)
RETRY_DAY = DUE + dt.timedelta(days=1)


def at(day: dt.date, clock: str) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(clock), BEIJING)


@pytest.fixture
def conn(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    try:
        url = make_url(dsn)
    except ArgumentError:
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    if url.get_backend_name() != "postgresql":
        pytest.fail("AIA_TEST_DATABASE_URL 须指向隔离 PG", pytrace=False)
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        connect_args={"connect_timeout": 3},
        hide_parameters=True,
    )
    try:
        try:
            connection = engine.connect()
        except OperationalError:
            pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG", pytrace=False)
        with connection, connection.begin() as transaction:
            inspector = inspect(connection)
            for table in (
                users,
                accounts,
                strategies,
                strategy_versions,
                strategy_instances,
                data_snapshots,
                suggestion_threads,
                suggestions,
                suggestion_tracking,
                trading_calendar,
                daily_bars,
                minute_bars,
            ):
                if not inspector.has_table(table.name, schema=table.schema):
                    pytest.skip(f"隔离 PG 缺少已迁移的表 {table.fullname}")

            def deny_network(*_args: object) -> None:
                raise AssertionError("tracking must use the existing test connection")

            monkeypatch.setattr(socket.socket, "connect", deny_network)
            monkeypatch.setattr(socket.socket, "connect_ex", deny_network)
            try:
                yield connection
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


@dataclass(frozen=True)
class TrackingCase:
    conn: Connection
    owner: uuid.UUID
    suggestion: uuid.UUID


@pytest.fixture
def case(conn: Connection) -> TrackingCase:
    owner, account, strategy, version, instance, generation, thread, suggestion = (
        uuid.uuid4() for _ in range(8)
    )
    created = at(CREATED_DAY, "18:00")
    conn.execute(
        insert(users).values(
            id=owner,
            username="be_rd1_" + owner.hex[:16],
            password_hash=uuid.uuid4().hex,
            role="user",
            status="approved",
        )
    )
    conn.execute(
        insert(accounts).values(id=account, user_id=owner, name="BE-RD-1 synthetic")
    )
    conn.execute(
        insert(strategies).values(id=strategy, key=strategy.hex, name="synthetic")
    )
    conn.execute(
        insert(strategy_versions).values(
            id=version,
            strategy_id=strategy,
            version_no=1,
            config={},
            config_hash=version.hex,
        )
    )
    conn.execute(
        insert(strategy_instances).values(
            id=instance,
            user_id=owner,
            account_id=account,
            strategy_version_id=version,
            scope="account",
            origin="user",
            created_at=created,
        )
    )
    generation_body = {
        "schema_version": "tb75-suggestion-input-v1",
        "input": {
            "conclusions": [
                {
                    "strategy_version_id": str(version),
                    "instance_id": str(instance),
                    "signal": {
                        "snapshot_id": str(generation),
                        "proposed_action": "buy",
                    },
                }
            ]
        },
    }
    observation_body = {
        "schema_version": service.OBS_SCHEMA,
        "instruments": {
            STOCK: {
                "factors": [
                    {
                        "date": CREATED_DAY.isoformat(),
                        "available_at": created.isoformat(),
                        "value": "1",
                    }
                ],
                "facts": {
                    DUE.isoformat(): {
                        "available_at": at(DUE, "15:00").isoformat(),
                        "values": {"is_suspended": False, "limit_locked_up": False},
                    }
                },
            }
        },
    }
    conn.execute(
        insert(data_snapshots),
        [
            {
                "id": identifier,
                "user_id": owner,
                "purpose": purpose,
                "items": body,
                "hash": service.digest(body),
                "created_at": created_at,
            }
            for identifier, purpose, body, created_at in (
                (generation, "suggestion", generation_body, created),
                (uuid.uuid4(), "report", observation_body, at(DUE, "15:00")),
            )
        ],
    )
    conn.execute(
        insert(suggestion_threads).values(id=thread, user_id=owner, security_code=STOCK)
    )
    conn.execute(
        insert(suggestions).values(
            id=suggestion,
            thread_id=thread,
            user_id=owner,
            security_code=STOCK,
            seq_no=1,
            origin="daily_batch",
            data_status="partial",
            snapshot_id=generation,
            created_at=created,
        )
    )
    conn.execute(
        insert(trading_calendar),
        [{"date": day, "is_open": True} for day in (CREATED_DAY, DUE, RETRY_DAY)],
    )
    return TrackingCase(conn, owner, suggestion)


def bar(conn: Connection, code: str, day: dt.date, fetched_at: dt.datetime) -> None:
    # Direct seed for the rollback-only isolated test DB, with fictional prices.
    conn.execute(
        insert(daily_bars).values(
            code=code,
            trade_date=day,
            adj_type="none",
            open=100,
            high=110,
            low=100,
            close=110,
            volume=100,
            amount=11000,
            is_suspended=False,
            source="fake",
            fetched_at=fetched_at,
        )
    )


def track(case: TrackingCase, now: dt.datetime) -> RowMapping:
    service.run_one(case.conn, case.owner, case.suggestion, now)
    snapshot = (
        case.conn.execute(
            select(data_snapshots, suggestion_tracking.c.computed_at)
            .join(
                suggestion_tracking,
                suggestion_tracking.c.snapshot_id == data_snapshots.c.id,
            )
            .where(
                suggestion_tracking.c.suggestion_id == case.suggestion,
                suggestion_tracking.c.horizon_days == 1,
                data_snapshots.c.user_id == case.owner,
            )
        )
        .mappings()
        .one()
    )
    assert snapshot["hash"] == service.digest(snapshot["items"])
    return snapshot


def result_for(snapshot: RowMapping) -> Result:
    (result,) = snapshot["items"]["results"]
    return Result.model_validate(result)


def test_tracking_instrument_marks_early_bar_not_final(case: TrackingCase) -> None:
    fetched = at(DUE, "16:00")
    bar(case.conn, STOCK, DUE, fetched)
    snapshot = track(case, at(DUE, "18:00"))
    (raw,) = snapshot["items"]["raw_stock"]["bars"]
    assert raw["trade_date"] == DUE.isoformat()
    assert dt.datetime.fromisoformat(raw["first_seen_at"]) == fetched
    assert raw["is_final"] is False


def test_tracking_early_stock_endpoint_yields_unavailable(case: TrackingCase) -> None:
    bar(case.conn, STOCK, DUE, at(DUE, "16:00"))
    bar(case.conn, BENCHMARK, DUE, final_at(DUE))
    result = result_for(track(case, at(DUE, "18:00")))

    assert result.state == "unavailable"
    assert result.return_pct is None
    assert "qfq_prices_or_factors" in {gap.key for gap in result.gaps}


def test_tracking_early_stock_endpoint_yields_unavailable_then_recomputes_complete(
    case: TrackingCase,
) -> None:
    # Leave the endpoint key free for a late final bar; the neighbor cannot supply it.
    bar(case.conn, STOCK, CREATED_DAY, at(CREATED_DAY, "16:00"))
    bar(case.conn, BENCHMARK, DUE, final_at(DUE))
    first = track(case, at(DUE, "18:00"))
    result = result_for(first)
    assert result.state == "unavailable"
    assert "qfq_prices_or_factors" in {gap.key for gap in result.gaps}

    retry_at = at(RETRY_DAY, "18:00")
    bar(case.conn, STOCK, DUE, at(RETRY_DAY, "17:30"))
    second = track(case, retry_at)
    result = result_for(second)
    assert result.state == "complete"
    assert result.return_pct == Decimal(10)
    assert "qfq_prices_or_factors" not in {gap.key for gap in result.gaps}
    assert dt.datetime.fromisoformat(second["items"]["as_of"]) == retry_at
    (previous,) = second["items"]["history"]
    assert previous["hash"] == first["hash"]


def test_tracking_early_benchmark_endpoint_gives_benchmark_prices_gap(
    case: TrackingCase,
) -> None:
    bar(case.conn, STOCK, DUE, final_at(DUE))
    bar(case.conn, BENCHMARK, DUE, at(DUE, "16:00"))
    result = result_for(track(case, at(DUE, "18:00")))

    assert result.state == "complete"
    assert result.return_pct == Decimal(10)
    assert result.benchmark_return_pct is None
    assert result.excess_pct is None
    assert result.direction_correct is None
    assert "benchmark_prices" in {gap.key for gap in result.gaps}


def test_tracking_frozen_complete_not_rewritten(case: TrackingCase) -> None:
    bar(case.conn, STOCK, DUE, final_at(DUE))
    first = track(case, at(DUE, "18:00"))
    result = result_for(first)
    assert result.state == "complete"
    assert "benchmark_prices" in {gap.key for gap in result.gaps}

    bar(case.conn, BENCHMARK, DUE, at(DUE, "18:30"))
    second = track(case, at(DUE, "19:00"))
    assert second["id"] == first["id"]
    assert second["computed_at"] == first["computed_at"]
    assert second["hash"] == first["hash"]
    assert second["items"]["results"] == first["items"]["results"]


def test_tracking_final_row_1710_boundary_inclusive(case: TrackingCase) -> None:
    bar(case.conn, STOCK, CREATED_DAY, at(CREATED_DAY, "17:09:59.999999"))
    bar(case.conn, STOCK, DUE, at(DUE, "17:10:00"))
    snapshot = track(case, at(DUE, "18:00"))

    assert {
        row["trade_date"]: row["is_final"]
        for row in snapshot["items"]["raw_stock"]["bars"]
    } == {CREATED_DAY.isoformat(): False, DUE.isoformat(): True}
