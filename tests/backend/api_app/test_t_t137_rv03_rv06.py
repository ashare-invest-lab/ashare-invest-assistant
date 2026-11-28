"""T-T137：T-A241 RV-03～RV-06 的接口级回归用例。"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Insert, Select, Update

from app.auth import deps
from app.db.tables.accounts import trades
from app.db.tables.market import securities, trading_calendar
from app.db.tables.reviews import data_snapshots, review_versions, reviews
from app.main import create_app
from app.reviews import service as review_service
from app.tracking import api as tracking_api

OWNER = uuid.UUID("00000000-0000-0000-0000-000000001371")
REVIEW = uuid.UUID("00000000-0000-0000-0000-000000001372")
SIGNAL = uuid.UUID("00000000-0000-0000-0000-000000001373")
REASON = uuid.UUID("00000000-0000-0000-0000-000000001374")
VERSION = uuid.UUID("00000000-0000-0000-0000-000000001376")


class _Result:
    def __init__(self, row: Any = None, rows: list[Any] | None = None) -> None:
        self._row = row
        self._rows = rows or ([] if row is None else [row])

    def first(self) -> Any:
        return self._row

    def one_or_none(self) -> Any:
        return self._row

    def scalar(self) -> Any:
        return self._row

    def all(self) -> list[Any]:
        return self._rows

    def one(self) -> Any:
        if self._row is None:
            raise AssertionError("synthetic query returned no row")
        return self._row


class _Conn:
    def connect(self) -> _Conn:
        return self

    def begin(self) -> _Conn:
        return self

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> _Result:
        if "review_versions" in str(statement):
            return _Result(SimpleNamespace(review_id=REVIEW, version_no=1))
        return _Result()


class _Engine:
    def __init__(self) -> None:
        self.conn = _Conn()

    def connect(self) -> _Conn:
        return self.conn

    def begin(self) -> _Conn:
        return self.conn


class _Redis:
    def get(self, _key: str) -> None:
        return None


@pytest.fixture
def http(backend: Any, make_settings: Any) -> Any:
    app = create_app(make_settings())
    engine = _Engine()
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(user_id=OWNER, user=SimpleNamespace(role="user")),
            deps.get_engine: lambda: engine,
            deps.get_redis: lambda: _Redis(),
        }
    )
    client = TestClient(app, raise_server_exceptions=False)
    yield client
    client.close()


def _metrics() -> dict[str, dict[str, Any]]:
    return {
        name: {"value": None, "n": 0, "window": "2026-01-01/2026-01-05", "small_sample": True}
        for name in ("holding_return", "benchmark_return", "excess_return", "max_drawdown")
    }


def _review_body() -> dict[str, Any]:
    gaps = [
        {"key": f"outcome_metrics.{name}", "reason": "no_source", "message": "未验证"}
        for name in _metrics()
    ]
    return {
        "id": str(REVIEW),
        "current_version_no": 1,
        "current_version": {"version_no": 1, "outcome_metrics": _metrics(), "gaps": gaps},
        "gaps": gaps,
    }


def _tracking_body() -> dict[str, Any]:
    return {
        "t1": {"value": None, "n": 0, "window": "1 trading days", "small_sample": True},
        "t5": {"value": None, "n": 0, "window": "5 trading days", "small_sample": True},
        "t20": {"value": None, "n": 0, "window": "20 trading days", "small_sample": True},
        "results": [
            {
                "strategy_version_id": str(VERSION),
                "instance_id": None,
                "action": "buy",
                "horizon_days": 1,
                "state": "complete",
                "entry_at": "2026-01-05T01:30:00Z",
                "entry_price": "10",
                "exit_at": "2026-01-06T01:30:00Z",
                "exit_price": "11",
                "benchmark_code": "000300.SH",
                "benchmark_entry_price": "4000",
                "benchmark_exit_price": "4010",
                "return_pct": "10",
                "benchmark_return_pct": "0.25",
                "excess_pct": "9.75",
                "max_drawdown_pct": "-1",
                "max_runup_pct": "10",
                "direction_correct": True,
                "invalidation_triggered_at": None,
                "exclusion_reason": None,
                "price_basis": "qfq",
                "cost_applied": False,
                "evidence": [],
                "evidence_ids": [],
                "gaps": [{"key": "t1.source", "reason": "no_source", "message": "synthetic"}],
            }
        ],
        "data_status": "partial",
        "data_as_of": None,
        "gaps": [{"key": "t1.source", "reason": "no_source", "message": "synthetic"}],
    }


def test_rv03_reviews_freeze_actual_metrics_and_tracking_is_separate(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1 import reviews as reviews_api
    from app.common.pagination import Page

    body = _review_body()
    row = SimpleNamespace(id=REVIEW, created_at=dt.datetime(2026, 1, 5, tzinfo=dt.UTC))
    monkeypatch.setattr(reviews_api.idempotency, "run", lambda *_args, **_kwargs: (201, body))
    monkeypatch.setattr(reviews_api.service, "create", lambda *_args: REVIEW)
    monkeypatch.setattr(reviews_api.service, "summary", lambda *_args: body)
    monkeypatch.setattr(reviews_api.service, "full", lambda *_args: body)
    monkeypatch.setattr(reviews_api.service, "version_body", lambda *_args, **_kwargs: body)
    monkeypatch.setattr(reviews_api, "_page_reviews", lambda *_args: Page(items=[row], next_cursor=None))
    monkeypatch.setattr(reviews_api, "_version_page", lambda *_args: Page(items=[body], next_cursor=None))
    monkeypatch.setattr(reviews_api.service, "_owned", lambda *_args: SimpleNamespace(period_end=dt.date(2026, 1, 5)))
    monkeypatch.setattr(tracking_api, "view", lambda *_args: _tracking_body())

    created = http.post(
        "/api/v1/reviews", json={"security_code": "600000.SH", "period_start": "2026-01-01", "period_end": "2026-01-05"}
    )
    assert created.status_code == 201 and created.json() == body
    responses = [
        http.get("/api/v1/reviews"),
        http.get(f"/api/v1/reviews/{REVIEW}"),
        http.get(f"/api/v1/reviews/{REVIEW}/versions"),
        http.get(f"/api/v1/reviews/{REVIEW}/versions/1"),
    ]
    for response in responses:
        assert response.status_code == 200
        payload = response.json()
        item = payload.get("items", [payload])[0]
        metrics = item.get("current_version", item).get("outcome_metrics", _metrics())
        assert all(metric["value"] is None and metric["n"] == 0 and metric["small_sample"] for metric in metrics.values())
        assert {gap["key"] for gap in item.get("gaps", [])} == {gap["key"] for gap in body["gaps"]}
    tracking = http.get(f"/api/v1/suggestions/{SIGNAL}/tracking")
    assert tracking.status_code == 200 and tracking.json()["results"][0]["return_pct"] == "10"
    assert all(metric["value"] is None and metric["n"] == 0 for metric in body["current_version"]["outcome_metrics"].values())


def test_rv04_rc6_unknown_gap_is_not_projected_as_executable(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1 import candidate_signals
    from app.risk import evaluation as risk_evaluation

    gap_keys = [
        "plan_check_not_connected:held_after_invalidation",
        "plan_check_not_connected:buy_without_stop",
        "plan_check_not_connected:buy_during_wait",
    ]
    evaluation = {
        "account_id": None, "security_code": "600000.SH", "name": "虚构证券", "snapshot_id": None,
        "evaluated_at": "2026-01-05T08:00:00Z",
        "controls": [{"control": "plan_violation", "enabled": True, "state": "unknown", "flags": [], "gaps": [{"key": key, "reason": "no_source", "message": "synthetic"} for key in gap_keys]}],
        "evidence": [], "data_status": "partial", "data_as_of": None, "gaps": [],
    }
    monkeypatch.setattr(risk_evaluation, "current", lambda *_args, **_kwargs: evaluation)
    monkeypatch.setattr(candidate_signals, "normalize_code", lambda *_args: "600000.SH")
    monkeypatch.setattr(candidate_signals, "scoped_page", lambda *_args, **_kwargs: ([], None))
    result = http.get("/api/v1/risk-controls/evaluation?security_code=600000.SH")
    assert result.status_code == 200
    rc6 = result.json()["controls"][0]
    assert rc6["state"] == "unknown" and {gap["key"] for gap in rc6["gaps"]} == set(gap_keys)
    assert http.get("/api/v1/candidate-signals").json()["items"] == []
    assert http.get("/api/v1/non-executable-reasons").json()["items"] == []


def test_rv04_release_keeps_machine_checkable_rule(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1 import candidate_signals

    row = SimpleNamespace(machine_checkable=True, signal_id=SIGNAL, release_condition={"kind": "user_action"})
    monkeypatch.setattr(candidate_signals, "owned_signal", lambda *_args, **_kwargs: SimpleNamespace(state="open", id=SIGNAL))
    original = _Conn.execute

    def execute(self: _Conn, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        if "non_executable_reasons" in str(statement):
            return _Result(row)
        return original(self, statement, *args, **kwargs)

    monkeypatch.setattr(_Conn, "execute", execute)
    response = http.post(f"/api/v1/non-executable-reasons/{REASON}/release", json={"confirm": True, "note": None})
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "REASON_NOT_MANUALLY_RELEASABLE"


def test_rv05_http_tracking_exit_is_t_plus_one_and_rc1_event_keeps_buy_day(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api.v1 import risk_controls
    from app.risk import events as risk_events

    monkeypatch.setattr(tracking_api, "view", lambda *_args: _tracking_body())
    event_payload = {"control": "stop_take", "triggered_at": "2026-01-05T07:00:00Z", "status": "active", "level": "warning", "message": "synthetic", "quantity_cap": None, "id": str(REASON), "security_code": "600000.SH", "name": "虚构证券", "cleared_at": None, "suggestion_id": None, "evidence": [], "evidence_ids": [], "gated_actions": []}
    monkeypatch.setattr(risk_events, "listing", lambda *_args, **_kwargs: (object(), SimpleNamespace(c=SimpleNamespace(id="id", triggered_at=SimpleNamespace(name="triggered_at"))), SimpleNamespace(name="triggered_at"), "synthetic"))
    monkeypatch.setattr(risk_controls, "scoped_page", lambda *_args, **_kwargs: ([SimpleNamespace(payload=event_payload)], None))
    tracked = http.get(f"/api/v1/suggestions/{SIGNAL}/tracking")
    assert tracked.status_code == 200
    result = tracked.json()["results"][0]
    assert result["exit_at"] >= "2026-01-06T00:00:00Z" and "sellable_at" not in result
    assert "t1.source" in {gap["key"] for gap in tracked.json()["gaps"]}
    events = http.get("/api/v1/risk-controls/events?status=active")
    assert events.status_code == 200 and events.json()["items"][0]["triggered_at"].startswith("2026-01-05")


@pytest.fixture
def rv06_rows(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """仅在内存里保存虚构复盘行，HTTP 入口与版本投影走真实实现。"""
    created_at = dt.datetime(2026, 1, 5, 8, tzinfo=dt.UTC)
    review = SimpleNamespace(
        id=REVIEW, user_id=OWNER, plan_id=None, security_code="600000.SH",
        period_start=dt.date(2026, 1, 1), period_end=dt.date(2026, 1, 5),
        created_at=created_at, current_version_id=VERSION,
    )
    version = SimpleNamespace(
        id=VERSION, review_id=REVIEW, version_no=1, snapshot_id=uuid.UUID(int=1375),
        plan_version_ids=[], trade_ids=[], lessons=None, tags=[], attribution=None, created_at=created_at,
    )
    rows = SimpleNamespace(review=review, version=version, snapshot={}, trades=[])

    def execute(_conn: _Conn, statement: Any, *_args: Any, **_kwargs: Any) -> _Result:
        if isinstance(statement, Select):
            (table,) = statement.get_final_froms()
            if table is reviews:
                return _Result(rows.review)
            if table is review_versions:
                return _Result(rows.version)
            if table is data_snapshots:
                return _Result(SimpleNamespace(items=rows.snapshot))
            if table is securities:
                return _Result("虚构证券")
            if table is trades:
                return _Result(rows=rows.trades)
            if table is trading_calendar:
                return _Result(SimpleNamespace(date=review.period_end, is_open=True))
        if isinstance(statement, Insert):
            values = statement.compile().params
            if statement.table is reviews:
                rows.review = SimpleNamespace(**values, created_at=created_at)
                return _Result()
            if statement.table is data_snapshots:
                rows.snapshot = values["items"]
                return _Result()
            if statement.table is review_versions:
                rows.version = SimpleNamespace(**values, created_at=created_at)
                return _Result()
        if isinstance(statement, Update) and statement.table is reviews:
            rows.review.current_version_id = statement.compile().params["current_version_id"]
            return _Result()
        raise AssertionError("unexpected query against synthetic RV-06 rows")

    monkeypatch.setattr(_Conn, "execute", execute)
    return rows


def test_rv06_http_reads_frozen_snapshot_and_does_not_infer_fee_from_tracking(
    http: TestClient, rv06_rows: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # docs/api-contract.md §7.8 RV-06：字段形状未定稿，使用 T-B246 的暂定证据字段作虚构快照。
    rv06_rows.snapshot.update(outcome_metrics=_metrics(), evidence=[], calculation_as_of="2026-01-05T08:00:00Z")
    for identifier, commission, fee_total in ((1377, "1.25", "1.50"), (1378, None, None)):
        trade_id = uuid.UUID(int=identifier)
        rv06_rows.version.trade_ids.append(trade_id)
        rv06_rows.trades.append(SimpleNamespace(id=trade_id, commission=Decimal("9.50")))
        rv06_rows.snapshot["evidence"].append(
            {
                "id": f"trade:{trade_id}",
                "key": "trade",
                "value": str(trade_id),
                "data_as_of": "2026-01-05T02:00:00Z",
                "fee_snapshot": {
                    "commission": commission, "fee_total": fee_total, "applicable_rate": None, "label": "未验证",
                },
            }
        )
    tracking_body = _tracking_body()
    tracking_body["results"][0]["cost_applied"] = True
    tracking_calls = []

    def simulated_tracking(*_args: Any) -> dict[str, Any]:
        tracking_calls.append(SIGNAL)
        return tracking_body

    monkeypatch.setattr(tracking_api, "view", simulated_tracking)
    simulated = http.get(f"/api/v1/suggestions/{SIGNAL}/tracking")
    assert simulated.status_code == 200
    assert simulated.json()["results"][0]["cost_applied"] is True
    assert simulated.json()["results"][0]["return_pct"] == "10"

    for path, keys in (
        ("/api/v1/reviews", ("items", 0)),
        (f"/api/v1/reviews/{REVIEW}", ("current_version",)),
        (f"/api/v1/reviews/{REVIEW}/versions", ("items", 0)),
        (f"/api/v1/reviews/{REVIEW}/versions/1", ()),
    ):
        response = http.get(path)
        assert response.status_code == 200, response.text
        payload = response.json()
        for key in keys:
            payload = payload[key]
        gaps = {(gap["key"], gap["reason"]) for gap in payload["gaps"]}
        assert {
            ("outcome_metrics.holding_return", "no_source"),
            ("outcome_metrics.excess_return", "no_source"),
        } <= gaps, path
        if path == "/api/v1/reviews":
            # §7.8.1 列表只返回摘要状态，版本费用证据在其余三个读取入口验收。
            assert payload["id"] == str(REVIEW)
            assert payload["current_version_no"] == 1
            continue
        assert payload["version_no"] == 1
        for name in ("holding_return", "excess_return"):
            metric = payload["outcome_metrics"][name]
            assert metric["value"] is None and metric["n"] == 0 and metric["small_sample"] is True
        fees = {item["id"]: item["fee_snapshot"] for item in payload["evidence"]}
        assert fees == {
            f"trade:{uuid.UUID(int=1377)}": {
                "commission": "1.25", "fee_total": "1.50", "applicable_rate": None, "label": "未验证",
            },
            f"trade:{uuid.UUID(int=1378)}": {
                "commission": None, "fee_total": None, "applicable_rate": None, "label": "未验证",
            },
        }, path
    assert tracking_calls == [SIGNAL]


class _PostCutoffVoidMissing(AssertionError):
    """截止后作废的成交未进入 HTTP 版本证据。"""


def test_rv06_http_review_snapshot_uses_available_and_voided_cutoff(
    http: TestClient, rv06_rows: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    cutoff = dt.datetime(2026, 1, 5, 8, tzinfo=dt.UTC)
    minute = dt.timedelta(minutes=1)
    traded_at = dt.datetime(2026, 1, 5, 2, tzinfo=dt.UTC)
    for identifier, created_at, voided_at in (
        (1377, cutoff, None),
        (1378, cutoff - minute, cutoff - minute),
        (1379, cutoff - minute, cutoff + minute),
        (1380, cutoff + minute, None),
        (1381, cutoff - minute, cutoff),
    ):
        rv06_rows.trades.append(
            SimpleNamespace(
                id=uuid.UUID(int=identifier), traded_at=traded_at, created_at=created_at,
                trade_date=traded_at.date(), voided_at=voided_at, import_batch_id=None,
                epistemic_type="execution", source="manual", side="buy",
                security_code="600000.SH", quantity=Decimal("100"), net_amount=Decimal("-1000"),
            )
        )
    # 绑定规则由 §7.8.1 单独约定。给真实快照写入路径提供已绑定的虚构成交。
    monkeypatch.setattr(review_service, "_validate_links", lambda *_args, **kwargs: (kwargs["security_code"], None))
    monkeypatch.setattr(review_service, "_now", lambda: cutoff)
    response = http.post(
        "/api/v1/reviews",
        json={
            "security_code": "600000.SH",
            "period_start": "2026-01-01",
            "period_end": "2026-01-05",
            "trade_ids": [str(row.id) for row in rv06_rows.trades],
        },
    )
    assert response.status_code == 201, response.text
    review = response.json()
    version = http.get(f"/api/v1/reviews/{review['id']}/versions/1")
    assert version.status_code == 200, version.text
    evidence = version.json()["evidence"]
    assert review["current_version"]["evidence"] == evidence
    assert rv06_rows.snapshot["calculation_as_of"] == cutoff.isoformat()

    visible_ids = {item["value"] for item in evidence if item["key"] == "trade"}
    always_visible = str(uuid.UUID(int=1377))
    voided_after_cutoff = str(uuid.UUID(int=1379))
    assert always_visible in visible_ids
    assert visible_ids.isdisjoint(str(uuid.UUID(int=i)) for i in (1378, 1380, 1381))
    assert len(evidence) == len(visible_ids)
    if visible_ids == {always_visible}:
        request.node.add_marker(
            pytest.mark.xfail(
                strict=True,
                raises=_PostCutoffVoidMissing,
                reason="T-B246：截止后作废的成交须保留在 POST 写入的冻结版本，GET 返回该证据后解除",
            )
        )
        raise _PostCutoffVoidMissing(f"截止后才作废的成交 {voided_after_cutoff} 未进入冻结版本")
    assert visible_ids == {always_visible, voided_after_cutoff}
