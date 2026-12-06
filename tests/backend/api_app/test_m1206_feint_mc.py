"""M1206-FEINT-MC 不可执行原因 HTTP 响应契约。"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from contextlib import closing
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from app.auth import deps
from app.main import create_app
from fastapi.testclient import TestClient

REASONS = "/api/v1/non-executable-reasons"


@pytest.fixture(params=["list", "detail", "release"])
def reason_response(
    request: pytest.FixtureRequest, make_settings: Callable[..., Any],
) -> tuple[dict[str, Any], bool]:
    owner, signal_id, reason_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    at = dt.datetime(2026, 12, 4, 7, tzinfo=dt.UTC)
    route = request.param
    automatic = route != "release"
    reason = SimpleNamespace(
        id=reason_id,
        signal_id=signal_id,
        code="KEY_DATA_MISSING" if automatic else "STRATEGY_CONFLICT",
        description="虚构测试原因",
        evidence=[],
        release_condition={
            "kind": "expr" if automatic else "user_action",
            "expr": "required_fields_non_null" if automatic else None,
            "at": None,
            "event": None,
            "action": None if automatic else "choose_strategy_side",
            "check_on": ["tick"] if automatic else ["user_action"],
            "human_text": "虚构解除条件",
            "machine_checkable": automatic,
        },
        machine_checkable=automatic,
        status="active",
        detected_at=at,
        released_at=None,
        release_evidence=None,
        security_code="999991.SH",
        name="虚构证券",
        released_by=None,
    )
    # 隔离的内存桩按路由查询顺序返回虚构行。
    schedule = Mock(**{"all.return_value": [SimpleNamespace(signal_id=signal_id)]})
    signal = SimpleNamespace(id=signal_id, state="blocked", created_at=at)
    locked_signals = Mock(**{"all.return_value": [signal]})
    active = Mock(**{"all.return_value": [reason], "one_or_none.return_value": reason})
    scheduled_reads = [schedule, locked_signals, active]
    engine = MagicMock()
    conn = engine.begin.return_value.__enter__.return_value
    app = create_app(make_settings())
    app.dependency_overrides.update({
        deps.current_auth: lambda: SimpleNamespace(user_id=owner),
        deps.get_engine: lambda: engine,
    })
    path = f"{REASONS}/{reason_id}"
    with closing(TestClient(app)) as client:
        if route == "release":
            body = {"confirm": True, "note": None}
            released = SimpleNamespace(**vars(reason))
            released.status = "released"
            released.released_at = at
            released.release_evidence = body
            released.released_by = str(owner)
            conn.execute.side_effect = [
                None, *scheduled_reads, active, Mock(**{"one_or_none.return_value": signal}),
                None, None, Mock(**{"first.return_value": None}), None, None,
                Mock(**{"one.return_value": released}),
            ]
            response = client.post(f"{path}/release", json=body)
        else:
            conn.execute.side_effect = [*scheduled_reads, active]
            response = client.get(REASONS if route == "list" else path)
        assert response.status_code == 200, response.text
        payload = response.json()
        if route == "list":
            (payload,) = payload["items"]
        assert payload["id"] == str(reason_id)
        assert payload["status"] == ("released" if route == "release" else "active")
        return payload, automatic


def test_reason_response_has_no_top_level_machine_checkable(
    reason_response: tuple[dict[str, Any], bool],
) -> None:
    reason, _ = reason_response
    assert "machine_checkable" not in reason


def test_reason_release_condition_keeps_machine_checkable(
    reason_response: tuple[dict[str, Any], bool],
) -> None:
    reason, automatic = reason_response
    assert reason["release_condition"]["machine_checkable"] is automatic
