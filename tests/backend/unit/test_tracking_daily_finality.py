"""BE-RD-1：tracking 按终值计算 is_final（G-ARCH-1710-READERS §3）。"""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, create_engine, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine, RowMapping, make_url

from app.db.tables.accounts import accounts
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import suggestion_threads, suggestion_tracking, suggestions
from app.db.tables.reviews import data_snapshots
from app.db.tables.strategy import strategies, strategy_instances, strategy_versions
from app.db.tables.users import users
from app.tracking import service

BEIJING = ZoneInfo("Asia/Shanghai")
STOCK = "999991.SH"
# run_one 把基准代码写死为 000300.SH，本夹具只向该键写入虚构 OHLC，不用真实指数数据。
BENCHMARK = "000300.SH"
CREATED_DAY = dt.date(2041, 5, 9)
DUE_DAY = dt.date(2041, 5, 10)
OPEN_DAYS = (CREATED_DAY, DUE_DAY, dt.date(2041, 5, 13))
CREATED = dt.datetime.combine(CREATED_DAY, dt.time(17, 0), BEIJING)
EARLY = dt.datetime.combine(DUE_DAY, dt.time(16, 0), BEIJING)
FINAL = dt.datetime.combine(DUE_DAY, dt.time(17, 10), BEIJING)
RUN_AT = dt.datetime.combine(DUE_DAY, dt.time(17, 30), BEIJING)
LATE_FINAL = dt.datetime.combine(DUE_DAY + dt.timedelta(days=1), dt.time(9), BEIJING)
RECOMPUTE_AT = LATE_FINAL + dt.timedelta(minutes=1)


def calendar() -> dict[dt.date, bool]:
    days = {CREATED_DAY + dt.timedelta(days=offset): False for offset in range(5)}
    for day in OPEN_DAYS:
        days[day] = True
    return days


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    database_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL 验收")
    url = make_url(database_url).set(drivername="postgresql+psycopg")
    engine = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        yield engine
    finally:
        engine.dispose()


class World:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn
        self.owner = uuid.uuid4()
        self.suggestion = uuid.uuid4()
        self._seed()

    def _seed(self) -> None:
        account, thread, generation = (uuid.uuid4() for _ in range(3))
        strategy, version, instance = (uuid.uuid4() for _ in range(3))
        self.conn.execute(
            insert(users).values(
                id=self.owner,
                username="fin0_" + self.owner.hex[:16],
                password_hash=uuid.uuid4().hex,
                role="user",
                status="approved",
            )
        )
        self.conn.execute(insert(accounts).values(id=account, user_id=self.owner, name="虚构账户"))
        self.conn.execute(insert(strategies).values(id=strategy, key=strategy.hex, name="虚构策略"))
        self.conn.execute(
            insert(strategy_versions).values(
                id=version,
                strategy_id=strategy,
                version_no=1,
                config={},
                config_hash=version.hex,
            )
        )
        self.conn.execute(
            insert(strategy_instances).values(
                id=instance,
                user_id=self.owner,
                account_id=account,
                strategy_version_id=version,
                scope="account",
                origin="user",
                created_at=CREATED,
            )
        )
        conclusions = [
            {
                "strategy_version_id": str(version),
                "instance_id": str(instance),
                "signal": {"snapshot_id": str(generation), "proposed_action": "buy"},
            }
        ]
        body = {"schema_version": "tb75-suggestion-input-v1", "input": {"conclusions": conclusions}}
        self.conn.execute(
            insert(data_snapshots).values(
                id=generation,
                user_id=self.owner,
                purpose="suggestion",
                items=body,
                hash=service.digest(body),
                created_at=CREATED,
            )
        )
        self.conn.execute(
            insert(suggestion_threads).values(id=thread, user_id=self.owner, security_code=STOCK)
        )
        self.conn.execute(
            insert(suggestions).values(
                id=self.suggestion,
                thread_id=thread,
                user_id=self.owner,
                security_code=STOCK,
                seq_no=1,
                origin="daily_batch",
                data_status="partial",
                snapshot_id=generation,
                created_at=CREATED,
            )
        )
        for day, is_open in calendar().items():
            self.conn.execute(
                pg_insert(trading_calendar)
                .values(date=day, is_open=is_open)
                .on_conflict_do_update(index_elements=["date"], set_={"is_open": is_open})
            )
        self._observe(RUN_AT)

    def _observe(self, when: dt.datetime) -> None:
        body = {
            "schema_version": service.OBS_SCHEMA,
            "instruments": {
                STOCK: {
                    "factors": [
                        {
                            "date": CREATED_DAY.isoformat(),
                            "available_at": CREATED.isoformat(),
                            "value": "1",
                        }
                    ],
                    "facts": {
                        DUE_DAY.isoformat(): {
                            "available_at": when.isoformat(),
                            "values": {
                                "is_suspended": False,
                                "limit_locked_up": False,
                                "limit_locked_down": False,
                            },
                        }
                    },
                }
            },
        }
        self.conn.execute(
            insert(data_snapshots).values(
                id=uuid.uuid4(),
                user_id=self.owner,
                purpose="report",
                items=body,
                hash=service.digest(body),
                created_at=when,
            )
        )

    def bar(self, code: str, fetched: dt.datetime, close: str = "101") -> None:
        # 仅在隔离 PostgreSQL 事务中直写虚构行情，结束后回滚。
        price = Decimal(close)
        self.conn.execute(
            pg_insert(daily_bars)
            .values(
                code=code,
                trade_date=DUE_DAY,
                adj_type="none",
                open="100",
                high="103",
                low="99",
                close=price,
                volume=100,
                amount=10000,
                source="fake",
                is_suspended=False,
                fetched_at=fetched,
            )
            .on_conflict_do_update(
                index_elements=["code", "trade_date", "adj_type"],
                set_={
                    "open": "100",
                    "high": "103",
                    "low": "99",
                    "close": price,
                    "volume": 100,
                    "amount": 10000,
                    "source": "fake",
                    "is_suspended": False,
                    "fetched_at": fetched,
                },
            )
        )

    def run(self, when: dt.datetime = RUN_AT) -> tuple[RowMapping, dict[str, Any]]:
        service.run_one(self.conn, self.owner, self.suggestion, when)
        row = self.conn.execute(
            select(suggestion_tracking).where(
                suggestion_tracking.c.suggestion_id == self.suggestion,
                suggestion_tracking.c.horizon_days == 1,
            )
        ).one()
        snapshot = self.conn.execute(
            select(data_snapshots).where(data_snapshots.c.id == row._mapping["snapshot_id"])
        ).one()
        body = snapshot._mapping["items"]
        assert snapshot._mapping["hash"] == service.digest(body)
        return row._mapping, body


@pytest.fixture
def world(db_engine: Engine) -> Iterator[World]:
    with db_engine.connect() as conn:
        transaction = conn.begin()
        try:
            yield World(conn)
        finally:
            transaction.rollback()


def _due_bar(payload: dict[str, Any], fetched: dt.datetime, close: str) -> dict[str, Any]:
    bars = [bar for bar in payload["bars"] if bar["trade_date"] == DUE_DAY.isoformat()]
    assert len(bars) == 1, "到期行须留在 bars 里作留证"
    (bar,) = bars
    assert dt.datetime.fromisoformat(bar["first_seen_at"]) == fetched
    assert Decimal(bar["close"]) == Decimal(close)
    return bar


def test_tracking_instrument_marks_early_bar_not_final(world: World) -> None:
    world.bar(STOCK, EARLY)
    payload = service.instrument(world.conn, STOCK, DUE_DAY, RUN_AT)
    assert _due_bar(payload, EARLY, "101")["is_final"] is False


def test_tracking_final_row_1710_boundary_inclusive(world: World) -> None:
    world.bar(STOCK, FINAL)
    payload = service.instrument(world.conn, STOCK, DUE_DAY, RUN_AT)
    assert _due_bar(payload, FINAL, "101")["is_final"] is True
    early = FINAL - dt.timedelta(microseconds=1)
    before_final = service.instrument(world.conn, STOCK, DUE_DAY, early)
    assert all(bar["trade_date"] != DUE_DAY.isoformat() for bar in before_final["bars"])

    world.bar(STOCK, early)
    payload = service.instrument(world.conn, STOCK, DUE_DAY, RUN_AT)
    assert _due_bar(payload, early, "101")["is_final"] is False


def test_tracking_early_stock_endpoint_yields_unavailable_then_recomputes_complete(
    world: World,
) -> None:
    world.bar(STOCK, EARLY, close="100.25")
    world.bar(BENCHMARK, FINAL, close="100.5")
    row, body = world.run()
    initial_snapshot_id = row["snapshot_id"]
    result = body["results"][0]
    assert result["state"] == "unavailable"
    assert any(gap["key"] == "qfq_prices_or_factors" for gap in result["gaps"])
    assert result["return_pct"] is None
    assert _due_bar(body["raw_stock"], EARLY, "100.25")["is_final"] is False
    assert row["status"] == "pending"
    assert dt.datetime.fromisoformat(body["as_of"]) == RUN_AT

    # 跨过首次观测的同日日末上限，确保只有使用新截点才能看到终值。
    world.bar(STOCK, LATE_FINAL)
    row, body = world.run(RECOMPUTE_AT)
    result = body["results"][0]
    assert result["state"] == "complete"
    assert Decimal(result["return_pct"]) == Decimal(1)
    assert all(gap["key"] != "qfq_prices_or_factors" for gap in result["gaps"])
    assert _due_bar(body["raw_stock"], LATE_FINAL, "101")["is_final"] is True
    assert dt.datetime.fromisoformat(body["as_of"]) == RECOMPUTE_AT
    assert row["status"] == "done"
    assert row["snapshot_id"] != initial_snapshot_id


def test_tracking_early_benchmark_endpoint_gives_benchmark_prices_gap(world: World) -> None:
    world.bar(STOCK, FINAL)
    world.bar(BENCHMARK, EARLY, close="100.5")
    row, body = world.run()
    result = body["results"][0]
    assert Decimal(result["return_pct"]) == Decimal(1)
    assert result["benchmark_return_pct"] is None
    assert result["excess_pct"] is None
    assert result["direction_correct"] is None
    assert any(gap["key"] == "benchmark_prices" for gap in result["gaps"])
    # 契约 §1 第 5 条：标的收益可算时 complete，即使缺基准也不因此保持 unavailable。
    assert result["state"] == "complete"
    assert row["status"] == "done"
    assert _due_bar(body["raw_benchmark"], EARLY, "100.5")["is_final"] is False

    world.bar(BENCHMARK, LATE_FINAL, close="100.5")
    later_row, later_body = world.run(RECOMPUTE_AT)
    assert later_row["snapshot_id"] == row["snapshot_id"]
    assert later_body == body


def test_tracking_frozen_complete_not_rewritten(world: World) -> None:
    world.bar(STOCK, FINAL)
    world.bar(BENCHMARK, FINAL, close="100.5")
    first_row, first_body = world.run()
    first_result = first_body["results"][0]
    assert first_result["state"] == "complete"
    assert Decimal(first_result["return_pct"]) == Decimal(1)
    assert Decimal(first_result["benchmark_return_pct"]) == Decimal("0.5")
    snapshot_id = first_row["snapshot_id"]
    stored_hash = world.conn.execute(
        select(data_snapshots.c.hash).where(data_snapshots.c.id == snapshot_id)
    ).scalar_one()

    revised_at = RUN_AT + dt.timedelta(minutes=1)
    world.bar(STOCK, revised_at, close="102")
    world.bar(BENCHMARK, revised_at, close="101.5")
    later = revised_at + dt.timedelta(minutes=1)
    for code, close in ((STOCK, "102"), (BENCHMARK, "101.5")):
        payload = service.instrument(world.conn, code, DUE_DAY, later)
        assert _due_bar(payload, revised_at, close)["is_final"] is True

    second_row, second_body = world.run(later)
    assert second_row["snapshot_id"] == snapshot_id
    assert second_body["results"] == first_body["results"]
    assert (
        world.conn.execute(
            select(data_snapshots.c.hash).where(data_snapshots.c.id == snapshot_id)
        ).scalar_one()
        == stored_hash
    )
