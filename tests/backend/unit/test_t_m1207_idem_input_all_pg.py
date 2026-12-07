"""隔离 PostgreSQL 临时库验收，所有种子均为虚构夹具。

PG 覆盖九入口：plans 新建和修订、candidates 新建和修订、trades 更正、
watchlist 新增、imports confirm、restrictions 新增、accounts 新建。
每入口带键和无键各拒绝一次，并另测合法请求落库。无仅进程内的入口。
ConfirmIn 无自由文本；探测枚举 mode，合法对照提交带汉字和 emoji 的虚构预览成交。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from argparse import Namespace
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.api.v1 import accounts, candidates, imports, restrictions, trades, watchlist
from app.auth import body_order, deps
from app.common.errors import install_exception_handlers
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables import accounts as ledger
from app.db.tables import research
from app.db.tables.market import securities
from app.db.tables.membership import (
    entitlement_overrides,
    plan_entitlements,
    user_subscriptions,
)
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import user_restrictions
from app.db.tables.users import audit_logs, users
from app.plans import api as plans
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from psycopg import sql
from sqlalchemy import Table, create_engine, insert, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.sql import Select

from tests.backend.pg_drop_support import drop_database

ROOT = Path(__file__).resolve().parents[3]
TEXT = "汉字😀"
BAD_TEXT = "surrogate-probe-\ud800"
CODES = ("999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH")
DAY = dt.date(2025, 1, 2)
ROUTES = (
    "plans",
    "plan-versions",
    "candidates",
    "candidate-versions",
    "trades",
    "watchlist",
    "imports-confirm",
    "restrictions",
    "accounts",
)
PLAN_TABLES = (research.action_plans, research.plan_versions, research.plan_conditions, audit_logs)
CANDIDATE_TABLES = (
    research.research_candidates,
    research.candidate_versions,
    data_snapshots,
    research.claims,
    research.claim_links,
)
TRADE_TABLES = (ledger.trades, ledger.holdings, audit_logs)
IMPORT_TABLES = (
    *TRADE_TABLES,
    ledger.import_batches,
    ledger.import_rows,
    ledger.account_events,
    ledger.cash_movements,
    ledger.broker_position_snapshots,
    ledger.broker_position_snapshot_items,
    ledger.reconciliation_runs,
    ledger.reconciliation_items,
)


class RedisStub:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.idem_calls = 0
        self.limits: Counter[str] = Counter()

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        self.idem_calls += 1
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key: str) -> str | None:
        self.idem_calls += 1
        return self.values.get(key)

    def delete(self, key: str) -> None:
        self.idem_calls += 1
        self.values.pop(key, None)

    def register_script(self, script: str) -> Any:
        return self._limit

    def _limit(self, *, keys: list[str], args: list[object]) -> int:
        if args[0]:
            self.limits.update(keys)
        return 0


@pytest.fixture(scope="module")
def isolated_pg() -> Iterator[Engine]:
    raw = os.environ.get("AIA_TEST_DATABASE_URL") or os.environ.get("TT41_DATABASE_URL")
    if not raw:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL 或 TT41_DATABASE_URL")
    try:
        base = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.skip("测试 PostgreSQL DSN 格式无效")
    if base.drivername.split("+", 1)[0] not in {"postgresql", "postgres"}:
        pytest.skip("测试 DSN 必须指向 PostgreSQL")

    # 清除优先于路径的 dbname，确保迁移和夹具写入仅使用隔离库。
    base = base.difference_update_query(["dbname"]).update_query_dict({"connect_timeout": "3"})
    admin_url = base.set(drivername="postgresql", database="postgres")
    try:
        admin = psycopg.connect(admin_url.render_as_string(hide_password=False), autocommit=True)
    except (psycopg.OperationalError, psycopg.ProgrammingError):
        pytest.skip("无法连接环境变量指定的测试 PostgreSQL")

    name = f"m1207_idem_{uuid.uuid4().hex}"
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            isolated = base.set(drivername="postgresql+psycopg", database=name)
            config = Config(str(ROOT / "src" / "backend" / "alembic.ini"))
            config.cmd_opts = Namespace(x=[f"url={isolated.render_as_string(hide_password=False)}"])
            command.upgrade(config, "head")
            engine = create_engine(isolated, hide_parameters=True)
            try:
                with engine.begin() as conn:
                    conn.execute(
                        insert(securities),
                        [
                            {
                                "code": code,
                                "type": "stock",
                                "name": "虚构证券",
                                "exchange": "SH",
                                "listing_status": "listed",
                            }
                            for code in CODES
                        ],
                    )
                yield engine
            finally:
                engine.dispose()
        finally:
            drop_database(admin, name)


@pytest.fixture(scope="module")
def settings() -> Settings:
    # 仅读仓库的公开业务 YAML。model_construct 避免运行读取环境或密钥文件的配置来源。
    business = BusinessConfig.model_validate(load_yaml_dir(ROOT / "config"))
    return Settings.model_construct(app_env="test", business=business)


def _post(client: TestClient, path: str, body: dict[str, Any], *, key: bool = False) -> Response:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = "m1207-pg-idem-input"
    return client.post(
        "/api/v1" + path,
        content=json.dumps(body, ensure_ascii=True).encode("ascii"),
        headers=headers,
    )


@dataclass(frozen=True)
class Scenario:
    path: str
    body: dict[str, Any]
    field: str
    tables: tuple[Table, ...]
    stored_text: Select[Any]
    added_table: Table
    success: int = 201


def _plan(client: TestClient, route: str, owner: uuid.UUID) -> Scenario:
    body = {"security_code": CODES[0], "action": "buy", "rationale": TEXT}
    path, field, version = "/plans", "rationale", 1
    if route == "plan-versions":
        seed = _post(client, path, body | {"rationale": "初稿"})
        assert seed.status_code == 201, seed.text
        path, field, version = f"/plans/{seed.json()['id']}/versions", "change_reason", 2
        body |= {"base_version_no": 1, "change_reason": TEXT}
    versions = research.plan_versions
    heads = select(research.action_plans.c.id).where(research.action_plans.c.user_id == owner)
    stored = select(versions.c[field]).where(
        versions.c.plan_id.in_(heads), versions.c.version_no == version
    )
    return Scenario(path, body, field, PLAN_TABLES, stored, versions)


def _candidate(client: TestClient, route: str, owner: uuid.UUID) -> Scenario:
    path, field, version = "/candidates", "thesis", 1
    body = {
        "security_code": CODES[1],
        "origin": "manual",
        "thesis": TEXT,
        "conditions_to_hold": [],
    }
    if route == "candidate-versions":
        seed = _post(client, path, body | {"thesis": "初稿"})
        assert seed.status_code == 201, seed.text
        path, field, version = (f"/candidates/{seed.json()['id']}/versions", "decision_reason", 2)
        body = {
            "base_version_no": 1,
            "decision": "continue",
            "decision_reason": TEXT,
            "conditions_to_hold": [],
        }
    versions = research.candidate_versions
    stored = select(versions.c[field]).where(
        versions.c.created_by == owner, versions.c.version_no == version
    )
    return Scenario(path, body, field, CANDIDATE_TABLES, stored, versions)


def _ledger(engine: Engine, route: str, owner: uuid.UUID) -> Scenario:
    account_id, source_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(insert(ledger.accounts).values(id=account_id, user_id=owner, name="虚构账户"))
        if route == "trades":
            conn.execute(
                insert(ledger.trades).values(
                    id=source_id,
                    account_id=account_id,
                    user_id=owner,
                    security_code=CODES[2],
                    side="buy",
                    quantity=100,
                    price=1,
                    trade_date=DAY,
                    source="manual",
                )
            )
        else:
            conn.execute(
                insert(ledger.import_batches).values(
                    id=source_id,
                    account_id=account_id,
                    user_id=owner,
                    kind="trades",
                    status="previewed",
                )
            )
            conn.execute(
                insert(ledger.import_rows).values(
                    batch_id=source_id,
                    row_no=1,
                    kind="trade",
                    status="ok",
                    dedup_status="new",
                    dedup_key="synthetic-trade",
                    normalized={
                        "security_code": CODES[2],
                        "trade_date": DAY.isoformat(),
                        "side": "buy",
                        "qty": "100",
                        "price": "1",
                        "_trade_no": TEXT,
                    },
                )
            )
    if route == "trades":
        body = {
            "account_id": str(account_id),
            "security_code": CODES[2],
            "trade_date": DAY.isoformat(),
            "side": "buy",
            "qty": "100",
            "price": "1",
            "corrects_trade_id": str(source_id),
            "reason": TEXT,
        }
        stored = select(ledger.trades.c.void_reason).where(ledger.trades.c.id == source_id)
        return Scenario("/trades", body, "reason", TRADE_TABLES, stored, ledger.trades)
    body = {"mode": "all", "acknowledge_warnings": True}
    stored = select(ledger.trades.c.broker_trade_no).where(
        ledger.trades.c.import_batch_id == source_id
    )
    return Scenario(
        f"/imports/{source_id}/confirm", body, "mode", IMPORT_TABLES, stored, ledger.trades, 200
    )


def _scenario(client: TestClient, engine: Engine, route: str, owner: uuid.UUID) -> Scenario:
    if route in {"plans", "plan-versions"}:
        return _plan(client, route, owner)
    if route in {"candidates", "candidate-versions"}:
        return _candidate(client, route, owner)
    if route in {"trades", "imports-confirm"}:
        return _ledger(engine, route, owner)
    if route == "watchlist":
        table = research.watchlist_items
        stored = select(table.c.note).where(table.c.user_id == owner)
        return Scenario(
            "/watchlist",
            {"security_code": CODES[3], "note": TEXT},
            "note",
            (
                table,
                entitlement_overrides,
                plan_entitlements,
                user_subscriptions,
                user_realtime_prefs,
            ),
            stored,
            table,
        )
    if route == "restrictions":
        body = {
            "kind": "blocklist",
            "target_type": "security",
            "target_id": CODES[4],
            "reason": TEXT,
        }
        stored = select(user_restrictions.c.reason).where(user_restrictions.c.user_id == owner)
        return Scenario(
            "/restrictions", body, "reason", (user_restrictions,), stored, user_restrictions
        )
    stored = select(ledger.accounts.c.name).where(ledger.accounts.c.user_id == owner)
    return Scenario(
        "/accounts",
        {"alias": TEXT, "broker_name": TEXT},
        "alias",
        (ledger.accounts, audit_logs),
        stored,
        ledger.accounts,
    )


@pytest.fixture
def http(
    isolated_pg: Engine, settings: Settings, route: str
) -> Iterator[tuple[TestClient, RedisStub, Scenario]]:
    owner = uuid.uuid4()
    with isolated_pg.begin() as conn:
        conn.execute(
            insert(users).values(
                id=owner,
                username=f"m1207_{owner.hex[:24]}",
                password_hash="synthetic-password-hash",
                role="user",
                status="approved",
            )
        )
    app = FastAPI()
    install_exception_handlers(app)
    body_order.install(app)
    for api in (plans, candidates, trades, watchlist, imports, restrictions, accounts):
        app.include_router(api.router, prefix="/api/v1")
    redis = RedisStub()
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(
                user_id=owner, user=SimpleNamespace(role="user")
            ),
            deps.get_engine: lambda: isolated_pg,
            deps.get_redis: lambda: redis,
            deps.get_settings: lambda: settings,
        }
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        setup = _scenario(client, isolated_pg, route, owner)
        # 新建种子头可经过路由限流，开始观测前清空该虚构 Redis 的种子状态。
        redis.limits.clear()
        yield client, redis, setup


def _rows(engine: Engine, tables: tuple[Table, ...]) -> dict[str, list[Any]]:
    with engine.connect() as conn:
        return {
            table.fullname: conn.execute(select(table).order_by(*table.primary_key.columns)).all()
            for table in tables
        }


# 在 59a554ea 真 PG 实跑：这四个入口带键与无键均未满足验收（详见报告）。
# 按 2026-12-07 架构裁定，这些已声明字段必须返回精确路径，不接受 body 回退。
PG_EXPECTED_FAILURES = {
    "candidates": "/candidates thesis",
    "candidate-versions": "/candidates/{id}/versions decision_reason",
    "watchlist": "/watchlist note",
    "restrictions": "/restrictions reason",
}
REJECT_ROUTES = [
    pytest.param(
        route,
        marks=pytest.mark.xfail(
            strict=True, reason=f"待实现 T-M1207-BE-IDEM-INPUT-ALL：{PG_EXPECTED_FAILURES[route]}"
        ),
    )
    if route in PG_EXPECTED_FAILURES
    else route
    for route in ROUTES
]


@pytest.mark.parametrize("route", REJECT_ROUTES)
@pytest.mark.parametrize("key", [True, False], ids=["with-key", "no-key"])
def test_rejected_request_leaves_pg_and_redis_unchanged(
    isolated_pg: Engine, http: tuple[TestClient, RedisStub, Scenario], key: bool
) -> None:
    client, redis, case = http
    before = _rows(isolated_pg, case.tables)
    response = _post(client, case.path, case.body | {case.field: BAD_TEXT}, key=key)
    after = _rows(isolated_pg, case.tables)
    assert {name: len(rows) for name, rows in after.items()} == {
        name: len(rows) for name, rows in before.items()
    }
    assert after == before
    rendered = response.content.decode("utf-8")
    assert response.status_code == 400, rendered
    assert "surrogate-probe-" not in rendered
    assert r"\ud800" not in rendered.lower()
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert {"field": case.field, "issue": "string_unicode"} in error["details"]["fields"]
    assert redis.values == {}
    assert redis.idem_calls == 0
    assert redis.limits == {}


@pytest.mark.parametrize("route", ROUTES)
def test_valid_request_persists_unicode(
    isolated_pg: Engine, http: tuple[TestClient, RedisStub, Scenario]
) -> None:
    client, redis, case = http
    table_name = case.added_table.fullname
    before = _rows(isolated_pg, (case.added_table,))
    response = _post(client, case.path, case.body, key=True)
    assert response.status_code == case.success, response.text
    after = _rows(isolated_pg, (case.added_table,))
    assert len(after[table_name]) == len(before[table_name]) + 1
    with isolated_pg.connect() as conn:
        assert conn.execute(case.stored_text).scalar_one() == TEXT
    assert [json.loads(record)["s"] for record in redis.values.values()] == [case.success]
