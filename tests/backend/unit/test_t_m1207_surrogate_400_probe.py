"""进程内复盘与共享幂等探针。证券、身份和业务结果均为虚构夹具。"""

# ruff: noqa: S101 - pytest 断言
from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from httpx import Response
from pydantic_core import PydanticCustomError

from app.api.v1 import accounts, candidates, imports, restrictions, reviews, trades, watchlist
from app.auth import body_order, deps
from app.common import idempotency
from app.common.errors import AppError, ErrorCode, install_exception_handlers, validation_details
from app.plans import api as plans
from app.reviews import service

REVIEW_ID = uuid.UUID(int=1207)
CREATE = "/api/v1/reviews"
VERSION = f"{CREATE}/{REVIEW_ID}/versions"
IDEM = {"Idempotency-Key": "test-review"}
SURROGATE = "\ud800"
ROUTES = [pytest.param(CREATE, id="create"), pytest.param(VERSION, id="revise")]
KEYS = [pytest.param({}, id="without-key"), pytest.param(IDEM, id="with-key")]


@dataclass
class Harness:
    client: TestClient
    redis: Mock
    cache: dict[str, str]
    begin: Mock
    create: Mock
    revise: Mock
    run: Mock
    body_hash: Mock


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    app = FastAPI()
    install_exception_handlers(app)
    body_order.install(app)
    for module in (reviews, plans, candidates, trades, watchlist, imports, restrictions, accounts):
        app.include_router(module.router, prefix="/api/v1")

    begin = Mock(side_effect=lambda: nullcontext(object()))
    redis = Mock(spec_set=["set", "get", "delete"])
    cache: dict[str, str] = {}

    def store(key: str, value: str, *, ex: int, nx: bool = False) -> bool:
        assert ex == idempotency.TTL_S
        if nx and key in cache:
            return False
        cache[key] = value
        return True

    redis.set.side_effect = store
    redis.get.side_effect = cache.get
    redis.delete.side_effect = lambda key: cache.pop(key, None)
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(user_id=uuid.UUID(int=1)),
            deps.get_engine: lambda: SimpleNamespace(begin=begin),
            deps.get_redis: lambda: redis,
            deps.get_settings: object,
        }
    )

    create = Mock(return_value=REVIEW_ID)
    revise = Mock(return_value=REVIEW_ID)
    run = Mock(wraps=idempotency.run)
    body_hash = Mock(wraps=idempotency.body_hash)
    monkeypatch.setattr(service, "create", create)
    monkeypatch.setattr(service, "revise", revise)
    monkeypatch.setattr(service, "full", Mock(return_value={"id": str(REVIEW_ID)}))
    monkeypatch.setattr(idempotency, "run", run)
    monkeypatch.setattr(idempotency, "body_hash", body_hash)

    with TestClient(app, raise_server_exceptions=False) as client:
        yield Harness(client, redis, cache, begin, create, revise, run, body_hash)


def review_body(path: str, fields: dict[str, object]) -> dict[str, object]:
    body: dict[str, object] = {
        "security_code": "999991.SH",
        "period_start": "2025-01-02",
        "period_end": "2025-01-03",
    }
    if path == VERSION:
        body["base_version_no"] = 1
    return body | fields


def post(
    http: Harness, path: str, body: dict[str, object] | bytes, headers: dict[str, str]
) -> Response:
    raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=True).encode("ascii")
    return http.client.post(
        path, content=raw, headers={"Content-Type": "application/json", **headers}
    )


def rejected(response: Response, field: str, issue: str | None = "string_unicode") -> None:
    assert response.status_code == 400, response.text
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert b"\\ud800" not in response.content.lower()
    assert b"\\udc00" not in response.content.lower()
    assert b"PRIVATE-PROBE" not in response.content
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert error["code"] == "VALIDATION_ERROR"
    fields = error["details"]["fields"]
    assert len(fields) == 1
    item = fields[0]
    assert set(item) == {"field", "issue"}
    assert item["field"] == field
    if issue is not None:
        assert item["issue"] == issue


def assert_no_work(http: Harness) -> None:
    http.create.assert_not_called()
    http.revise.assert_not_called()
    http.begin.assert_not_called()
    http.run.assert_not_called()
    http.body_hash.assert_not_called()
    assert http.redis.mock_calls == []
    assert http.cache == {}


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("headers", KEYS)
@pytest.mark.parametrize(
    ("patch", "field"),
    [
        (rb'"tags":["\ud800"]', "tags.0"),
        (rb'"lessons":"\ud800"', "lessons"),
        (rb'"judgement":[{"condition_text":"\ud800"}]', "judgement.0.condition_text"),
        (
            rb'"judgement":[{"condition_text":"ok","note":"\ud800"}]',
            "judgement.0.note",
        ),
    ],
    ids=["tags", "lessons", "condition", "note"],
)
def test_raw_json_escape_precedes_idempotency(
    http: Harness, path: str, headers: dict[str, str], patch: bytes, field: str
) -> None:
    raw = json.dumps(review_body(path, {})).encode("ascii")[:-1] + b"," + patch + b"}"
    rejected(post(http, path, raw, headers), field)
    assert_no_work(http)


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"tags": ["汉"] * 49 + ["😀汉\ud800"]}, "tags.49"),
        (
            {
                "judgement": [{"condition_text": "汉"}] * 3
                + [{"condition_text": "汉", "note": "😀汉\udc00"}]
            },
            "judgement.3.note",
        ),
        ({"lessons": "汉" * 5000 + SURROGATE}, "lessons"),
        (
            {"judgement": [{"condition_text": "汉" * 500 + SURROGATE}]},
            "judgement.0.condition_text",
        ),
        (
            {"judgement": [{"condition_text": "汉", "note": "汉" * 1000 + SURROGATE}]},
            "judgement.0.note",
        ),
    ],
    ids=["tag-49", "judgement-3", "long-lessons", "long-condition", "long-note"],
)
def test_index_and_length_boundaries(
    http: Harness, path: str, fields: dict[str, object], field: str
) -> None:
    rejected(post(http, path, review_body(path, fields), IDEM), field)
    assert_no_work(http)


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize(
    ("fields", "field", "issue"),
    [
        ({SURROGATE + "PRIVATE-PROBE": True}, "body", "string_unicode"),
        (
            {"judgement": [{"condition_text": "ok", "PRIVATE-PROBE" + SURROGATE: True}]},
            "judgement.0",
            "string_unicode",
        ),
        ({"unexpected": "PRIVATE-PROBE" + SURROGATE}, "unexpected", "unknown field"),
    ],
    ids=["top-key", "nested-key", "valid-extra-key-with-bad-value"],
)
def test_unknown_property_without_echo(
    http: Harness, path: str, fields: dict[str, object], field: str, issue: str
) -> None:
    rejected(post(http, path, review_body(path, fields), IDEM), field, issue)
    assert_no_work(http)


@pytest.mark.parametrize(
    ("fields", "field", "issue"),
    [
        ({"security_code": "999991.SH" + SURROGATE}, "security_code", "string_unicode"),
        ({"security_code": {}}, "security_code", "Input should be a valid string"),
        ({"plan_id": "PRIVATE-PROBE" + SURROGATE}, "plan_id", "string_unicode"),
        ({"plan_id": {}}, "plan_id", "UUID input should be a string, bytes or UUID object"),
        ({"plan_version_ids": [str(REVIEW_ID), SURROGATE]}, "plan_version_ids.1", "string_unicode"),
        ({"plan_version_ids": [{}]}, "plan_version_ids.0", None),
        ({"trade_ids": [SURROGATE]}, "trade_ids.0", "string_unicode"),
        ({"trade_ids": [{}]}, "trade_ids.0", None),
        ({"period_start": "PRIVATE-PROBE" + SURROGATE}, "period_start", "string_unicode"),
        ({"period_start": {}}, "period_start", "Input should be a valid date"),
        ({"period_end": "PRIVATE-PROBE" + SURROGATE}, "period_end", "string_unicode"),
        ({"period_end": {}}, "period_end", "Input should be a valid date"),
        ({"base_version_no": "PRIVATE-PROBE" + SURROGATE}, "base_version_no", "must be an integer"),
        ({"base_version_no": {}}, "base_version_no", "must be an integer"),
    ],
    ids=[
        "code-surrogate",
        "code-type",
        "plan-surrogate",
        "plan-type",
        "plan-version-surrogate",
        "plan-version-type",
        "trade-surrogate",
        "trade-type",
        "start-surrogate",
        "start-type",
        "end-surrogate",
        "end-type",
        "version-surrogate",
        "version-type",
    ],
)
def test_other_review_validation_without_echo(
    http: Harness,
    caplog: pytest.LogCaptureFixture,
    fields: dict[str, object],
    field: str,
    issue: str | None,
) -> None:
    rejected(post(http, VERSION, review_body(VERSION, fields), IDEM), field, issue)
    assert "PRIVATE-PROBE" not in caplog.text
    assert SURROGATE not in caplog.text
    assert_no_work(http)


@pytest.mark.parametrize("path", ROUTES)
def test_completed_key_replay_conflict_and_invalid_body(http: Harness, path: str) -> None:
    body = review_body(
        path,
        {
            "tags": ["\ud83d\ude00", "汉"],
            "lessons": "😀汉",
            "judgement": [{"condition_text": "汉😀", "note": "😀汉"}],
        },
    )
    first = post(http, path, body, IDEM)
    assert first.status_code == 201, first.text
    write, unused = (http.create, http.revise) if path == CREATE else (http.revise, http.create)
    model = write.call_args.args[-1]
    assert model.tags == ["😀", "汉"]
    assert model.lessons == "😀汉"
    assert model.judgement[0].condition_text == "汉😀"
    assert model.judgement[0].note == "😀汉"
    writes = http.redis.set.call_count
    assert writes == 2
    completed = http.cache.copy()
    assert [json.loads(record)["s"] for record in completed.values()] == [201]
    redis_calls = http.redis.mock_calls.copy()

    rejected(post(http, path, body | {"tags": [SURROGATE]}, IDEM), "tags.0")
    http.run.assert_called_once()
    http.body_hash.assert_called_once()
    assert http.redis.mock_calls == redis_calls
    assert http.cache == completed

    conflict = post(http, path, body | {"lessons": "不同复盘"}, IDEM)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    utf8 = json.dumps(body | {"tags": ["😀", "汉"]}, ensure_ascii=False).encode("utf-8")
    replay = post(http, path, utf8, IDEM)
    assert (replay.status_code, replay.json()) == (201, first.json())
    assert http.redis.set.call_count == writes + 2  # 两次 SET NX 均未覆盖已完成项。
    assert http.cache == completed
    write.assert_called_once()
    unused.assert_not_called()


@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("key", ["", "   ", "k" * 256], ids=["empty", "blank", "oversize"])
def test_invalid_idempotency_header(http: Harness, path: str, key: str) -> None:
    rejected(
        post(http, path, review_body(path, {}), {"Idempotency-Key": key}),
        "Idempotency-Key",
        None,
    )
    assert_no_work(http)


@pytest.mark.parametrize("path", ROUTES)
def test_missing_idempotency_header_allows_valid_body(http: Harness, path: str) -> None:
    response = post(http, path, review_body(path, {"tags": ["汉😀"]}), {})
    assert response.status_code == 201
    write, unused = (http.create, http.revise) if path == CREATE else (http.revise, http.create)
    write.assert_called_once()
    unused.assert_not_called()
    http.body_hash.assert_not_called()
    assert http.redis.mock_calls == []


def test_hash_error_leaves_no_pending_key_and_allows_retry(http: Harness) -> None:
    perform = Mock(return_value=(201, {"id": str(REVIEW_ID)}))
    kwargs = {"user_id": uuid.UUID(int=1), "scope": "test-review", "key": "retry", "fn": perform}
    with pytest.raises(AppError) as caught:
        idempotency.run(http.redis, payload={"note": SURROGATE}, **kwargs)
    assert caught.value.code == ErrorCode.VALIDATION_ERROR
    assert caught.value.details == {"fields": [{"field": "body", "issue": "string_unicode"}]}
    http.body_hash.assert_called_once_with({"note": SURROGATE})
    perform.assert_not_called()
    assert http.redis.mock_calls == []
    assert http.cache == {}

    assert idempotency.run(http.redis, payload={"note": "汉😀"}, **kwargs) == perform.return_value
    perform.assert_called_once()
    pending, completed = http.redis.set.call_args_list
    assert pending.kwargs["nx"] is True
    assert json.loads(pending.args[1])["s"] == 0
    assert json.loads(completed.args[1])["s"] == 201


OTHER_WRITES = [
    pytest.param(
        "/plans",
        {"security_code": "999991.SH", "action": "buy", "rationale": SURROGATE},
        "rationale",
        id="plans-create",
    ),
    pytest.param(
        f"/plans/{REVIEW_ID}/versions",
        {"action": "buy", "base_version_no": 1, "rationale": "汉", "change_reason": SURROGATE},
        "change_reason",
        id="plans-revise",
    ),
    pytest.param(
        "/candidates",
        {
            "origin": "manual",
            "security_code": "999992.SH",
            "conditions_to_hold": [],
            "thesis": SURROGATE,
        },
        None,
        id="candidates-create",
    ),
    pytest.param(
        f"/candidates/{REVIEW_ID}/versions",
        {
            "base_version_no": 1,
            "conditions_to_hold": [],
            "decision": "continue",
            "decision_reason": SURROGATE,
        },
        None,
        id="candidates-revise",
    ),
    pytest.param(
        "/trades",
        {
            "account_id": str(REVIEW_ID),
            "trade_date": "2025-01-02",
            "security_code": "999993.SH",
            "side": "buy",
            "qty": "1",
            "price": "1",
            "corrects_trade_id": str(REVIEW_ID),
            "reason": SURROGATE,
        },
        "reason",
        id="trades",
    ),
    pytest.param(
        "/watchlist",
        {"security_code": "999994.SH", "note": SURROGATE},
        None,
        id="watchlist",
    ),
    pytest.param(
        f"/imports/{REVIEW_ID}/confirm",
        {"mode": SURROGATE, "acknowledge_warnings": True},
        "mode",
        id="imports-confirm",
    ),
    pytest.param(
        "/restrictions",
        {
            "kind": "blocklist",
            "target_type": "security",
            "target_id": "999995.SH",
            "reason": SURROGATE,
        },
        None,
        id="restrictions",
    ),
    pytest.param(
        "/accounts",
        {"alias": SURROGATE, "broker_name": "虚构"},
        "alias",
        id="accounts",
    ),
]


@pytest.mark.parametrize(("route", "body", "model_field"), OTHER_WRITES)
def test_other_write_routes_shared_fallback(
    http: Harness,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    body: dict[str, object],
    model_field: str | None,
) -> None:
    monkeypatch.setattr(candidates, "_limit_writes", Mock())
    monkeypatch.setattr(imports, "_limit", Mock())
    monkeypatch.setattr(trades, "RateLimiter", Mock())
    monkeypatch.setattr(accounts, "RateLimiter", Mock())
    # 无键时用约定的 404 截断事务，观测是否进入业务，避免模拟真实持久化结果。
    http.begin.side_effect = AppError(ErrorCode.NOT_FOUND)
    path = "/api/v1" + route
    keyed = post(http, path, body, IDEM)
    http.begin.assert_not_called()
    assert http.redis.mock_calls == []
    if model_field is None:
        rejected(keyed, "body")
        http.body_hash.assert_called_once()
        unkeyed = post(http, path, body, {})
        assert unkeyed.status_code == 404
        assert unkeyed.json()["error"]["code"] == "NOT_FOUND"
        http.begin.assert_called_once()
        http.body_hash.assert_called_once()
    else:
        rejected(keyed, model_field)
        rejected(post(http, path, body, {}), model_field)
        assert_no_work(http)


def test_unrelated_custom_error_message_unchanged() -> None:
    error = PydanticCustomError("probe_domain_error", "中文提示 {value}", {"value": "合法"})
    exc = RequestValidationError(
        [{"loc": ("body", "some_field"), "type": error.type, "msg": error.message()}]
    )
    assert validation_details(exc) == {
        "fields": [{"field": "some_field", "issue": "中文提示 合法"}]
    }
