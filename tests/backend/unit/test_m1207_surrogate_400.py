"""复盘写入的 Unicode 回归测试，使用进程内 HTTP 和虚构依赖。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1 import reviews as api
from app.auth import body_order, deps
from app.common import idempotency
from app.common.errors import AppError, ErrorCode, install_exception_handlers
from app.reviews import service

REVIEWS = "/api/v1/reviews"
REVIEW_ID = uuid.UUID(int=1207)
IDEMPOTENCY = {"Idempotency-Key": "m1207-review"}
KEY_OPTIONS = [pytest.param({}, id="no-key"), pytest.param(IDEMPOTENCY, id="with-key")]
ROUTES = [
    pytest.param(REVIEWS, {}, id="create"),
    pytest.param(f"{REVIEWS}/{REVIEW_ID}/versions", {"base_version_no": 1}, id="revise"),
]


@pytest.fixture
def http(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Mock, Mock, Mock, Mock]]:
    app = FastAPI()
    install_exception_handlers(app)
    body_order.install(app)
    app.include_router(api.router, prefix="/api/v1")
    engine = SimpleNamespace(begin=lambda: nullcontext(object()))
    redis = Mock(spec_set=["set", "get", "delete"])
    redis.set.return_value = True
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(user_id=uuid.UUID(int=1)),
            deps.get_engine: lambda: engine,
            deps.get_redis: lambda: redis,
        }
    )
    create = Mock(return_value=REVIEW_ID)
    revise = Mock(return_value=REVIEW_ID)
    body_hash = Mock(wraps=idempotency.body_hash)
    monkeypatch.setattr(service, "create", create)
    monkeypatch.setattr(service, "revise", revise)
    monkeypatch.setattr(service, "full", Mock(return_value={"id": str(REVIEW_ID)}))
    monkeypatch.setattr(idempotency, "body_hash", body_hash)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, redis, create, revise, body_hash


def _body(**extra: object) -> dict[str, object]:
    return {
        "security_code": "999991.SH",
        "period_start": "2025-01-02",
        "period_end": "2025-01-03",
        **extra,
    }


def _assert_rejected(
    http: tuple[TestClient, Mock, Mock, Mock, Mock],
    path: str,
    headers: dict[str, str],
    body: dict[str, object],
    field: str,
) -> None:
    client, redis, create, revise, body_hash = http
    # httpx 0.28+ 的 json= 会直接编码 UTF-8，需显式转义以让服务端解码。
    response = client.post(
        path,
        content=json.dumps(body, ensure_ascii=True),
        headers={"Content-Type": "application/json", **headers},
    )
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert {"field": field, "issue": "string_unicode"} in error["details"]["fields"]
    create.assert_not_called()
    revise.assert_not_called()
    body_hash.assert_not_called()
    redis.set.assert_not_called()


@pytest.mark.parametrize(("path", "extra"), ROUTES)
@pytest.mark.parametrize("headers", KEY_OPTIONS)
@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("\ud800", id="lone-high"),
        pytest.param("\udc00", id="lone-low"),
        pytest.param("😀\udc00", id="emoji-and-lone-low"),
        pytest.param("汉\ud800", id="han-and-lone-high"),
    ],
)
def test_rejects_surrogate_in_tags(
    http: tuple[TestClient, Mock, Mock, Mock, Mock],
    path: str,
    extra: dict[str, int],
    headers: dict[str, str],
    tag: str,
) -> None:
    _assert_rejected(http, path, headers, _body(**extra, tags=[tag]), "tags.0")


@pytest.mark.parametrize(("path", "extra"), ROUTES)
@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"lessons": "复盘\ud800"}, "lessons"),
        ({"judgement": [{"condition_text": "\ud800"}]}, "judgement.0.condition_text"),
        ({"judgement": [{"condition_text": "判断", "note": "\udc00"}]}, "judgement.0.note"),
        ({"security_code": "999991.SH\ud800"}, "security_code"),
    ],
    ids=["lessons", "condition", "note", "security-code"],
)
def test_rejects_surrogate_in_other_strings(
    http: tuple[TestClient, Mock, Mock, Mock, Mock],
    path: str,
    extra: dict[str, int],
    fields: dict[str, object],
    field: str,
) -> None:
    _assert_rejected(http, path, IDEMPOTENCY, _body(**extra, **fields), field)


@pytest.mark.parametrize(("path", "extra"), ROUTES)
def test_accepts_valid_unicode_with_idempotency(
    http: tuple[TestClient, Mock, Mock, Mock, Mock],
    path: str,
    extra: dict[str, int],
) -> None:
    client, redis, create, revise, body_hash = http
    response = client.post(
        path,
        content=json.dumps(
            _body(**extra, tags=["\ud83d\ude00", "汉字"], lessons="复盘 😀"), ensure_ascii=True
        ),
        headers={"Content-Type": "application/json", **IDEMPOTENCY},
    )
    assert response.status_code == 201, response.text
    assert response.json() == {"id": str(REVIEW_ID)}
    called, unused = (revise, create) if extra else (create, revise)
    called.assert_called_once()
    unused.assert_not_called()
    body = called.call_args.args[-1]
    assert body.tags == ["😀", "汉字"]
    assert body.lessons == "复盘 😀"
    body_hash.assert_called_once()
    assert redis.set.call_count == 2


def test_body_hash_rejects_invalid_unicode_as_validation_error() -> None:
    with pytest.raises(AppError) as caught:
        idempotency.body_hash({"note": "\ud800"})

    assert caught.value.code == ErrorCode.VALIDATION_ERROR
    assert caught.value.details == {"fields": [{"field": "body", "issue": "string_unicode"}]}
