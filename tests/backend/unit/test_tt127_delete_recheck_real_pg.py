"""HTTP DELETE 重查验收。所有播种数据均为虚构，且只写入每例独立的临时 PostgreSQL 库。"""

from __future__ import annotations

import datetime as dt
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.auth.deps import AuthContext, current_auth, get_redis
from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.market import securities
from app.db.tables.signals import (
    candidate_signal_events,
    candidate_signals,
    non_executable_reasons,
    reason_status_events,
    user_restrictions,
)
from app.db.tables.strategy import strategies, strategy_versions
from app.db.tables.users import users
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, insert, inspect, select
from sqlalchemy.engine import make_url

API = "/api/v1/restrictions"
SECURITY_CODE = "999991.SH"


class MemoryRedis:
    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._lock = threading.Lock()

    def set(
        self, key: str, value: str, *, nx: bool = False, ex: int | None = None
    ) -> bool:
        del ex
        with self._lock:
            if nx and key in self._values:
                return False
            self._values[key] = value
            return True

    def get(self, key: str) -> str | None:
        with self._lock:
            return self._values.get(key)

    def delete(self, key: str) -> None:
        with self._lock:
            self._values.pop(key, None)


@pytest.fixture
def isolated_pg(repo_root: Path) -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL") or os.environ.get("TT41_DATABASE_URL")
    if not dsn:
        pytest.fail("未设置隔离 PostgreSQL 测试入口")

    base_url = make_url(dsn)
    if base_url.port == 55432:
        pytest.fail("隔离 PostgreSQL 用例需要可自建库的入口，不能使用共享 55432")
    admin_url = base_url.set(
        drivername="postgresql", database=base_url.database or "postgres"
    )
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False),
            autocommit=True,
            connect_timeout=5,
        )
    except psycopg.OperationalError:
        pytest.fail("隔离 PostgreSQL 测试入口无法连接", pytrace=False)

    database_name = "t_m1206_test_584_" + uuid.uuid4().hex
    database = sql.Identifier(database_name)
    isolated_url = base_url.set(drivername="postgresql+psycopg", database=database_name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            config = Config(str(repo_root / "src/backend/alembic.ini"))
            config.cmd_opts = SimpleNamespace(
                x=[f"url={isolated_url.render_as_string(hide_password=False)}"]
            )
            command.upgrade(config, "head")
            engine = create_engine(isolated_url, hide_parameters=True)
            try:
                inspector = inspect(engine)
                for table in (
                    users,
                    securities,
                    strategies,
                    strategy_versions,
                    user_restrictions,
                    candidate_signals,
                    non_executable_reasons,
                    candidate_signal_events,
                    reason_status_events,
                ):
                    assert inspector.has_table(table.name, schema=table.schema), (
                        f"隔离 PostgreSQL 缺表 {table.fullname}"
                    )
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(database))
            assert admin.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (database_name,)
            ).fetchone() is None


@dataclass(frozen=True)
class World:
    engine: Engine
    client: TestClient
    user_id: uuid.UUID
    version_id: uuid.UUID


@pytest.fixture
def world(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[World]:
    user_id = uuid.uuid4()
    strategy_id = uuid.uuid4()
    version_id = uuid.uuid4()
    with isolated_pg.begin() as conn:
        conn.execute(
            insert(users).values(
                id=user_id,
                username=f"tt127_recheck_{user_id.hex[:12]}",
                password_hash=f"synthetic-{user_id.hex}",
                role="user",
                status="approved",
            )
        )
        conn.execute(
            insert(securities).values(
                code=SECURITY_CODE,
                type="stock",
                name="T-T127 虚构证券",
                exchange="SH",
                board="main",
                listing_status="listed",
            )
        )
        conn.execute(
            insert(strategies).values(
                id=strategy_id,
                key="tt127_recheck_synthetic",
                name="T-T127 虚构策略",
                owner_user_id=user_id,
            )
        )
        conn.execute(
            insert(strategy_versions).values(
                id=version_id,
                strategy_id=strategy_id,
                version_no=1,
                config={},
                config_hash="synthetic-config-hash",
            )
        )

    dsn = isolated_pg.url.render_as_string(hide_password=False)
    # app.main 在导入时也会构造应用，配置来源使用本例的空目录。
    with monkeypatch.context() as patch:
        patch.setenv("SECRETS_DIR", str(tmp_path))
        patch.delenv("DATA_LICENCE_SEAL_PUBLIC_KEYS", raising=False)
        patch.delenv("DATA_LICENCE_SEAL_PRIVATE_KEYS", raising=False)
        from app.main import create_app

        app = create_app(
            Settings(_env_file=None, database_url=SecretStr(dsn), app_env="test")
        )

    app.dependency_overrides[current_auth] = lambda: AuthContext(
        user=SimpleNamespace(id=user_id, status="approved", role="user"),
        session=SimpleNamespace(),
    )
    redis = MemoryRedis()
    app.dependency_overrides[get_redis] = lambda: redis
    client = TestClient(app)
    try:
        yield World(isolated_pg, client, user_id, version_id)
    finally:
        client.close()
        engine_for(dsn).dispose()


def _seed_blocklist(world: World, created_at: dt.datetime) -> uuid.UUID:
    with world.engine.begin() as conn:
        return conn.execute(
            insert(user_restrictions)
            .values(
                user_id=world.user_id,
                kind="blocklist",
                target_type="security",
                target_id=SECURITY_CODE,
                created_at=created_at,
            )
            .returning(user_restrictions.c.id)
        ).scalar_one()


def _seed_blocked_candidate(
    world: World, created_at: dt.datetime
) -> tuple[uuid.UUID, uuid.UUID]:
    with world.engine.begin() as conn:
        signal_id = conn.execute(
            insert(candidate_signals)
            .values(
                user_id=world.user_id,
                strategy_version_id=world.version_id,
                security_code=SECURITY_CODE,
                horizon="short",
                proposed_action="buy",
                rule_refs=[
                    {
                        "rule_id": "synthetic-rule",
                        "role": "entry",
                        "dimension": "technical",
                        "passed": True,
                        "evidence_ids": ["synthetic-evidence"],
                    }
                ],
                evidence=[{"id": "synthetic-evidence", "provider": "system"}],
                counter_evidence=[{"text": "虚构反证"}],
                invalidation=[{"text": "虚构失效条件"}],
                model_refs=[],
                created_at=created_at,
                state="blocked",
                state_changed_at=created_at,
            )
            .returning(candidate_signals.c.id)
        ).scalar_one()
        reason_id = conn.execute(
            insert(non_executable_reasons)
            .values(
                signal_id=signal_id,
                user_id=world.user_id,
                code="BLOCKLISTED",
                status="active",
                detected_at=created_at,
            )
            .returning(non_executable_reasons.c.id)
        ).scalar_one()
    return signal_id, reason_id


def test_tt127_delete_releases_reason_and_signal_on_real_pg(world: World) -> None:
    created_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    restriction_id = _seed_blocklist(world, created_at - dt.timedelta(minutes=1))
    signal_id, reason_id = _seed_blocked_candidate(world, created_at)

    response = world.client.delete(f"{API}/{restriction_id}")

    assert response.status_code == 200, response.text
    recheck = response.json()["recheck"]
    assert str(reason_id) in recheck["released_reason_ids"]
    assert str(reason_id) not in recheck["remaining_reason_ids"]
    with world.engine.connect() as conn:
        removed_at = conn.execute(
            select(user_restrictions.c.removed_at).where(
                user_restrictions.c.id == restriction_id
            )
        ).scalar_one()
        assert removed_at is not None
        reason = conn.execute(
            select(non_executable_reasons).where(
                non_executable_reasons.c.id == reason_id
            )
        ).one()
        assert reason.status == "released"
        assert reason.released_by == "system"
        assert reason.release_evidence["restriction_id"] == str(restriction_id)
        signal_state = conn.execute(
            select(candidate_signals.c.state).where(candidate_signals.c.id == signal_id)
        ).scalar_one()
        assert signal_state == "released"


def test_tt127_delete_keeps_reason_covered_by_other_restriction_on_real_pg(
    world: World,
) -> None:
    created_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
    restriction_id = _seed_blocklist(world, created_at - dt.timedelta(minutes=2))
    other_id = _seed_blocklist(world, created_at - dt.timedelta(minutes=1))
    signal_id, reason_id = _seed_blocked_candidate(world, created_at)

    response = world.client.delete(f"{API}/{restriction_id}")

    assert response.status_code == 200, response.text
    recheck = response.json()["recheck"]
    assert str(reason_id) in recheck["remaining_reason_ids"]
    assert str(reason_id) not in recheck["released_reason_ids"]
    with world.engine.connect() as conn:
        removals = dict(
            conn.execute(
                select(user_restrictions.c.id, user_restrictions.c.removed_at).where(
                    user_restrictions.c.id.in_([restriction_id, other_id])
                )
            ).all()
        )
        assert removals[restriction_id] is not None
        assert removals[other_id] is None
        reason = conn.execute(
            select(non_executable_reasons).where(
                non_executable_reasons.c.id == reason_id
            )
        ).one()
        assert reason.status == "active"
        assert reason.released_at is None
        signal_state = conn.execute(
            select(candidate_signals.c.state).where(candidate_signals.c.id == signal_id)
        ).scalar_one()
        assert signal_state == "blocked"
