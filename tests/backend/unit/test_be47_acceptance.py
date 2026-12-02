"""BE-4 契约验收。只在指定隔离库的回滚事务中使用虚构夹具。"""

from __future__ import annotations

import datetime as dt
import http.client
import os
import socket
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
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
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, create_engine, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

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
            password_hash="synthetic",
            role="user",
            status="approved",
            created_at=KNOWN,
        )
    )
    return owner


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, repo_root: Path) -> Iterator[World]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL 验收")
    url = make_url(dsn).set(drivername="postgresql+psycopg")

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
    engine = create_engine(
        url, hide_parameters=True, connect_args={"connect_timeout": 5}
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL")
        with conn:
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
                        deps.get_settings: lambda: settings,
                    }
                )
                with TestClient(application) as client:
                    yield World(conn, client, owner, account)
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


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


def test_reconciliation_uses_only_its_referenced_declared_snapshot(world: World) -> None:
    from app.db.tables.accounts import broker_position_snapshots as snapshots
    from app.db.tables.accounts import import_batches as batches
    from app.db.tables.accounts import reconciliation_runs as runs

    def get() -> dict[str, Any]:
        response = world.http.get(
            f"{API}/reconciliation", params={"account_id": str(world.account)}
        )
        assert response.status_code == 200
        return response.json()

    assert get()["snapshot_as_of"] is None
    conn = world.conn
    batch, snap, run = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    cutoff = KNOWN - dt.timedelta(hours=1)
    batch_stmt = insert(batches).values(
        id=batch,
        user_id=world.owner,
        account_id=world.account,
        status="committed",
        kind="positions",
        snapshot_as_of=cutoff,
        created_at=KNOWN,
        committed_at=SAVE,
    )
    snap_stmt = insert(snapshots).values(
        id=snap,
        account_id=world.account,
        import_batch_id=batch,
        as_of=cutoff,
        version_no=1,
        created_at=SAVE,
    )
    run_stmt = insert(runs).values(
        id=run,
        account_id=world.account,
        snapshot_id=snap,
        status="not_imported",
        created_at=SAVE,
    )
    conn.execute(
        insert(snapshots).values(
            id=uuid.uuid4(),
            account_id=world.account,
            as_of=SAVE,
            version_no=2,
            created_at=SAVE,
        )
    )
    with conn.begin_nested() as txn:
        conn.execute(batch_stmt)
        conn.execute(snap_stmt)
        conn.execute(run_stmt)
        result = get()
        assert dt.datetime.fromisoformat(result["as_of"]) == SAVE
        assert dt.datetime.fromisoformat(result["snapshot_as_of"]) == cutoff
        txn.rollback()

    other = uuid.uuid4()
    conn.execute(insert(accounts).values(id=other, user_id=world.owner, name="另一虚构户"))
    future = SAVE + dt.timedelta(seconds=1)
    for b, s in (
        (batch_stmt.values(snapshot_as_of=None), snap_stmt),
        (batch_stmt.values(file_findings=[{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}]), snap_stmt),
        (batch_stmt.values(account_id=other), snap_stmt),
        (batch_stmt.values(user_id=add_user(conn)), snap_stmt),
        (batch_stmt.values(kind="trades"), snap_stmt),
        (batch_stmt.values(committed_at=future), snap_stmt),
        (batch_stmt.values(committed_at=cutoff), snap_stmt),
        (batch_stmt.values(committed_at=None), snap_stmt),
        (batch_stmt.values(reverted_at=SAVE), snap_stmt),
        (batch_stmt, snap_stmt.values(account_id=other)),
        (batch_stmt, snap_stmt.values(import_batch_id=None)),
        (batch_stmt, snap_stmt.values(as_of=KNOWN)),
        (batch_stmt.values(snapshot_as_of=future), snap_stmt.values(as_of=future)),
    ):
        with conn.begin_nested() as txn:
            conn.execute(b)
            conn.execute(s)
            conn.execute(run_stmt)
            assert get() == result | {"snapshot_as_of": None}
            txn.rollback()


def test_reconciliation_separates_only_explicitly_unverified_items(world: World) -> None:
    from app.aggregates.reconciliation import read
    from app.db.tables.accounts import reconciliation_items, reconciliation_runs

    run = uuid.uuid4()
    world.conn.execute(
        insert(reconciliation_runs).values(
            id=run,
            account_id=world.account,
            status="diff",
            created_at=SAVE,
        )
    )
    for kind, diff in [
        ("quantity_mismatch", {"value": None, "verification": "unknown"}),
        ("missing_in_ours", {"value": "-100"}),
        ("cash_chain_break", {"value": None}),
    ]:
        world.conn.execute(
            insert(reconciliation_items).values(
                id=uuid.uuid4(),
                run_id=run,
                kind=kind,
                diff=diff,
                possible_causes=["合成说明"],
            )
        )
    response = world.http.get(f"{API}/reconciliation", params={"account_id": str(world.account)})
    assert response.status_code == 200
    result = response.json()
    assert result["unverified_items"] == [
        {"kind": "quantity_mismatch", "security_code": None, "name": None, "note": "合成说明"}
    ]
    assert {i["kind"]: i["important"] for i in result["items"]} == {
        "missing_in_ours": True,
        "cash_chain_break": False,
    }
    summary = read(world.conn, world.account, SAVE)
    assert (summary["diff_count"], summary["important_count"]) == (2, 1)
    assert "unverified_items" not in summary
    assert "snapshot_as_of" not in summary
