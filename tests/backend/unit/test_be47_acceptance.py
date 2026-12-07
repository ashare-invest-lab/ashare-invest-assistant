"""BE-4 契约验收。每例在独立的一次性 PostgreSQL 库中使用虚构夹具。"""

# ruff: noqa: S101, PT018 -- 保留既有契约断言的写法

from __future__ import annotations

import datetime as dt
import http.client
import os
import socket
import subprocess
import sys
import uuid
from argparse import Namespace
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import Connection, create_engine, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from app.api.v1 import aggregates
from app.auth import deps
from app.common.errors import install_exception_handlers
from app.config import Settings, load_yaml_dir
from app.db.tables.accounts import accounts, holdings, trades
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata import quotes_read
from tests.backend.pg_drop_support import drop_database

API = "/api/v1"
STOCK, ETF, UNKNOWN, HELD = ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
BJ = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 6)
PREVIOUS = dt.date(2026, 11, 5)
NEXT_OPEN = dt.date(2026, 11, 9)
SAVE = dt.datetime.combine(DAY, dt.time(14), BJ)
KNOWN = SAVE - dt.timedelta(hours=1)
MISSING = "<字段缺失>"


@dataclass
class TransactionEngine:
    """让进程内 HTTP 读取夹具的未提交数据，外层事务始终回滚。"""

    conn: Connection

    def connect(self) -> AbstractContextManager[Connection]:
        return nullcontext(self.conn)


@dataclass
class World:
    conn: Connection
    http: TestClient
    owner: uuid.UUID
    account: uuid.UUID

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
            [
                {"user_id": self.owner, "security_code": code, "added_at": KNOWN}
                for code in codes
            ],
        )

    def focus(self, *codes: str) -> None:
        self.conn.execute(
            insert(user_realtime_prefs).values(user_id=self.owner, focus_codes=list(codes))
        )

    def holding(self, code: str) -> None:
        # 聚合按截至查询时点可见的虚构成交重建持仓。
        self.conn.execute(
            insert(trades).values(
                id=uuid.uuid4(),
                user_id=self.owner,
                account_id=self.account,
                security_code=code,
                trade_date=DAY,
                traded_at=KNOWN,
                created_at=KNOWN,
                epistemic_type="execution",
                side="buy",
                quantity=Decimal(10),
                price=Decimal(10),
                amount=Decimal(100),
                source="manual",
            )
        )
        self.conn.execute(
            insert(holdings).values(
                account_id=self.account,
                security_code=code,
                quantity=Decimal(10),
                avg_cost=Decimal(10),
                rebuilt_at=KNOWN,
            )
        )


def add_user(conn: Connection) -> uuid.UUID:
    owner = uuid.uuid4()
    conn.execute(
        insert(users).values(
            id=owner,
            username=f"be4_{owner.hex[:16]}",
            password_hash="synthetic",  # noqa: S106 -- 虚构用户的占位值
            role="user",
            status="approved",
            created_at=KNOWN,
        )
    )
    return owner


def _database_url() -> URL:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL", pytrace=False)
    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    if url.get_backend_name() not in {"postgres", "postgresql"} or not url.database:
        pytest.fail("AIA_TEST_DATABASE_URL 须指定 PostgreSQL 测试库", pytrace=False)
    # 防止 libpq 查询参数覆盖一次性库名。
    if "dbname" in url.query:
        pytest.fail("请在 AIA_TEST_DATABASE_URL 的路径中指定库名", pytrace=False)
    return url.set(drivername="postgresql")


@contextmanager
def _isolated_connection(repo_root: Path) -> Iterator[Connection]:
    url = _database_url()
    name = f"be47_{uuid.uuid4().hex}"
    try:
        admin = psycopg.connect(
            url.render_as_string(hide_password=False), autocommit=True, connect_timeout=5
        )
    except (psycopg.OperationalError, psycopg.ProgrammingError):
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL", pytrace=False)

    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            test_url = url.set(drivername="postgresql+psycopg", database=name).update_query_dict(
                {"connect_timeout": "5"}
            )
            migration_url = test_url.render_as_string(hide_password=False)
            config = Config(cmd_opts=Namespace(x=[f"url={migration_url}"]))
            config.set_main_option("script_location", str(repo_root / "src/backend/migrations"))
            try:
                command.upgrade(config, "head")
            except OperationalError:
                pytest.fail("无法连接或迁移 BE-4 一次性 PostgreSQL 测试库", pytrace=False)
            engine = create_engine(test_url, hide_parameters=True)
            try:
                try:
                    conn = engine.connect()
                except OperationalError:
                    pytest.fail("无法连接 BE-4 一次性 PostgreSQL 测试库", pytrace=False)
                with conn:
                    yield conn
            finally:
                engine.dispose()
        finally:
            drop_database(admin, name)


@contextmanager
def _open_world(
    conn: Connection, monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> Iterator[World]:
    def deny_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("BE-4 使用本地 ASGI 与隔离 PostgreSQL，外部网络请求禁止")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", deny_network)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", deny_network)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", deny_network)
    monkeypatch.setattr(socket, "getaddrinfo", deny_network)

    # 配置仅来自显式测试输入和公开业务 YAML。
    monkeypatch.setattr(
        Settings,
        "settings_customise_sources",
        classmethod(
            lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)
        ),
    )
    config_dir = repo_root / "config"
    settings = Settings(
        _env_file=None,
        app_env="test",
        config_dir=config_dir,
        business=load_yaml_dir(config_dir),
    )

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            if tz is None:
                return SAVE.replace(tzinfo=None)
            return SAVE.astimezone(tz)

    for module in (aggregates, quotes_read):
        monkeypatch.setattr(
            module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FixedDateTime}))
        )
    transaction = conn.begin()
    try:
        owner = add_user(conn)
        account = uuid.uuid4()
        conn.execute(
            insert(accounts).values(
                id=account,
                user_id=owner,
                name="虚构 BE-4 账户",
                created_at=KNOWN,
            )
        )
        application = FastAPI()
        install_exception_handlers(application)
        application.include_router(aggregates.router, prefix=API)
        application.dependency_overrides.update(
            {
                deps.current_auth: lambda: SimpleNamespace(user_id=owner),
                deps.get_engine: lambda: TransactionEngine(conn),
                # 进程内 HTTP 读取一次性库中同一事务的未提交种子。
                aggregates.terminal_connection: lambda: conn,
                deps.get_settings: lambda: settings,
            }
        )
        with TestClient(application) as client:
            yield World(conn, client, owner, account)
    finally:
        transaction.rollback()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> Iterator[World]:
    with (
        _isolated_connection(repo_root) as conn,
        _open_world(conn, monkeypatch, repo_root) as active,
    ):
        yield active


def calendar(world: World, *days: dt.date) -> None:
    seeds = pg_insert(trading_calendar).values(
        [{"date": day, "is_open": True} for day in days]
    )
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
        rows[code]["in_watchlist"] and rows[code]["holding"] is None
        for code in (STOCK, ETF)
    )
    actual = {code: rows[code].get("security_type", MISSING) for code in (STOCK, ETF)}
    assert actual == {STOCK: "stock", ETF: "etf"}


def test_be4_missing_master_retains_terminal_row_with_null_security_type(
    world: World,
) -> None:
    calendar(world, PREVIOUS, DAY, NEXT_OPEN)
    assert (
        world.conn.scalar(select(securities.c.code).where(securities.c.code == UNKNOWN))
        is None
    )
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

def today_focus_items(world: World) -> dict[str, Any]:
    payload = response_json(world.http.get(f"{API}/today"), 200)
    return {row["security_code"]: row for row in payload["focus"]["items"]}


def test_be4_today_focus_projects_etf_and_missing_master_security_type(world: World) -> None:
    """G-REVIEW-572 S1: GET /today focus items project row-level security_type."""
    calendar(world, PREVIOUS, DAY, NEXT_OPEN)
    world.security(ETF, "etf")
    assert (
        world.conn.scalar(select(securities.c.code).where(securities.c.code == UNKNOWN))
        is None
    )
    world.watch(ETF, UNKNOWN)
    world.focus(ETF, UNKNOWN)

    rows = today_focus_items(world)
    etf = rows[ETF]
    assert etf["in_watchlist"] and etf["holding"] is None, etf
    assert etf.get("security_type", MISSING) == "etf"

    missing = rows[UNKNOWN]
    assert missing["in_watchlist"] and missing["holding"] is None, missing
    assert "security_type" in missing, missing
    assert missing["security_type"] is None


def test_world_keeps_base_securities_counts(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path,
) -> None:
    url = _database_url().render_as_string(hide_password=False)
    with psycopg.connect(
        url, autocommit=True, connect_timeout=5, options="-c default_transaction_read_only=on"
    ) as base:
        def counts() -> dict[str, int]:
            rows = base.execute(
                "SELECT code, count(*) FROM market.securities "
                "WHERE code IN (%s, %s) GROUP BY code",
                (STOCK, ETF),
            ).fetchall()
            return dict(rows)

        before = counts()
        with (
            _isolated_connection(repo_root) as conn,
            _open_world(conn, monkeypatch, repo_root) as active,
        ):
            active.security(STOCK, "stock")
            active.security(ETF, "etf")
            assert counts() == before
        assert counts() == before


def test_worlds_can_seed_the_same_security_in_overlapping_transactions(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path,
) -> None:
    with (
        _isolated_connection(repo_root) as first_conn,
        _isolated_connection(repo_root) as second_conn,
        _open_world(first_conn, monkeypatch, repo_root) as first,
        _open_world(second_conn, monkeypatch, repo_root) as second,
    ):
        first.security(STOCK, "stock")
        # 若两次插入落在同一个库，给唯一约束等待设上限。
        second.conn.execute(text("SET LOCAL lock_timeout = '2s'"))
        second.security(STOCK, "etf")

        security_type = select(securities.c.type).where(securities.c.code == STOCK)
        assert first.conn.scalar(security_type) == "stock"
        assert second.conn.scalar(security_type) == "etf"


def test_world_fails_without_dsn(monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> None:
    monkeypatch.delenv("AIA_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    node = (
        "tests/backend/unit/test_be47_acceptance.py::"
        "test_be4_watchlist_only_stock_and_etf_have_row_security_type"
    )
    result = subprocess.run(  # noqa: S603 -- 当前解释器及固定测试节点
        [sys.executable, "-m", "pytest", "-c", "tests/pytest.ini", "-q", "--tb=short", node],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "1 error" in output, output
    assert "未设置 AIA_TEST_DATABASE_URL" in output, output
