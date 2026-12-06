"""T-T127：禁投冷静期页的真实 HTTP / 隔离 PostgreSQL 验收。

数据库只播种虚构用户和证券。限制项、证券名称、删除重查均经真实
SQLAlchemy PostgreSQL 连接和 HTTP 路由。换账号用真实会话 Cookie 走认证依赖，
其余用例在应用边界注入虚构的已批准用户。
"""

from __future__ import annotations

import datetime as dt
import os
import threading
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.auth.deps import AuthContext, current_auth, get_redis, get_session_store
from app.auth.sessions import SESSION_COOKIE, SessionStore
from app.config import Settings
from app.db.tables.market import securities
from app.db.tables.signals import (
    candidate_signals,
    non_executable_reasons,
    user_restrictions,
)
from app.db.tables.strategy import strategies, strategy_versions
from app.db.tables.users import users
from app.main import create_app
from app.signals.execution import condition
from app.signals.service import release_due_schedule_reasons
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, insert, select, text
from sqlalchemy.engine import make_url

UTC = dt.UTC
API = "/api/v1/restrictions"
REASONS_API = "/api/v1/non-executable-reasons"
SAME_TEMPLATE = "SAME_TEMPLATE_COOLDOWN"


class MemoryRedis:
    """只替代本测试的 Redis 资源，限制记录仍走隔离 PostgreSQL。"""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._lock = threading.Lock()

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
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


@dataclass
class World:
    engine: Any
    client: TestClient
    user_id: uuid.UUID
    named_code: str
    missing_code: str


def _settings(pg_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=SecretStr(pg_url),
        redis_url="redis://127.0.0.1:1/0",
        app_env="test",
        app_master_key=SecretStr("T-T127 synthetic test master key only 0001"),
        session_cookie_secure=False,
    )


@pytest.fixture(scope="session")
def tt127_pg_url() -> str:
    """从 CI 与本地验收共用的环境变量读取隔离 PG 的基准 DSN。"""
    database_url = os.environ.get("AIA_TEST_DATABASE_URL") or os.environ.get("TT41_DATABASE_URL")
    if not database_url:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL 或 TT41_DATABASE_URL，跳过 PostgreSQL 验收")
    return database_url


@pytest.fixture()
def world(tt127_pg_url: str) -> Iterator[World]:
    base_url = make_url(tt127_pg_url)
    database_name = "tt127_" + uuid.uuid4().hex
    source_database = base_url.database
    if not source_database:
        raise RuntimeError("pg_url must include a source database")
    admin_url = base_url.set(drivername="postgresql")
    admin = psycopg.connect(
        admin_url.render_as_string(hide_password=False),
        autocommit=True,
    )
    created = False
    engine: Any | None = None
    client: TestClient | None = None
    app: Any | None = None
    try:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        created = True
        isolated_url = base_url.set(database=database_name)
        assert isolated_url.database == database_name, "T-T127 必须写入独立临时库"
        repo_root = Path(__file__).resolve().parents[3]
        alembic_config = Config(str(repo_root / "src/backend/alembic.ini"))
        alembic_config.cmd_opts = SimpleNamespace(
            x=[f"url={isolated_url.render_as_string(hide_password=False)}"]
        )
        command.upgrade(alembic_config, "head")
        engine = create_engine(
            isolated_url.set(drivername="postgresql+psycopg"), hide_parameters=True
        )
        user_id = uuid.uuid4()
        named_code = f"600{uuid.uuid4().hex[:3]}.SH"
        missing_code = f"600{uuid.uuid4().hex[:3]}.SH"
        with engine.begin() as conn:
            conn.execute(
                insert(users).values(
                    id=user_id,
                    username=f"tt127_{user_id.hex[:12]}",
                    password_hash="synthetic-password-hash",
                    display_name="T-T127 虚构用户",
                    role="user",
                    status="approved",
                )
            )
            conn.execute(
                insert(securities).values(
                    code=named_code,
                    type="stock",
                    name="T-T127 虚构证券",
                    exchange="SH",
                    board="main",
                    listing_status="listed",
                )
            )

        settings = _settings(isolated_url.render_as_string(hide_password=False))
        app = create_app(settings)
        app.dependency_overrides[current_auth] = lambda: AuthContext(
            user=SimpleNamespace(id=user_id, status="approved", role="user"),
            session=SimpleNamespace(),
        )
        redis = MemoryRedis()
        app.dependency_overrides[get_redis] = lambda: redis
        client = TestClient(app, raise_server_exceptions=False)
        yield World(engine, client, user_id, named_code, missing_code)
    finally:
        if client is not None:
            client.close()
        if app is not None:
            app.dependency_overrides.clear()
        if engine is not None:
            engine.dispose()
        if created:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(database_name)
                )
            )
        admin.close()


def _seed_restriction(
    world: World,
    *,
    owner: uuid.UUID | None = None,
    kind: str = "blocklist",
    target_id: str | None = None,
    until: dt.datetime | None = None,
    created_at: dt.datetime | None = None,
) -> uuid.UUID:
    identifier = uuid.uuid4()
    values: dict[str, Any] = {
        "id": identifier,
        "user_id": owner or world.user_id,
        "kind": kind,
        "target_type": "security",
        "target_id": target_id or world.named_code,
        "until": until,
    }
    if created_at is not None:
        values["created_at"] = created_at
    with world.engine.begin() as conn:
        conn.execute(insert(user_restrictions).values(**values))
    return identifier


def _error(response: Any) -> dict[str, Any]:
    assert response.headers.get("content-type", "").startswith("application/json")
    body = response.json()
    assert "error" in body
    return body["error"]


def _seed_same_template_reasons(
    world: World, owner: uuid.UUID, codes: list[str],
) -> list[tuple[str, str, dt.datetime]]:
    """在本用例自建的隔离库播种虚构候选及其活跃原因，返回分页顺序。"""
    detected_at = dt.datetime.now(UTC)
    expiry = detected_at.replace(hour=7, minute=0, second=0, microsecond=0)
    template, version = uuid.uuid4(), uuid.uuid4()
    rule = {
        "rule_id": "R1", "snippet_id": None, "snippet_version": None, "role": "entry",
        "dimension": "technical", "passed": True, "value": 1,
        "threshold": "f.close_qfq > 0", "evidence_ids": ["fictional"],
    }
    evidence = {
        "id": "fictional", "key": "f.close_qfq", "value": 1, "unit": None, "provider": "system",
        "endpoint": None, "data_as_of": detected_at.isoformat(),
        "fetched_at": detected_at.isoformat(), "epistemic_type": "hypothesis",
    }
    explanation = {"text": "虚构候选", "expr": None, "evidence_ids": ["fictional"]}
    rows = []
    with world.engine.begin() as conn:
        conn.execute(insert(securities), [
            {
                "code": code, "type": "stock", "name": f"虚构证券 {code}",
                "exchange": "SH", "board": "main", "listing_status": "listed",
            }
            for code in sorted(set(codes))
        ])
        conn.execute(insert(strategies).values(
            id=template, key=str(template), owner_user_id=owner, name="虚构策略",
        ))
        conn.execute(insert(strategy_versions).values(
            id=version, strategy_id=template, version_no=1, config={}, config_hash=str(version),
        ))
        ordered_ids = sorted(uuid.uuid4() for _ in codes)
        for index, (reason_id, code) in enumerate(zip(ordered_ids, codes, strict=True)):
            signal_id = uuid.uuid4()
            at = expiry + dt.timedelta(days=index + 1)
            conn.execute(insert(candidate_signals).values(
                id=signal_id, created_at=detected_at, user_id=owner, strategy_version_id=version,
                security_code=code, state="blocked", proposed_action="buy", horizon="short",
                rule_refs=[rule], evidence=[evidence], counter_evidence=[explanation],
                invalidation=[explanation], model_refs=[],
            ))
            conn.execute(insert(non_executable_reasons).values(
                id=reason_id, user_id=owner, signal_id=signal_id, code=SAME_TEMPLATE,
                detected_at=detected_at, release_condition=condition(SAME_TEMPLATE, at=at),
                check_on=["schedule"], next_check_at=at,
            ))
            rows.append((str(reason_id), code, at))
    return list(reversed(rows))


def test_same_template_reason_http_default_cursor_and_limit(world: World) -> None:
    expected = _seed_same_template_reasons(
        world, world.user_id, ["999992.SH"] + ["999991.SH"] * 50,
    )
    params = {"status": "active", "code": SAME_TEMPLATE}
    first = world.client.get(REASONS_API, params=params)
    assert first.status_code == 200
    first_page = first.json()
    assert len(first_page["items"]) == 50
    cursor = first_page["next_cursor"]
    assert isinstance(cursor, str) and cursor

    second = world.client.get(REASONS_API, params={**params, "cursor": cursor})
    assert second.status_code == 200
    second_page = second.json()
    assert second_page["next_cursor"] is None
    second_item, = second_page["items"]
    assert second_item["security_code"] == "999992.SH"
    assert second_item["name"] == "虚构证券 999992.SH"

    all_items = first_page["items"] + second_page["items"]
    assert [
        (item["id"], item["security_code"], dt.datetime.fromisoformat(item["release_condition"]["at"]))
        for item in all_items
    ] == expected
    for item in all_items:
        assert item["code"] == SAME_TEMPLATE
        assert item["status"] == "active"
        release = item["release_condition"]
        assert (release["kind"], release["check_on"], release["machine_checkable"]) == (
            "time", ["schedule"], True,
        )

    at_limit = world.client.get(REASONS_API, params={**params, "limit": 200})
    assert at_limit.status_code == 200
    assert at_limit.json() == {"items": all_items, "next_cursor": None}
    above_limit = world.client.get(REASONS_API, params={**params, "limit": 201})
    assert above_limit.status_code == 400
    assert _error(above_limit)["code"] == "VALIDATION_ERROR"


def test_switch_account_isolates_http_restrictions_and_reason_cursors(world: World) -> None:
    first_owner, second_owner = world.user_id, uuid.uuid4()
    with world.engine.begin() as conn:
        conn.execute(insert(users).values(
            id=second_owner, username=f"tt127_{second_owner.hex[:12]}",
            password_hash="synthetic-password-hash", display_name="T-T127 虚构用户 B",
            role="user", status="approved",
        ))

    # Keep the real SessionStore and current_auth, replacing only Redis storage.
    memory = MemoryRedis()
    redis = Mock()
    redis.get.side_effect = memory.get
    redis.pipeline.return_value.set.side_effect = memory.set
    store = SessionStore(redis, idle_ttl_s=60, absolute_ttl_s=120)
    world.client.app.dependency_overrides.pop(current_auth)
    world.client.app.dependency_overrides[get_session_store] = lambda: store
    assert world.client.get(REASONS_API).status_code == 401

    first_codes = ["999991.SH", "999992.SH"]
    second_codes = ["999993.SH", "999994.SH"]
    first_reasons = {
        row[0] for row in _seed_same_template_reasons(world, first_owner, first_codes)
    }
    second_reasons = {
        row[0] for row in _seed_same_template_reasons(world, second_owner, second_codes)
    }
    first_restrictions = {
        str(_seed_restriction(world, target_id=code)) for code in first_codes
    }
    second_restrictions = {
        str(_seed_restriction(world, owner=second_owner, target_id=code)) for code in second_codes
    }
    first_token, _ = store.create(str(first_owner))
    second_token, _ = store.create(str(second_owner))
    first_detail = f"{REASONS_API}/{min(first_reasons)}"
    world.client.cookies.set(SESSION_COOKIE, first_token)
    own_detail = world.client.get(first_detail)
    assert own_detail.status_code == 200
    assert own_detail.json()["id"] in first_reasons

    routes = (
        (API, {}, first_restrictions, second_restrictions),
        (REASONS_API, {}, first_reasons, second_reasons),
        (REASONS_API, {"code": SAME_TEMPLATE}, first_reasons, second_reasons),
    )
    for path, filters, first_ids, second_ids in routes:
        params = {**filters, "limit": 1}
        world.client.cookies.set(SESSION_COOKIE, first_token)
        first_page = world.client.get(path, params=params)
        assert first_page.status_code == 200
        first_item, = first_page.json()["items"]
        assert first_item["id"] in first_ids
        first_cursor = first_page.json()["next_cursor"]
        assert first_cursor

        world.client.cookies.set(SESSION_COOKIE, second_token)
        foreign_page = world.client.get(path, params={**params, "cursor": first_cursor})
        assert foreign_page.status_code == 400
        assert _error(foreign_page)["code"] == "INVALID_CURSOR"
        own_page = world.client.get(path, params=params)
        assert own_page.status_code == 200
        own_item, = own_page.json()["items"]
        own_cursor = own_page.json()["next_cursor"]
        assert own_cursor
        own_next = world.client.get(path, params={**params, "cursor": own_cursor})
        assert own_next.status_code == 200
        next_item, = own_next.json()["items"]
        assert own_next.json()["next_cursor"] is None
        assert {own_item["id"], next_item["id"]} == second_ids

    different_code = world.client.get(REASONS_API, params={"code": "COOLING_OFF"})
    assert different_code.status_code == 200
    assert different_code.json() == {"items": [], "next_cursor": None}
    assert world.client.get(first_detail).status_code == 404


def test_cooling_off_requires_timezone_and_future_until(world: World) -> None:
    missing = world.client.post(
        API,
        json={"kind": "cooling_off", "target_type": "security", "target_id": world.named_code},
    )
    assert missing.status_code == 400
    missing_error = _error(missing)
    assert missing_error["code"] == "VALIDATION_ERROR"
    assert missing_error["details"] == {
        "fields": [{"field": "until", "issue": "required_for_kind"}]
    }

    past = world.client.post(
        API,
        json={
            "kind": "cooling_off",
            "target_type": "security",
            "target_id": world.named_code,
            "until": (dt.datetime.now(UTC) - dt.timedelta(seconds=2)).isoformat(),
        },
    )
    assert past.status_code == 400
    past_error = _error(past)
    assert past_error["code"] == "VALIDATION_ERROR"
    assert past_error["details"] == {"fields": [{"field": "until", "issue": "must_be_future"}]}


@pytest.mark.parametrize("first_long,premature", [(False, False), (True, False), (False, True)])
def test_overlapping_legacy_cooling_reasons_use_admission_time(
    world: World, first_long: bool, premature: bool,
) -> None:
    """Legacy admission saved just the first deadline, in unspecified row order."""
    code = "999991.SH"
    start = dt.datetime.now(UTC) - dt.timedelta(minutes=3)
    short, long = start + dt.timedelta(minutes=1), start + dt.timedelta(hours=1)
    template, version, sid, rid = (uuid.uuid4() for _ in range(4))
    with world.engine.begin() as conn:
        conn.execute(insert(securities).values(
            code=code, type="stock", name="fictional", exchange="SH", board="main",
            listing_status="listed",
        ))
        conn.execute(insert(strategies).values(
            id=template, key=str(template), owner_user_id=world.user_id, name="fictional",
        ))
        conn.execute(insert(strategy_versions).values(
            id=version, strategy_id=template, version_no=1, config={}, config_hash=str(version),
        ))
        refs = ["fictional-evidence"]
        explanation = [{"text": "fixture", "expr": None, "evidence_ids": refs}]
        conn.execute(insert(candidate_signals).values(
            id=sid, created_at=start, user_id=world.user_id, strategy_version_id=version,
            security_code=code, state="released" if premature else "blocked",
            proposed_action="buy", horizon="short",
            rule_refs=[{"rule_id": "R1", "snippet_id": None, "snippet_version": None,
                        "role": "entry", "dimension": "technical", "passed": True, "value": 5,
                        "threshold": "f.close_qfq > 0", "evidence_ids": refs}],
            evidence=[{"id": refs[0], "key": "f.close_qfq", "value": 5, "unit": None,
                       "provider": "system", "endpoint": None, "data_as_of": start.isoformat(),
                       "fetched_at": start.isoformat(), "epistemic_type": "hypothesis"}],
            counter_evidence=explanation, invalidation=explanation, model_refs=[],
        ))
        first = long if first_long else short
        conn.execute(insert(non_executable_reasons).values(
            id=rid, user_id=world.user_id, signal_id=sid, code="COOLING_OFF",
            detected_at=start, release_condition=condition("COOLING_OFF", at=first),
            status="released" if premature else "active",
            released_at=short if premature else None, next_check_at=None if premature else first,
        ))
    for end in ([long, short] if first_long else [short, long]):
        item = _seed_restriction(world, kind="cooling_off", target_id=code, created_at=start, until=end)
        if end == long:
            longest = item
    _seed_restriction(world, kind="cooling_off", target_id=code,
                      created_at=short, until=long + dt.timedelta(days=1))
    if premature:
        path = "/api/v1/non-executable-reasons"

        def listed(status: str) -> list[dict[str, Any]]:
            r = world.client.get(path, params={"signal_id": str(sid), "status": status})
            assert r.status_code == 200
            return r.json()["items"]

        active, = listed("active")
        assert active["id"] == str(rid) and active["released_at"] is None
        assert dt.datetime.fromisoformat(active["release_condition"]["at"]) == long
        assert listed("all") == [active] and not listed("released")
        assert world.client.get(f"{path}/{rid}").json() == active
        assert world.client.delete(f"{API}/{longest}").status_code == 200
        assert not listed("active")
        historical, = listed("released")
        assert dt.datetime.fromisoformat(historical["released_at"]) == short
        return
    with world.engine.begin() as conn:
        state = select(candidate_signals.c.state).where(candidate_signals.c.id == sid)
        assert release_due_schedule_reasons(conn, user_id=world.user_id, at=short) == []
        assert conn.scalar(state) == "blocked"
        row = conn.execute(select(non_executable_reasons).where(
            non_executable_reasons.c.id == rid
        )).one()
        assert dt.datetime.fromisoformat(row.release_condition["at"]) == row.next_check_at == long
        assert release_due_schedule_reasons(conn, user_id=world.user_id, at=long) == [rid]
        assert conn.scalar(state) == "released"
        assert release_due_schedule_reasons(conn, user_id=world.user_id, at=long) == []


def test_cooling_off_future_value_is_visible_over_http(world: World) -> None:
    until = dt.datetime.now(UTC) + dt.timedelta(days=1)
    response = world.client.post(
        API,
        json={
            "kind": "cooling_off",
            "target_type": "security",
            "target_id": world.named_code,
            "until": until.isoformat(),
            "reason": "synthetic runtime default check",
        },
    )
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["kind"] == "cooling_off"
    assert item["status"] == "active"
    assert item["name"] == "T-T127 虚构证券"
    assert item["gaps"] == []


def test_list_projects_active_expired_missing_name_and_top_level_gaps(world: World) -> None:
    now = dt.datetime.now(UTC)
    _seed_restriction(world, created_at=now - dt.timedelta(minutes=2))
    _seed_restriction(
        world,
        target_id=world.missing_code,
        until=now - dt.timedelta(seconds=2),
        created_at=now - dt.timedelta(minutes=1),
    )
    response = world.client.get(API)
    assert response.status_code == 200, response.text
    body = response.json()
    assert {item["status"] for item in body["items"]} == {"active", "expired"}
    missing = next(item for item in body["items"] if item["target_id"] == world.missing_code)
    assert missing["name"] is None
    assert any(gap["reason"] == "no_source" for gap in body["gaps"])
    named = next(item for item in body["items"] if item["target_id"] == world.named_code)
    assert named["name"] == "T-T127 虚构证券"


def test_post_idempotency_is_http_visible(world: World) -> None:
    payload = {
        "kind": "blocklist",
        "target_type": "security",
        "target_id": world.named_code,
        "reason": "synthetic idempotency",
    }
    first = world.client.post(API, json=payload, headers={"Idempotency-Key": "tt127-key"})
    replay = world.client.post(API, json=payload, headers={"Idempotency-Key": "tt127-key"})
    assert first.status_code == replay.status_code == 201
    assert replay.json() == first.json()
    changed = world.client.post(
        API,
        json={**payload, "reason": "synthetic conflict"},
        headers={"Idempotency-Key": "tt127-key"},
    )
    assert changed.status_code == 409
    assert _error(changed)["code"] == "IDEMPOTENCY_CONFLICT"


def test_concurrent_delete_rechecks_and_empty_state_are_http_visible(world: World) -> None:
    created = world.client.post(
        API,
        json={
            "kind": "blocklist",
            "target_type": "security",
            "target_id": world.named_code,
        },
    )
    assert created.status_code == 201, created.text
    restriction_id = created.json()["id"]

    responses: list[Any] = []
    lock = threading.Lock()

    def delete_once() -> None:
        result = world.client.delete(f"{API}/{restriction_id}")
        with lock:
            responses.append(result)

    threads = [threading.Thread(target=delete_once) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(responses) == 2
    assert all(response.status_code == 200 for response in responses)
    bodies = [response.json() for response in responses]
    assert {body["status"] for body in bodies} == {"removed"}
    assert len({body["removed_at"] for body in bodies}) == 1
    assert all(body["recheck"] == {"released_reason_ids": [], "remaining_reason_ids": []} for body in bodies)
    assert all("tradable" not in body for body in bodies)
    listed = world.client.get(API)
    assert listed.status_code == 200
    assert listed.json()["items"] == []


def test_delete_recheck_gap_is_not_reported_as_release(world: World) -> None:
    """Unknown target values model a future enum and must surface a gap, not success."""
    definition: str
    with world.engine.begin() as conn:
        definition = str(
            conn.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid='app.user_restrictions'::regclass "
                    "AND conname='ck_user_restrictions_target_type'"
                )
            ).scalar_one()
        )
        conn.execute(
            text("ALTER TABLE app.user_restrictions DROP CONSTRAINT ck_user_restrictions_target_type")
        )
        identifier = uuid.uuid4()
        conn.execute(
            insert(user_restrictions).values(
                id=identifier,
                user_id=world.user_id,
                kind="blocklist",
                target_type="future_target",
                target_id=world.named_code,
            )
        )
    try:
        response = world.client.delete(f"{API}/{identifier}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["recheck"]["released_reason_ids"] == []
        assert body["gaps"]
        assert body["gaps"][0]["reason"] == "no_source"
    finally:
        with world.engine.begin() as conn:
            conn.execute(delete(user_restrictions).where(user_restrictions.c.id == identifier))
            conn.execute(
                text(
                    "ALTER TABLE app.user_restrictions ADD CONSTRAINT "
                    f"ck_user_restrictions_target_type {definition}"
                )
            )


def test_unknown_kind_is_preserved_by_http_projection(world: World) -> None:
    definition: str
    identifier = uuid.uuid4()
    with world.engine.begin() as conn:
        definition = str(
            conn.execute(
                text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid='app.user_restrictions'::regclass "
                    "AND conname='ck_user_restrictions_kind'"
                )
            ).scalar_one()
        )
        conn.execute(
            text("ALTER TABLE app.user_restrictions DROP CONSTRAINT ck_user_restrictions_kind")
        )
        conn.execute(
            insert(user_restrictions).values(
                id=identifier,
                user_id=world.user_id,
                kind="future_kind",
                target_type="security",
                target_id=world.named_code,
            )
        )
    try:
        response = world.client.get(API)
        assert response.status_code == 200, response.text
        item = response.json()["items"][0]
        assert item["kind"] == "future_kind"
        assert item["status"] == "unknown"
    finally:
        with world.engine.begin() as conn:
            conn.execute(delete(user_restrictions).where(user_restrictions.c.id == identifier))
            conn.execute(
                text(
                    "ALTER TABLE app.user_restrictions ADD CONSTRAINT "
                    f"ck_user_restrictions_kind {definition}"
                )
            )
