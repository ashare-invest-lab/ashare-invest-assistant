"""用隔离 PostgreSQL 临时库和虚构夹具验证复盘请求被拒后无新增行。"""

from __future__ import annotations

import json
import os
import uuid
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import create_engine, func, insert, select
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError

from app.api.v1 import reviews as api
from app.auth import body_order, deps
from app.common.errors import install_exception_handlers
from app.db.tables.market import securities
from app.db.tables.reviews import review_versions, reviews
from app.db.tables.users import users
from tests.backend.pg_drop_support import drop_database

CODE = "999991.SH"
OWNER = uuid.UUID(int=1207)
REVIEWS = "/api/v1/reviews"


class RedisStub:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.set_calls = 0

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
        self.set_calls += 1
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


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

    # DSN 查询参数中的 dbname 优先于路径，清除它以确保迁移和写入只走临时库。
    base = base.difference_update_query(["dbname"]).update_query_dict({"connect_timeout": "3"})
    admin_url = base.set(drivername="postgresql", database="postgres")
    try:
        admin = psycopg.connect(admin_url.render_as_string(hide_password=False), autocommit=True)
    except (psycopg.OperationalError, psycopg.ProgrammingError):
        pytest.skip("无法连接环境变量指定的测试 PostgreSQL")

    name = f"m1207_{uuid.uuid4().hex}"
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            isolated = base.set(drivername="postgresql+psycopg", database=name)
            ini = Path(__file__).resolve().parents[3] / "src" / "backend" / "alembic.ini"
            config = Config(str(ini))
            config.cmd_opts = Namespace(x=[f"url={isolated.render_as_string(hide_password=False)}"])
            command.upgrade(config, "head")
            engine = create_engine(isolated, hide_parameters=True)
            try:
                with engine.begin() as conn:
                    conn.execute(
                        insert(users).values(
                            id=OWNER,
                            username="m1207_fixture",
                            password_hash="synthetic-password-hash",  # noqa: S106 - 虚构夹具
                            role="user",
                            status="approved",
                        )
                    )
                    conn.execute(
                        insert(securities).values(
                            code=CODE,
                            type="stock",
                            name="虚构复盘证券",
                            exchange="SH",
                            listing_status="listed",
                        )
                    )
                yield engine
            finally:
                engine.dispose()
        finally:
            drop_database(admin, name)


def _counts(engine: Engine) -> tuple[int, int]:
    with engine.connect() as conn:
        review_count = conn.execute(select(func.count()).select_from(reviews)).scalar_one()
        version_count = conn.execute(select(func.count()).select_from(review_versions)).scalar_one()
    return review_count, version_count


@pytest.mark.parametrize("revise", [False, True], ids=["create", "revise"])
@pytest.mark.parametrize("with_key", [False, True], ids=["no-key", "with-key"])
def test_rejects_surrogate_without_writing(
    isolated_pg: Engine, revise: bool, with_key: bool
) -> None:
    app = FastAPI()
    install_exception_handlers(app)
    body_order.install(app)
    app.include_router(api.router, prefix="/api/v1")
    redis = RedisStub()
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(user_id=OWNER),
            deps.get_engine: lambda: isolated_pg,
            deps.get_redis: lambda: redis,
        }
    )
    body = {"security_code": CODE, "period_start": "2025-01-02", "period_end": "2025-01-03"}
    headers = {"Content-Type": "application/json"}
    if with_key:
        headers["Idempotency-Key"] = "m1207-pg-surrogate"

    with TestClient(app, raise_server_exceptions=False) as client:
        path = REVIEWS
        payload: dict[str, object] = {**body, "tags": ["\ud800"]}
        if revise:
            before_seed = _counts(isolated_pg)
            created = client.post(REVIEWS, json=body)
            assert created.status_code == 201, created.text
            assert _counts(isolated_pg) == (before_seed[0] + 1, before_seed[1] + 1)
            path = f"{REVIEWS}/{created.json()['id']}/versions"
            payload["base_version_no"] = 1

        before = _counts(isolated_pg)
        response = client.post(
            path, content=json.dumps(payload, ensure_ascii=True), headers=headers
        )
        assert _counts(isolated_pg) == before
        assert response.status_code == 400, response.text
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR"
        assert {"field": "tags.0", "issue": "string_unicode"} in error["details"]["fields"]
        assert redis.set_calls == 0
