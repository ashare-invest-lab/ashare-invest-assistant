"""九个幂等写入口的 HTTP Unicode 验收，事务、持久化及 Redis 使用进程内替身。"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from app.api.v1 import accounts, candidates, imports, restrictions, trades, watchlist
from app.auth import body_order, deps
from app.common import idempotency
from app.common.errors import install_exception_handlers
from app.plans import api as plans
from app.plans.models import PlanInput
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy.sql.dml import Insert, Update

OWNER = uuid.UUID(int=1)
OBJECT_ID = uuid.UUID(int=1207)
NOW = dt.datetime(2025, 1, 2, tzinfo=dt.UTC)
TEXT = "汉字😀"
BAD_TEXT = "surrogate-probe-\ud800"
KEY = {"Idempotency-Key": "m1207-idem-input"}


@dataclass(frozen=True)
class Route:
    path: str
    body: dict[str, Any]
    fields: tuple[str, ...]
    success: int = 201


PLAN_BODY = {
    "action": "buy",
    "rationale": TEXT,
    "risks": TEXT,
    "conditions": [
        {"kind": "trigger", "type": "custom", "params": {}, "description": "条件一"},
        {"kind": "invalidation", "type": "custom", "params": {}, "description": TEXT},
    ],
}
PLAN_FIELDS = ("rationale", "risks", "conditions.1.description")
CANDIDATE_BODY = {
    "thesis": TEXT,
    "conditions_to_hold": [
        {"text": "条件一", "verify_method": "核对一"},
        {"text": TEXT, "verify_method": TEXT},
    ],
}
CANDIDATE_FIELDS = ("thesis", "conditions_to_hold.1.text", "conditions_to_hold.1.verify_method")

ROUTES = {
    "plans": Route("/plans", PLAN_BODY | {"security_code": "999991.SH"}, PLAN_FIELDS),
    "plan-versions": Route(
        f"/plans/{OBJECT_ID}/versions",
        PLAN_BODY | {"base_version_no": 1, "change_reason": TEXT},
        (*PLAN_FIELDS, "change_reason"),
    ),
    "candidates": Route(
        "/candidates",
        CANDIDATE_BODY | {"origin": "manual", "security_code": "999992.SH"},
        CANDIDATE_FIELDS,
    ),
    "candidate-versions": Route(
        f"/candidates/{OBJECT_ID}/versions",
        CANDIDATE_BODY | {"base_version_no": 1, "decision": "continue", "decision_reason": TEXT},
        (*CANDIDATE_FIELDS, "decision_reason"),
    ),
    "trades": Route(
        "/trades",
        {
            "account_id": str(OBJECT_ID),
            "trade_date": "2025-01-02",
            "security_code": "999993.SH",
            "side": "buy",
            "qty": "100",
            "price": "1",
            "corrects_trade_id": str(OBJECT_ID),
            "reason": TEXT,
        },
        ("reason",),
    ),
    "watchlist": Route(
        "/watchlist", {"security_code": "999994.SH", "group": TEXT, "note": TEXT}, ("group", "note")
    ),
    "imports-confirm": Route(
        f"/imports/{OBJECT_ID}/confirm", {"mode": "all", "acknowledge_warnings": True}, (), 200
    ),
    "restrictions": Route(
        "/restrictions",
        {"kind": "blocklist", "target_type": "security", "target_id": "999995.SH", "reason": TEXT},
        ("reason",),
    ),
    "accounts": Route("/accounts", {"alias": TEXT, "broker_name": TEXT}, ("alias", "broker_name")),
}


@dataclass
class HTTP:
    client: TestClient
    begin: Mock
    connect: Mock
    execute: Mock
    services: list[Mock]
    run: Mock
    body_hash: Mock
    redis: Mock
    cache: dict[str, str]

    def post(self, route: Route, body: dict[str, Any], *, key: bool, escaped: bool) -> Response:
        return self.client.post(
            "/api/v1" + route.path,
            content=json.dumps(body, ensure_ascii=escaped).encode("utf-8"),
            headers={"Content-Type": "application/json", **(KEY if key else {})},
        )


def _plan_result(body: PlanInput, version: int) -> dict[str, Any]:
    return {
        "id": OBJECT_ID,
        "security_code": "999991.SH",
        "name": "虚构证券",
        "account_id": None,
        "origin": "manual",
        "status": "active",
        "action": body.action,
        "current_version_no": version,
        "plan_draft_id": None,
        "candidate_id": None,
        "triggered_at": None,
        "created_at": NOW,
        "updated_at": NOW,
        "current_version": {
            **body.model_dump(
                include={
                    "action",
                    "qty",
                    "price",
                    "size_pct_of_assets",
                    "max_loss_amount",
                    "stops",
                    "rationale",
                    "risks",
                    "review_date",
                    "change_reason",
                }
            ),
            "plan_id": OBJECT_ID,
            "version_no": version,
            "conditions": [
                c.model_dump() | {"id": uuid.UUID(int=i + 1), "epistemic_type": "hypothesis"}
                for i, c in enumerate(body.conditions)
            ],
            "change_reason": getattr(body, "change_reason", None),
            "checklist_answers": [],
            "snapshot_id": None,
            "created_at": NOW,
        },
        "version_count": version,
        "pending_triggers": [],
        "evidence": [],
    }


def _trade_result() -> dict[str, Any]:
    return {
        "id": OBJECT_ID,
        "account_id": OBJECT_ID,
        "trade_date": NOW.date(),
        "trade_time": None,
        "security_code": "999993.SH",
        "name": "虚构证券",
        "side": "buy",
        "qty": "100",
        "price": "1",
        "amount": "100",
        "fee_total": None,
        "net_amount": None,
        "source": "manual",
        "batch_id": None,
        "voided": False,
        "void_reason": None,
        "voided_at": None,
        "corrects_trade_id": OBJECT_ID,
        "created_at": NOW,
    }


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Iterator[HTTP]:
    app = FastAPI()
    install_exception_handlers(app)
    body_order.install(app)
    for api in (plans, candidates, trades, watchlist, imports, restrictions, accounts):
        app.include_router(api.router, prefix="/api/v1")

    result = Mock()
    result.first.return_value = SimpleNamespace(
        name="虚构证券", type="stock", listing_status="listed"
    )
    result.scalar_one.return_value = 1
    result.scalar_one_or_none.return_value = None
    result.scalar.return_value = None
    result.all.return_value = []

    def execute(statement: object) -> Mock:
        if isinstance(statement, Insert):
            # 为随后的 SELECT 提供写入回读，保留 SQL 参数中的原始 Unicode。
            result.one.return_value = SimpleNamespace(
                **({"created_at": NOW, "removed_at": None} | statement.compile().params)
            )
        return result

    conn = SimpleNamespace(execute=Mock(side_effect=execute))
    begin = Mock(side_effect=lambda: nullcontext(conn))
    connect = Mock(side_effect=lambda: nullcontext(conn))
    cache: dict[str, str] = {}

    def set_value(key: str, value: str, *, ex: int, nx: bool = False) -> bool:
        if nx and key in cache:
            return False
        cache[key] = value
        return True

    redis = Mock(spec_set=["set", "get", "delete", "register_script"])
    redis.set.side_effect = set_value
    redis.get.side_effect = cache.get
    redis.delete.side_effect = lambda key: cache.pop(key, None)
    redis.register_script.return_value = Mock(return_value=0)

    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(
                user_id=OWNER, user=SimpleNamespace(role="user")
            ),
            deps.get_engine: lambda: SimpleNamespace(begin=begin, connect=connect),
            deps.get_redis: lambda: redis,
            deps.get_settings: lambda: SimpleNamespace(trusted_proxies=(), app_env="test"),
        }
    )

    plan_create = Mock(side_effect=lambda _conn, _owner, body: _plan_result(body, 1))
    plan_revise = Mock(side_effect=lambda _conn, _owner, _id, body: _plan_result(body, 2))
    new_version = Mock(return_value=OBJECT_ID)
    rebuild = Mock()
    confirm = Mock(
        return_value={
            "status": "committed",
            "written": {"trades": 1, "events": 0, "snapshot_positions": 0, "cash_movements": 0},
            "reconciliation": None,
        }
    )
    audit = Mock()
    monkeypatch.setattr(plans.s, "create", plan_create)
    monkeypatch.setattr(plans.s, "revise", plan_revise)
    monkeypatch.setattr(candidates, "_new_version", new_version)
    monkeypatch.setattr(
        candidates,
        "_owned",
        Mock(
            return_value=SimpleNamespace(
                id=OBJECT_ID,
                current_version_id=OBJECT_ID,
                status="researching",
                suggestion_id=None,
                security_code="999992.SH",
            )
        ),
    )
    monkeypatch.setattr(candidates, "_candidate_out", Mock(return_value={"id": str(OBJECT_ID)}))
    monkeypatch.setattr(trades, "owned_account", Mock())
    monkeypatch.setattr(
        trades,
        "_owned_trade",
        Mock(return_value=SimpleNamespace(id=OBJECT_ID, account_id=OBJECT_ID, voided_at=None)),
    )
    monkeypatch.setattr(trades, "rebuild_holdings", rebuild)
    monkeypatch.setattr(trades, "_out", Mock(return_value=_trade_result()))
    monkeypatch.setattr(watchlist, "_active", Mock(return_value=None))
    monkeypatch.setattr(watchlist, "_caps", Mock(return_value={"watchlist": 10}))
    monkeypatch.setattr(
        imports, "_owned_batch", Mock(return_value=SimpleNamespace(id=OBJECT_ID, kind="trades"))
    )
    monkeypatch.setattr(imports.pipeline, "confirm", confirm)
    monkeypatch.setattr(accounts.auth_service, "audit", audit)
    for api in (accounts, imports, trades):
        monkeypatch.setattr(api, "ip_hash", Mock(return_value=None))

    run = Mock(wraps=idempotency.run)
    body_hash = Mock(wraps=idempotency.body_hash)
    monkeypatch.setattr(idempotency, "run", run)
    monkeypatch.setattr(idempotency, "body_hash", body_hash)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield HTTP(
            client,
            begin,
            connect,
            conn.execute,
            [plan_create, plan_revise, new_version, rebuild, confirm, audit],
            run,
            body_hash,
            redis,
            cache,
        )


def _part(part: str) -> int | str:
    return int(part) if part.isdecimal() else part


def _at(body: Any, field: str) -> Any:
    for part in field.split("."):
        body = body[_part(part)]
    return body


def _replace(body: dict[str, Any], field: str, value: str) -> dict[str, Any]:
    modified = json.loads(json.dumps(body))
    parent, _, name = field.rpartition(".")
    container = _at(modified, parent) if parent else modified
    container[_part(name)] = value
    return modified


def _validation_error(response: Response, field: str, issue: str | None, evidence: str) -> None:
    rendered = response.content.decode("utf-8")
    assert response.status_code == 400, evidence
    assert "surrogate-probe-" not in rendered
    assert r"\ud800" not in rendered.lower()
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR", evidence
    fields = error["details"]["fields"]
    if issue is None:
        assert any(item["field"] == field for item in fields), evidence
    else:
        assert {"field": field, "issue": issue} in fields, evidence


# 在 59a554ea 逐例实跑确认。其余字段保留普通断言。
# 按 2026-12-07 架构裁定，这些已声明字段必须返回精确路径，不接受 body 回退。
EXPECTED_FAILURES = {
    "candidates": {"thesis", "conditions_to_hold.1.text", "conditions_to_hold.1.verify_method"},
    "candidate-versions": {
        "thesis",
        "conditions_to_hold.1.text",
        "conditions_to_hold.1.verify_method",
        "decision_reason",
    },
    "watchlist": {"group", "note"},
    "restrictions": {"reason"},
}


def _text_case(name: str, route: Route, field: str, key: bool) -> Any:
    case_id = f"{name}-{field}-{'with-key' if key else 'no-key'}"
    if field in EXPECTED_FAILURES.get(name, set()):
        key_label = "带键" if key else "无键"
        return pytest.param(
            name,
            field,
            key,
            id=case_id,
            marks=pytest.mark.xfail(
                strict=True,
                reason=f"待实现 T-M1207-BE-IDEM-INPUT-ALL：{route.path} {field} {key_label}",
            ),
        )
    return pytest.param(name, field, key, id=case_id)


TEXT_CASES = [
    _text_case(name, route, field, key)
    for name, route in ROUTES.items()
    for field in route.fields
    for key in (True, False)
]


@pytest.mark.parametrize(("name", "field", "key"), TEXT_CASES)
def test_free_text_rejected_before_idempotency(
    http: HTTP, name: str, field: str, key: bool
) -> None:
    route = ROUTES[name]
    response = http.post(route, _replace(route.body, field, BAD_TEXT), key=key, escaped=True)
    evidence = (
        f"HTTP {response.status_code} {response.text}; "
        f"begin={http.begin.call_count}, execute={http.execute.call_count}, "
        f"body_hash={http.body_hash.call_count}, "
        f"limit={http.redis.register_script.return_value.call_count}"
    )
    _validation_error(response, field, "string_unicode", evidence)
    _assert_no_work(http)


def _assert_no_work(http: HTTP) -> None:
    http.begin.assert_not_called()
    http.connect.assert_not_called()
    http.execute.assert_not_called()
    for service in http.services:
        service.assert_not_called()
    http.run.assert_not_called()
    http.body_hash.assert_not_called()
    assert http.redis.mock_calls == []
    assert http.cache == {}


@pytest.mark.parametrize("key", [True, False], ids=["with-key", "no-key"])
def test_confirm_mode_rejected_before_idempotency(http: HTTP, key: bool) -> None:
    route = ROUTES["imports-confirm"]
    response = http.post(route, _replace(route.body, "mode", BAD_TEXT), key=key, escaped=True)
    _validation_error(response, "mode", "string_unicode", response.text)
    _assert_no_work(http)


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("plans", "qty"),
        ("plan-versions", "review_date"),
        ("candidates", "origin"),
        ("candidate-versions", "decision"),
        ("trades", "security_code"),
        ("watchlist", "security_code"),
        ("restrictions", "target_id"),
    ],
)
def test_formatted_field_rejected_without_echo(http: HTTP, name: str, field: str) -> None:
    route = ROUTES[name]
    response = http.post(route, _replace(route.body, field, BAD_TEXT), key=False, escaped=True)
    _validation_error(response, field, None, response.text)
    assert all(
        not isinstance(call.args[0], (Insert, Update)) for call in http.execute.call_args_list
    )


@pytest.mark.parametrize("name", ROUTES)
def test_valid_request_replays_and_conflicts(http: HTTP, name: str) -> None:
    route = ROUTES[name]
    first = http.post(route, route.body, key=True, escaped=False)
    assert first.status_code == route.success, first.text
    http.begin.assert_called_once()
    http.body_hash.assert_called_once()
    for field in route.fields:
        assert _at(http.body_hash.call_args.args[0], field) == TEXT
    cache = http.cache.copy()
    assert [json.loads(record)["s"] for record in cache.values()] == [route.success]
    assert http.redis.set.call_count == 2

    # ensure_ascii=True 将同一个 emoji 变为合法 JSON 代理对。
    replay = http.post(route, route.body, key=True, escaped=True)
    assert replay.status_code == route.success, replay.text
    assert replay.content == first.content
    changed_field = route.fields[0] if route.fields else "mode"
    changed_value = "另一段汉字😀" if route.fields else "valid_rows_only"
    conflict = http.post(
        route, _replace(route.body, changed_field, changed_value), key=True, escaped=True
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    http.begin.assert_called_once()
    assert http.cache == cache
    assert http.redis.get.call_count == 2
    http.redis.delete.assert_not_called()


@pytest.mark.parametrize("name", ROUTES)
def test_missing_key_allows_valid_request(http: HTTP, name: str) -> None:
    route = ROUTES[name]
    response = http.post(route, route.body, key=False, escaped=True)
    assert response.status_code == route.success, response.text
    http.begin.assert_called_once()
    http.body_hash.assert_not_called()
    http.redis.set.assert_not_called()
    http.redis.get.assert_not_called()
    http.redis.delete.assert_not_called()
    assert http.cache == {}
