"""BE-4 / BE-7 契约验收。只在指定隔离库的回滚事务中使用虚构夹具。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import http.client
import os
import socket
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.v1 import aggregates, reviews
from app.auth import deps
from app.common.errors import install_exception_handlers
from app.config import Settings, load_yaml_dir
from app.db.tables.accounts import accounts, holdings, import_batches, trades
from app.db.tables.market import securities, trading_calendar
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots, review_versions
from app.db.tables.reviews import reviews as review_table
from app.db.tables.users import users
from app.marketdata import quotes_read
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.reviews import service as review_service
from app.risk import rc1
from app.signals.models import Evidence, RiskFlag, Stops
from app.tracking.engine import evaluate

ISOLATED_DB = "postgresql+psycopg://aia@127.0.0.1:55432/aia"
API = "/api/v1"
REVIEWS = f"{API}/reviews"
STOCK, ETF, UNKNOWN, HELD = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
BJ = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 6)
PREVIOUS = dt.date(2026, 11, 5)
NEXT_OPEN = dt.date(2026, 11, 9)
SAVE = dt.datetime.combine(DAY, dt.time(14), BJ)
KNOWN = SAVE - dt.timedelta(hours=1)
CLOSE = SAVE.replace(hour=15)
LATER = CLOSE + dt.timedelta(hours=1)
MISSING = "<字段缺失>"


@dataclass
class Clock:
    now: dt.datetime = SAVE


@dataclass
class TransactionEngine:
    """让 HTTP 读写共享夹具连接。提交请求仅关闭 savepoint，外层事务始终回滚。"""

    conn: Connection

    def connect(self) -> AbstractContextManager[Connection]:
        return nullcontext(self.conn)

    @contextmanager
    def begin(self) -> Iterator[Connection]:
        with self.conn.begin_nested():
            yield self.conn


@dataclass
class World:
    conn: Connection
    http: TestClient
    owner: uuid.UUID
    account: uuid.UUID
    clock: Clock
    settings: Settings

    def security(self, code: str, kind: str) -> None:
        self.conn.execute(
            insert(securities).values(
                code=code,
                type=kind,
                name=f"虚构证券 {code}",
                exchange="SH",
                listing_status="listed",
            )
        )

    def watch(self, *codes: str) -> None:
        self.conn.execute(
            insert(watchlist_items),
            [{"user_id": self.owner, "security_code": code, "added_at": KNOWN} for code in codes],
        )

    def trade(self, **overrides: object) -> str:
        identifier = uuid.uuid4()
        values = {
            "id": identifier,
            "user_id": self.owner,
            "account_id": self.account,
            "security_code": STOCK,
            "trade_date": DAY,
            "traded_at": KNOWN,
            "created_at": KNOWN,
            "voided_at": None,
            "epistemic_type": "execution",
            "side": "buy",
            "quantity": Decimal("10"),
            "price": Decimal("10"),
            "amount": Decimal("100"),
            "source": "import" if overrides.get("import_batch_id") else "manual",
        }
        self.conn.execute(insert(trades).values(values | overrides))
        return str(identifier)

    def batch(self, committed_at: dt.datetime | None, *, foreign_owner: bool = False) -> uuid.UUID:
        identifier = uuid.uuid4()
        owner = add_user(self.conn) if foreign_owner else self.owner
        self.conn.execute(
            insert(import_batches).values(
                id=identifier,
                user_id=owner,
                account_id=self.account,
                kind="trades",
                status="committed" if committed_at else "previewed",
                created_at=KNOWN,
                committed_at=committed_at,
            )
        )
        return identifier

    def holding(self, code: str) -> str:
        trade_id = self.trade(security_code=code)
        self.conn.execute(
            insert(holdings).values(
                account_id=self.account,
                security_code=code,
                quantity=Decimal("10"),
                avg_cost=Decimal("10"),
                rebuilt_at=KNOWN,
            )
        )
        return trade_id


def add_user(conn: Connection) -> uuid.UUID:
    owner = uuid.uuid4()
    conn.execute(
        insert(users).values(
            id=owner,
            username=f"be47_{owner.hex[:16]}",
            password_hash="synthetic",  # noqa: S106 - 虚构用户，无可用口令
            role="user",
            status="approved",
            created_at=KNOWN,
        )
    )
    return owner


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> Iterator[World]:
    assert os.environ.get("AIA_TEST_DATABASE_URL") == ISOLATED_DB, "须设置指定的 BE47 隔离库"
    engine = create_engine(ISOLATED_DB, hide_parameters=True, connect_args={"connect_timeout": 5})

    def deny_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("BE47 使用本地 ASGI 与隔离 PostgreSQL，外部网络请求禁止")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", deny_network)
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)

    # 配置仅来自显式测试输入和公开业务 YAML。
    monkeypatch.setattr(
        Settings,
        "settings_customise_sources",
        classmethod(lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)),
    )
    config_dir = repo_root / "config"
    settings = Settings(
        _env_file=None, app_env="test", config_dir=config_dir, business=load_yaml_dir(config_dir)
    )
    clock = Clock()

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            if tz is None:
                return clock.now.replace(tzinfo=None)
            return clock.now.astimezone(tz)

    for module in (aggregates, quotes_read):
        monkeypatch.setattr(
            module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FixedDateTime}))
        )
    monkeypatch.setattr(review_service, "_now", lambda: clock.now)

    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                owner = add_user(conn)
                account = uuid.uuid4()
                conn.execute(
                    insert(accounts).values(
                        id=account,
                        user_id=owner,
                        name="虚构 BE47 账户",
                        created_at=KNOWN,
                    )
                )
                application = FastAPI()
                install_exception_handlers(application)
                for router in (aggregates.router, reviews.router):
                    application.include_router(router, prefix=API)
                application.dependency_overrides.update(
                    {
                        deps.current_auth: lambda: SimpleNamespace(user_id=owner),
                        deps.get_engine: lambda: TransactionEngine(conn),
                        deps.get_settings: lambda: settings,
                        # 请求未携带幂等键，无 Redis I/O。
                        deps.get_redis: object,
                    }
                )
                with TestClient(application) as client:
                    yield World(conn, client, owner, account, clock, settings)
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def calendar(world: World, *days: dt.date) -> None:
    seeds = pg_insert(trading_calendar).values([{"date": day, "is_open": True} for day in days])
    world.conn.execute(
        seeds.on_conflict_do_update(
            index_elements=[trading_calendar.c.date], set_={"is_open": True}
        )
    )


def response_json(response: httpx.Response, status: int) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return response.json()


def terminal_rows(world: World) -> dict[str, Any]:
    payload = response_json(world.http.get(f"{API}/terminal"), 200)
    assert payload["account"]["basis"] is None, payload["account"]
    return {row["security_code"]: row for row in payload["rows"]}


def test_be4_watchlist_only_stock_and_etf_have_row_security_type(world: World) -> None:
    calendar(world, PREVIOUS, DAY, NEXT_OPEN)
    world.security(STOCK, "stock")
    world.security(ETF, "etf")
    world.watch(STOCK, ETF)

    rows = terminal_rows(world)
    assert all(
        rows[code]["in_watchlist"] and rows[code]["holding"] is None for code in (STOCK, ETF)
    )
    actual = {code: rows[code].get("security_type", MISSING) for code in (STOCK, ETF)}
    assert actual == {STOCK: "stock", ETF: "etf"}


def test_be4_missing_master_retains_terminal_row_with_null_security_type(world: World) -> None:
    calendar(world, PREVIOUS, DAY, NEXT_OPEN)
    assert world.conn.scalar(select(securities.c.code).where(securities.c.code == UNKNOWN)) is None
    world.watch(UNKNOWN)

    row = terminal_rows(world)[UNKNOWN]
    assert row["in_watchlist"], row
    assert row["holding"] is None, row
    assert row.get("security_type", MISSING) is None


def test_be4_holding_and_terminal_row_security_types_match_master(world: World) -> None:
    calendar(world, PREVIOUS, DAY, NEXT_OPEN)
    world.security(HELD, "etf")
    world.holding(HELD)

    row = terminal_rows(world)[HELD]
    actual = (row.get("security_type", MISSING), row["holding"]["security_type"])
    assert actual == ("etf", "etf")


def review_body(*identifiers: str) -> dict[str, Any]:
    return {
        "security_code": STOCK,
        "period_start": PREVIOUS.isoformat(),
        "period_end": DAY.isoformat(),
        "trade_ids": list(identifiers),
    }


def snapshot_items(world: World, version: dict[str, Any]) -> dict[str, Any]:
    return world.conn.execute(
        select(data_snapshots.c["items"]).where(
            data_snapshots.c.id == uuid.UUID(version["snapshot_id"]),
            data_snapshots.c.user_id == world.owner,
        )
    ).scalar_one()


def trade_fields(version: dict[str, Any]) -> dict[str, Any]:
    return {key: version.get(key, MISSING) for key in ("trade_ids", "excluded_trade_ids")}


def expected_fields(kept: list[str], excluded: list[str]) -> dict[str, list[str]]:
    return {"trade_ids": kept, "excluded_trade_ids": excluded}


def check_saved(
    world: World,
    version: dict[str, Any],
    kept: list[str],
    excluded: dict[str, str],
) -> None:
    items = snapshot_items(world, version)
    assert dt.datetime.fromisoformat(items["calculation_as_of"]) == world.clock.now
    actual = trade_fields(version) | {"excluded_trades": items.get("excluded_trades", MISSING)}
    expected = expected_fields(kept, list(excluded)) | {
        "excluded_trades": [
            {"trade_id": identifier, "reason": reason} for identifier, reason in excluded.items()
        ]
    }
    # 精确列表同时约束顺序、去重、互斥与每个 ID 的单一原因。
    assert actual == expected


def mixed_trades(world: World) -> tuple[list[str], list[str], dict[str, str]]:
    # 主线 CHECK 只允许 execution。这一反例只在隔离库外层回滚事务中解除 CHECK，
    # 让真实 SQL 和 HTTP 处理同一行，退出时约束和夹具一起恢复。
    world.conn.execute(text("SET LOCAL lock_timeout = '5s'"))
    world.conn.execute(
        text("ALTER TABLE app.trades DROP CONSTRAINT IF EXISTS ck_trades_epistemic_type")
    )
    visible = world.trade(created_at=SAVE, voided_at=None)
    voided = world.trade(voided_at=SAVE)
    non_execution = world.trade(epistemic_type="fact", created_at=LATER, voided_at=SAVE)
    late_and_voided = world.trade(created_at=LATER, voided_at=SAVE)
    late_execution = world.trade(traded_at=LATER)
    late_batch = world.trade(import_batch_id=world.batch(LATER))
    unproven_batch = world.trade(import_batch_id=world.batch(None))
    foreign_batch = world.trade(import_batch_id=world.batch(KNOWN, foreign_owner=True))
    missing_timestamp = world.trade(traded_at=None)
    rejected = {
        voided: "voided_by_cutoff",
        late_and_voided: "not_yet_available",
        non_execution: "not_execution",
        late_execution: "not_yet_available",
        late_batch: "not_yet_available",
        unproven_batch: "not_yet_available",
        foreign_batch: "not_yet_available",
        missing_timestamp: "not_yet_available",
    }
    incoming = [voided, visible, late_and_voided, non_execution, voided]
    incoming.extend([late_execution, late_batch, unproven_batch, foreign_batch, missing_timestamp])
    return incoming, [visible], rejected


def test_be7_group1_post_excludes_invisible_without_rejecting_voided_trade(world: World) -> None:
    world.security(STOCK, "stock")
    incoming, kept, excluded = mixed_trades(world)

    detail = response_json(world.http.post(REVIEWS, json=review_body(*incoming)), 201)
    check_saved(world, detail["current_version"], kept, excluded)


def test_be7_group1_post_all_visible_returns_empty_excluded_ids(world: World) -> None:
    world.security(STOCK, "stock")
    world.clock.now = CLOSE
    # 三个候选时点均 <= 截止，空 traded_at 的北京时间 15:00 恰等于截止。
    trade_id = world.trade(traded_at=None, import_batch_id=world.batch(KNOWN))

    detail = response_json(world.http.post(REVIEWS, json=review_body(trade_id)), 201)
    version = detail["current_version"]
    assert trade_fields(version) == expected_fields([trade_id], [])


def test_be7_group1_post_late_trade_is_removed_even_without_voided_trade(world: World) -> None:
    world.security(STOCK, "stock")
    kept = world.trade()
    late = world.trade(created_at=LATER)

    detail = response_json(world.http.post(REVIEWS, json=review_body(late, kept)), 201)
    check_saved(world, detail["current_version"], [kept], {late: "not_yet_available"})


def test_be7_group2_revise_excludes_invisible_and_preserves_previous_version(world: World) -> None:
    world.security(STOCK, "stock")
    original_trade = world.trade()
    original_late = world.trade(created_at=LATER)
    original = response_json(
        world.http.post(REVIEWS, json=review_body(original_late, original_trade)), 201
    )
    version_path = f"{REVIEWS}/{original['id']}/versions"
    incoming, kept, excluded = mixed_trades(world)

    revised = response_json(
        world.http.post(version_path, json=review_body(*incoming) | {"base_version_no": 1}), 201
    )
    old = response_json(world.http.get(f"{version_path}/1"), 200)
    assert revised["current_version_no"] == 2
    check_saved(world, revised["current_version"], kept, excluded)
    assert trade_fields(old) == trade_fields(original["current_version"])
    assert trade_fields(old) == expected_fields([original_trade], [original_late])


def seed_frozen_version(
    world: World,
    *,
    kept: list[str],
    excluded: dict[str, str],
    review_id: uuid.UUID | None = None,
    number: int = 1,
) -> uuid.UUID:
    """构造契约定义的冻结存储，供读取和下游入口独立于写接口验收。"""
    if review_id is None:
        review_id = uuid.uuid4()
        world.conn.execute(
            insert(review_table).values(
                id=review_id,
                user_id=world.owner,
                security_code=STOCK,
                period_start=PREVIOUS,
                period_end=DAY,
                created_at=world.clock.now,
            )
        )
    snapshot_id, version_id = uuid.uuid4(), uuid.uuid4()
    world.conn.execute(
        insert(data_snapshots).values(
            id=snapshot_id,
            user_id=world.owner,
            purpose="review",
            hash=snapshot_id.hex,
            created_at=world.clock.now,
            items={
                "calculation_as_of": world.clock.now.isoformat(),
                "outcome_snapshot": {"trade_ids": kept},
                "excluded_trades": [
                    {"trade_id": trade_id, "reason": reason}
                    for trade_id, reason in excluded.items()
                ],
            },
        )
    )
    world.conn.execute(
        insert(review_versions).values(
            id=version_id,
            review_id=review_id,
            version_no=number,
            trade_ids=[uuid.UUID(identifier) for identifier in kept],
            snapshot_id=snapshot_id,
            created_at=world.clock.now,
        )
    )
    world.conn.execute(
        update(review_table)
        .where(review_table.c.id == review_id)
        .values(current_version_id=version_id)
    )
    return review_id


def test_be7_group3_get_projects_frozen_versions_and_omits_field_from_summary(world: World) -> None:
    world.security(STOCK, "stock")
    later_voided = world.trade()
    later_visible = world.trade(import_batch_id=world.batch(None))
    review_id = seed_frozen_version(
        world, kept=[later_voided], excluded={later_visible: "not_yet_available"}
    )

    world.clock.now = LATER
    world.conn.execute(
        update(trades).where(trades.c.id == uuid.UUID(later_voided)).values(voided_at=LATER)
    )
    world.conn.execute(
        update(import_batches)
        .where(import_batches.c.account_id == world.account)
        .values(status="committed", committed_at=LATER)
    )
    path = f"{REVIEWS}/{review_id}"
    before_new_version = response_json(world.http.get(path), 200)
    seed_frozen_version(
        world,
        review_id=review_id,
        number=2,
        kept=[later_visible],
        excluded={later_voided: "voided_by_cutoff"},
    )

    summary_items = response_json(world.http.get(REVIEWS), 200)["items"]
    assert [item["id"] for item in summary_items] == [str(review_id)]
    detail = response_json(world.http.get(path), 200)
    versions = response_json(world.http.get(f"{path}/versions"), 200)["items"]
    assert [version["version_no"] for version in versions] == [2, 1]
    first = response_json(world.http.get(f"{path}/versions/1"), 200)
    second = response_json(world.http.get(f"{path}/versions/2"), 200)
    for summary in (summary_items[0], before_new_version, detail):
        assert "excluded_trade_ids" not in summary, summary
    actual = {
        "detail_before_v2": trade_fields(before_new_version["current_version"]),
        "detail_current": trade_fields(detail["current_version"]),
        "versions": [trade_fields(version) for version in versions],
        "version_1": trade_fields(first),
        "version_2": trade_fields(second),
    }
    old = expected_fields([later_voided], [later_visible])
    new = expected_fields([later_visible], [later_voided])
    assert actual == {
        "detail_before_v2": old,
        "detail_current": new,
        "versions": [new, old],
        "version_1": old,
        "version_2": new,
    }


def test_be7_group4_tracking_observation_and_t1_evidence_ignore_review_exclusions(
    world: World,
) -> None:
    created = dt.datetime.combine(PREVIOUS, dt.time(17), BJ)
    bar = {
        "trade_date": DAY.isoformat(),
        "open": "10",
        "high": "12",
        "low": "9",
        "close": "11",
        "amount": "1000",
        "first_seen_at": CLOSE.isoformat(),
        "is_final": True,
    }
    conclusion = {"strategy_version_id": uuid.uuid4(), "action": "buy", "security_code": STOCK}
    inputs = {
        "created": created,
        "period": 1,
        "calendar": {
            PREVIOUS: True,
            DAY: True,
            dt.date(2026, 11, 7): False,
            dt.date(2026, 11, 8): False,
            NEXT_OPEN: True,
        },
        "instrument": {
            "adjust": "none",
            "currency": "CNY",
            "price_unit": "CNY/share",
            "amount_unit": "CNY",
            "volume_unit": "share",
            "bars": [bar],
        },
        "benchmark": {"bars": [bar | {"close": "10"}]},
        "factors": [{"date": DAY.isoformat(), "value": "1", "available_at": CLOSE.isoformat()}],
        "facts": {DAY.isoformat(): {"is_suspended": False, "limit_locked_up": False}},
        "forced_hold": False,
        "now": CLOSE,
    }
    world.security(STOCK, "stock")
    trade_id = world.trade(created_at=LATER)
    review_id = seed_frozen_version(world, kept=[], excluded={trade_id: "not_yet_available"})
    before = evaluate(conclusion=conclusion, **inputs)
    hold_conclusion = conclusion | {"action": "hold"}
    hold_before = evaluate(conclusion=hold_conclusion, **inputs)

    world.clock.now = LATER
    seed_frozen_version(world, kept=[trade_id], excluded={}, review_id=review_id, number=2)
    after = evaluate(conclusion=conclusion, **inputs)
    hold_after = evaluate(conclusion=hold_conclusion, **inputs)

    assert before == after
    assert hold_before == hold_after
    assert (
        after.state,
        after.entry_at,
        after.exit_at,
        after.return_pct,
        after.direction_correct,
    ) == (
        "complete",
        CLOSE.replace(hour=9, minute=30),
        CLOSE,
        Decimal("10"),
        True,
    )
    assert after.exit_at < dt.datetime.combine(NEXT_OPEN, dt.time(9, 30), BJ)
    assert {item.key for item in hold_after.evidence} >= {"t1.is_suspended", "t1.limit_locked_down"}
    assert "t1.limit_locked_down" in {gap.key for gap in hold_after.gaps}


def test_be7_group4_rc1_buy_day_stop_time_ignores_review_exclusions(world: World) -> None:
    calendar(world, DAY, NEXT_OPEN)
    world.security(STOCK, "stock")
    trade_id = world.holding(STOCK)
    # 隔离库虚构行情，用于 RC1 收盘补判；写入随事务回滚。
    bars = [
        DailyBar(
            code=STOCK,
            trade_date=DAY,
            adj_type=adjust,
            open=Decimal("10"),
            low=Decimal("8"),
            high=Decimal("12"),
            close=Decimal("10"),
            pre_close=None,
            volume=None,
            amount=None,
            is_suspended=False,
        )
        for adjust in ("none", "qfq")
    ]
    written = upsert_daily_bars(
        world.conn, DailyBarsResult(bars=bars), source="fake", licence_id=None, fetched_at=CLOSE
    )
    assert written.inserted == len(bars), written
    world.clock.now = KNOWN - dt.timedelta(minutes=1)
    review_id = seed_frozen_version(world, kept=[], excluded={trade_id: "not_yet_available"})

    def assess() -> tuple[list[RiskFlag], list[Evidence], set[str]]:
        facts = rc1.load(
            world.conn,
            world.owner,
            world.account,
            STOCK,
            world.settings,
            at=LATER,
            stops_at=KNOWN,
            position_known=True,
        )
        assert (facts.held, facts.start) == (True, DAY)
        return rc1.assess(
            Stops(stop_loss=Decimal("9"), take_profit=Decimal("11"), time_stop_days=None),
            facts,
            LATER,
        )

    before = assess()
    world.clock.now = LATER
    # 另一份冻结输入改变复盘投影，买入账本和 RC1 截止时点保持一致。
    seed_frozen_version(
        world,
        kept=[trade_id],
        excluded={},
        review_id=review_id,
        number=2,
    )
    after = assess()

    assert before == after
    flags, evidence, gaps = after
    assert len(flags) == 1, after
    assert not gaps, after
    linked_events = {
        item.key: item.data_as_of
        for item in evidence
        if item.id in flags[0].evidence_ids and item.key.startswith("rc1.event_at:")
    }
    assert linked_events == {"rc1.event_at:stop_loss": CLOSE}
