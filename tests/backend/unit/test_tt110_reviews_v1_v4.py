"""T-T110 /reviews V1--V4 离线契约测试，仅使用虚构用户、证券和 UUID。"""

from __future__ import annotations

import datetime as dt
import socket
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import Null

pytestmark = pytest.mark.unit

OWNER = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER = uuid.UUID("22222222-2222-4222-8222-222222222222")
REVIEW_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
VERSION_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")
OWN_PLAN = uuid.UUID("77777777-7777-4777-8777-777777777777")
OTHER_PLAN = uuid.UUID("55555555-5555-4555-8555-555555555555")
OTHER_TRADE = uuid.UUID("66666666-6666-4666-8666-666666666666")
NULL_TRADED_AT_TRADE = uuid.UUID("99999999-9999-4999-8999-999999999991")
IMPORT_BATCH_ID = uuid.UUID("99999999-9999-4999-8999-999999999992")
OWN_ACCOUNT = uuid.UUID("99999999-9999-4999-8999-999999999993")
SYNTHETIC_CODE = "000000.SZ"
OUTCOME_METRIC_NAMES = (
    "holding_return",
    "benchmark_return",
    "excess_return",
    "max_drawdown",
)
GAP_REASONS = {
    "no_source",
    "not_yet_published",
    "upstream_error",
    "quota_deferred",
    "user_input_missing",
    "data_licence_unavailable",
    "not_applicable",
    "suspended",
}


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*args: object, **kwargs: object) -> None:
        pytest.fail("T-T110 离线契约测试尝试建立网络连接")

    monkeypatch.setattr(socket, "getaddrinfo", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
    monkeypatch.setattr(socket, "create_connection", reject)


class SyntheticRow:
    """可同时满足 SQLAlchemy Row 的属性与 mapping 读取。"""

    def __init__(self, **values: Any) -> None:
        self.__dict__.update(values)

    @property
    def _mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)


class SyntheticResult:
    def __init__(self, rows: list[SyntheticRow]) -> None:
        self.rows = rows

    def all(self) -> list[SyntheticRow]:
        return list(self.rows)

    def first(self) -> SyntheticRow | None:
        return self.rows[0] if self.rows else None

    def one(self) -> SyntheticRow:
        assert len(self.rows) == 1
        return self.rows[0]

    def scalar(self) -> Any:
        row = self.first()
        return None if row is None else getattr(row, "value", getattr(row, "name", row))


class SyntheticDB:
    """内存假 Engine/Connection，仅提供合成行。"""

    def __init__(self) -> None:
        start, end = dt.date(2026, 1, 1), dt.date(2026, 1, 2)
        created_at = dt.datetime(2026, 1, 3, tzinfo=dt.UTC)
        snapshot_id = uuid.UUID("88888888-8888-4888-8888-888888888888")
        self.reviews = [SyntheticRow(
            id=REVIEW_ID,
            user_id=OWNER,
            plan_id=OWN_PLAN,
            security_code=SYNTHETIC_CODE,
            name="合成复盘",
            period_start=start,
            period_end=end,
            current_version_id=VERSION_ID,
            current_version_no=1,
            created_at=created_at,
        )]
        self.versions = [SyntheticRow(
            id=VERSION_ID,
            review_id=REVIEW_ID,
            version_no=1,
            plan_version_ids=[VERSION_ID],
            trade_ids=[NULL_TRADED_AT_TRADE],
            snapshot_id=snapshot_id,
            lessons="合成经验",
            tags=["synthetic"],
            attribution={
                "judgement": [{"condition_text": "条件", "fulfilled": True, "note": None}],
                "execution": [],
                "market": [],
            },
            created_at=created_at,
        )]
        self.snapshots = [SyntheticRow(
            id=snapshot_id,
            user_id=OWNER,
            items={
                "data_status": "unavailable",
                "data_as_of": None,
                "calculation_as_of": "2026-01-03T12:00:00+00:00",
                "outcome_metrics": {
                    name: {
                        "value": None,
                        "n": 0,
                        "window": f"{start}/{end}",
                        "small_sample": True,
                    }
                    for name in OUTCOME_METRIC_NAMES
                },
                "gaps": [
                    {"key": f"outcome_metrics.{key}", "reason": "no_source", "message": "指标缺少可追溯来源"}
                    for key in OUTCOME_METRIC_NAMES
                ],
            },
        )]
        self.plans = [SyntheticRow(id=OWN_PLAN, user_id=OWNER, security_code=SYNTHETIC_CODE)]
        self.plan_versions = [SyntheticRow(
            id=VERSION_ID,
            plan_id=OWN_PLAN,
            security_code=SYNTHETIC_CODE,
            version_no=1,
            created_at=dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
        )]
        self.import_batches = [SyntheticRow(
            id=IMPORT_BATCH_ID,
            user_id=OWNER,
            account_id=OWN_ACCOUNT,
            status="committed",
            committed_at=dt.datetime(2026, 1, 2, 6, 45, tzinfo=dt.UTC),
        )]
        trade = SyntheticRow(
            id=NULL_TRADED_AT_TRADE,
            user_id=OWNER,
            account_id=OWN_ACCOUNT,
            security_code=SYNTHETIC_CODE,
            plan_version_id=VERSION_ID,
            side="buy",
            quantity="1",
            price="1",
            net_amount="-1",
            source="import",
            epistemic_type="execution",
            trade_date=end,
            traded_at=None,
            created_at=dt.datetime(2026, 1, 2, 6, 30, tzinfo=dt.UTC),
            import_batch_id=IMPORT_BATCH_ID,
            voided_at=None,
        )
        self.trades = [trade, SyntheticRow(**{
            **trade._mapping, "id": OTHER_TRADE, "user_id": OTHER, "account_id": uuid.UUID(int=2),
            "source": "manual", "import_batch_id": None, "plan_version_id": None,
        })]
        self.securities = [SyntheticRow(code=SYNTHETIC_CODE, name="合成证券")]

    def connection(self) -> "SyntheticConnection":
        return SyntheticConnection(self)


class SyntheticConnection:
    def __init__(self, db: SyntheticDB) -> None:
        self.db = db

    def __enter__(self) -> "SyntheticConnection":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    @staticmethod
    def _value(value: Any) -> Any:
        if isinstance(value, Null):
            return None
        return getattr(value, "value", value)

    @classmethod
    def _matches(cls, row: SyntheticRow, clause: Any) -> bool:
        if clause is None:
            return True
        clauses = getattr(clause, "clauses", None)
        if clauses is not None:
            operator = getattr(clause, "operator", None)
            values = [cls._matches(row, item) for item in clauses]
            if operator is operators.and_:
                return all(values)
            if operator is operators.or_:
                return any(values)
        left = getattr(clause, "left", None)
        right = getattr(clause, "right", None)
        operator = getattr(clause, "operator", None)
        if left is None or right is None:
            return True
        if hasattr(left, "clauses") and hasattr(right, "clauses"):
            lhs = [getattr(row, getattr(item, "name", ""), None) for item in left.clauses]
            rhs = [cls._value(item) for item in right.clauses]
            return tuple(lhs) < tuple(rhs) if operator is operators.lt else True
        name = getattr(left, "name", None)
        actual = getattr(row, name, None)
        expected = getattr(row, getattr(right, "name", ""), None) if hasattr(right, "table") else cls._value(right)
        if operator is operators.eq:
            return actual == expected
        if operator is operators.ne:
            return actual != expected
        if operator is operators.lt:
            return actual < expected
        if operator is operators.in_op:
            return actual in expected
        if operator is operators.is_:
            return actual is expected
        return True

    @classmethod
    def _filter(cls, rows: list[SyntheticRow], statement: Any) -> list[SyntheticRow]:
        for clause in getattr(statement, "_where_criteria", ()):
            rows = [row for row in rows if cls._matches(row, clause)]
        order_by = getattr(statement, "_order_by_clauses", ())
        for ordering in reversed(order_by):
            column = getattr(ordering, "element", ordering)
            name = getattr(column, "name", None)
            if name:
                rows.sort(key=lambda row: getattr(row, name, None), reverse=bool(getattr(ordering, "modifier", None) is operators.desc_op))
        limit = getattr(getattr(statement, "_limit_clause", None), "value", None)
        if limit is not None:
            rows = rows[: int(limit)]
        return rows

    def _rows_for(self, statement: Any) -> list[SyntheticRow]:
        text = str(statement).lower()
        if "review_versions" in text:
            rows = self.db.versions
        elif "plan_versions" in text:
            rows = self.db.plan_versions
        elif "data_snapshots" in text:
            rows = self.db.snapshots
        elif "action_plans" in text:
            rows = self.db.plans
        elif "trades" in text:
            rows = self.db.trades
        elif "import_batches" in text:
            rows = self.db.import_batches
        elif "securities" in text:
            rows = self.db.securities
        else:
            rows = self.db.reviews
        if "join app.action_plans" in text:
            rows = [
                SyntheticRow(
                    id=item.id,
                    plan_id=item.plan_id,
                    security_code=item.security_code,
                    user_id=next(plan.user_id for plan in self.db.plans if plan.id == item.plan_id),
                )
                for item in self.db.plan_versions
                if any(plan.id == item.plan_id for plan in self.db.plans)
            ]
        return self._filter(list(rows), statement)

    def _insert(self, statement: Any) -> SyntheticResult:
        table = getattr(statement, "table", None)
        values = dict(statement.compile().params)
        name = getattr(table, "name", "")
        if name == "data_snapshots":
            self.db.snapshots.append(SyntheticRow(**values))
            return SyntheticResult([])
        if name == "review_versions":
            row = SyntheticRow(created_at=dt.datetime.now(dt.UTC), **values)
            self.db.versions.append(row)
            return SyntheticResult([row])
        if name == "reviews":
            row = SyntheticRow(created_at=dt.datetime.now(dt.UTC), **values)
            self.db.reviews.append(row)
            return SyntheticResult([row])
        return SyntheticResult([])

    def _update(self, statement: Any) -> SyntheticResult:
        values = dict(statement.compile().params)
        table = getattr(statement, "table", None)
        name = getattr(table, "name", "")
        identifier = values.get("id_1")
        rows = self.db.reviews if name == "reviews" else self.db.versions
        for row in rows:
            if identifier is None or getattr(row, "id", None) == identifier:
                for key, value in values.items():
                    if key != "id_1":
                        setattr(row, key, value)
        return SyntheticResult([])

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> SyntheticResult:
        if getattr(statement, "is_insert", False):
            return self._insert(statement)
        if getattr(statement, "is_update", False):
            return self._update(statement)
        rows = self._rows_for(statement)
        columns = getattr(statement, "selected_columns", ())
        if len(columns) == 1:
            name = getattr(columns[0], "name", None)
            rows = [SyntheticRow(**{"value": getattr(row, name, None), name: getattr(row, name, None)}) for row in rows]
        return SyntheticResult(rows)


class SyntheticEngine:
    def __init__(self, db: SyntheticDB) -> None:
        self.db = db

    def connect(self) -> SyntheticConnection:
        return self.db.connection()

    def begin(self) -> SyntheticConnection:
        return self.db.connection()


@dataclass
class World:
    client: TestClient
    db: SyntheticDB


@pytest.fixture
def world() -> World:
    from app.auth import deps
    from app.config import Settings, get_settings
    from app.main import create_app

    db = SyntheticDB()
    engine = SyntheticEngine(db)
    auth = SimpleNamespace(user_id=OWNER, user=SimpleNamespace(id=OWNER))
    settings = Settings(
        app_env="test",
        database_url=None,
        redis_url=None,
    )

    class MemoryRedis:
        def __init__(self) -> None:
            self.data: dict[str, str] = {}

        def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> bool:
            if nx and key in self.data:
                return False
            self.data[key] = value
            return True

        def get(self, key: str) -> str | None:
            return self.data.get(key)

        def delete(self, key: str) -> None:
            self.data.pop(key, None)

    redis = MemoryRedis()
    app = create_app(settings)
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.current_auth] = lambda: auth
    app.dependency_overrides[deps.get_redis] = lambda: redis
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as client:
        yield World(client=client, db=db)
    app.dependency_overrides.clear()


def assert_error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert error["code"] == code
    assert isinstance(error["message"], str) and error["message"]
    return error


def assert_empty_stat(metric: Any) -> None:
    # docs/api-contract.md §7.8.1、§7.8.4；app/reviews/service.py 的 version_body 读冻结窗口。
    assert isinstance(metric, dict)
    assert set(metric) == {"value", "n", "window", "small_sample"}
    assert metric["value"] is None
    assert type(metric["n"]) is int and metric["n"] == 0
    assert metric["window"] == "2026-01-01/2026-01-02"
    assert metric["small_sample"] is True


def assert_no_calculation_as_of(value: Any) -> None:
    if isinstance(value, dict):
        assert "calculation_as_of" not in value
        for nested in value.values():
            assert_no_calculation_as_of(nested)
    elif isinstance(value, list):
        for nested in value:
            assert_no_calculation_as_of(nested)


def assert_metric_gaps(gaps: Any, *, reason: str) -> None:
    assert isinstance(gaps, list)
    for item in gaps:
        assert isinstance(item, dict) and set(item) == {"key", "reason", "message"}
        assert isinstance(item["key"], str)
        assert isinstance(item["reason"], str) and item["reason"] in GAP_REASONS
        assert isinstance(item["message"], str) and item["message"]
    assert {(item["key"], item["reason"]) for item in gaps} == {
        (f"outcome_metrics.{key}", reason) for key in OUTCOME_METRIC_NAMES
    }


def valid_review(**overrides: Any) -> dict[str, Any]:
    body = {
        "plan_id": str(OWN_PLAN),
        "security_code": SYNTHETIC_CODE,
        "period_start": "2026-01-01",
        "period_end": "2026-01-02",
        "plan_version_ids": [str(VERSION_ID)],
        "trade_ids": [],
        "lessons": "合成经验",
        "tags": ["synthetic"],
        "judgement": [{"condition_text": "条件", "fulfilled": True, "note": None}],
    }
    body.update(overrides)
    return body


def valid_version(**overrides: Any) -> dict[str, Any]:
    return {**valid_review(), "base_version_no": 1, **overrides}


@pytest.fixture
def foreign_review(world: World) -> SyntheticRow:
    world.db.plans.append(SyntheticRow(id=OTHER_PLAN, user_id=OTHER, security_code=SYNTHETIC_CODE))
    review = SyntheticRow(**{
        **world.db.reviews[0]._mapping,
        "id": OTHER, "user_id": OTHER, "plan_id": OTHER_PLAN, "name": "他人复盘",
        "current_version_id": None, "current_version_no": None,
    })
    world.db.reviews.append(review)
    return review


def create_review(world: World, **overrides: Any) -> dict[str, Any]:
    response = world.client.post("/api/v1/reviews", json=valid_review(**overrides))
    assert response.status_code == 201, response.json()
    return response.json()


def test_v1_list_owned_rows_and_datastatusblock(world: World, foreign_review: SyntheticRow) -> None:
    response = world.client.get("/api/v1/reviews?limit=2")
    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"items", "next_cursor"}
    assert isinstance(payload["items"], list)
    for item in payload["items"]:
        assert {
            "id", "plan_id", "security_code", "name", "period_start", "period_end",
            "current_version_no", "created_at",
        } <= set(item)
        assert item["current_version_no"] is None or (
            isinstance(item["current_version_no"], int) and item["current_version_no"] >= 1
        )
    assert any(item["id"] == str(REVIEW_ID) for item in payload["items"])
    for item in payload["items"]:
        assert {"data_status", "data_as_of", "gaps"} <= set(item)
        assert isinstance(item["data_status"], str)
        assert_metric_gaps(item["gaps"], reason="no_source")
    assert all(item["id"] != str(foreign_review.id) for item in payload["items"])
    assert_no_calculation_as_of(payload)


def test_v1_empty_list_and_stable_cursor_boundary(world: World) -> None:
    own = world.db.reviews.pop()
    empty = world.client.get("/api/v1/reviews?limit=2")
    assert empty.status_code == 200
    assert empty.json() == {"items": [], "next_cursor": None}

    newer_id = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    world.db.reviews.extend([own, SyntheticRow(**{**own._mapping, "id": newer_id})])
    first = world.client.get("/api/v1/reviews?limit=1")
    assert first.status_code == 200
    assert [item["id"] for item in first.json()["items"]] == [str(newer_id)]
    cursor = first.json()["next_cursor"]
    assert isinstance(cursor, str) and cursor
    second = world.client.get("/api/v1/reviews?limit=1", params={"cursor": cursor})
    assert second.status_code == 200
    assert [item["id"] for item in second.json()["items"]] == [str(own.id)]
    assert second.json()["next_cursor"] is None


def test_v1_invalid_cursor_is_400_invalid_cursor(world: World) -> None:
    assert_error(
        world.client.get("/api/v1/reviews?cursor=not-a-valid-cursor"),
        400,
        "INVALID_CURSOR",
    )


def test_v1_detail_has_current_version_timeline_and_parseable_empty_stats(world: World) -> None:
    response = world.client.get(f"/api/v1/reviews/{REVIEW_ID}")
    assert response.status_code == 200
    payload = response.json()
    calculation_as_of = world.db.snapshots[0].items["calculation_as_of"]
    assert world.db.versions[0].snapshot_id == world.db.snapshots[0].id
    assert isinstance(calculation_as_of, str)
    dt.datetime.fromisoformat(calculation_as_of)
    assert {"current_version", "timeline"} <= set(payload)
    assert "data_as_of" in payload
    assert payload["current_version_no"] == 1
    assert isinstance(payload["timeline"], list)
    assert all(isinstance(item["kind"], str) for item in payload["timeline"])
    assert_metric_gaps(payload["gaps"], reason="no_source")
    assert_metric_gaps(payload["current_version"]["gaps"], reason="no_source")
    for key in OUTCOME_METRIC_NAMES:
        assert_empty_stat(payload["current_version"]["outcome_metrics"][key])
    assert_no_calculation_as_of(payload)


def test_v1_missing_current_version_is_nullable_and_consistent(world: World) -> None:
    historical_id = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
    world.db.reviews.append(SyntheticRow(**{
        **world.db.reviews[0]._mapping, "id": historical_id, "plan_id": None, "name": "缺版本历史复盘",
        "current_version_id": None, "current_version_no": None,
    }))
    response = world.client.get(f"/api/v1/reviews/{historical_id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["current_version_no"] is None
    assert payload["current_version"] is None
    listed = world.client.get("/api/v1/reviews")
    assert listed.status_code == 200
    summary = next(item for item in listed.json()["items"] if item["id"] == str(historical_id))
    assert summary["current_version_no"] is None
    for item in (payload, summary):
        assert item["data_status"] == "unavailable"
        assert item["data_as_of"] is None
        assert [(gap["key"], gap["reason"]) for gap in item["gaps"]] == [("outcome_metrics", "no_source")]
        assert_no_calculation_as_of(item)
    assert payload["gaps"] == summary["gaps"]


def test_v1_unknown_or_other_owner_is_404_without_leak(world: World, foreign_review: SyntheticRow) -> None:
    for review_id in (uuid.UUID("99999999-9999-4999-8999-999999999999"), foreign_review.id):
        error = assert_error(world.client.get(f"/api/v1/reviews/{review_id}"), 404, "NOT_FOUND")
        assert str(OTHER_PLAN) not in str(error)
        assert SYNTHETIC_CODE not in str(error)
    created = create_review(world)
    detail = world.client.get(f"/api/v1/reviews/{created['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == created["id"]


def test_v2_create_201_keeps_computed_facts_server_owned(world: World) -> None:
    payload = create_review(world)
    assert payload["current_version_no"] == 1
    assert payload["current_version"]["version_no"] == 1
    assert "outcome_metrics" in payload.get("current_version", payload)
    assert payload.get("outcome_metrics") != {"holding_return": {"value": 999}}
    assert all("holding_return" not in item for item in payload.get("judgement", []))
    assert_no_calculation_as_of(payload)


@pytest.mark.parametrize(
    "body",
    [
        valid_review(plan_id=None, security_code=SYNTHETIC_CODE),
        valid_review(plan_id=str(OWN_PLAN), security_code=None),
    ],
)
def test_v2_create_plan_only_or_security_only_boundary(world: World, body: dict[str, Any]) -> None:
    response = world.client.post("/api/v1/reviews", json=body)
    assert response.status_code == 201


@pytest.mark.parametrize(
    "body",
    [
        valid_review(plan_id=None, security_code=None),
        valid_review(period_start="2026-01-03", period_end="2026-01-02"),
        pytest.param(valid_review(plan_id=None, plan_version_ids=[], trade_ids=[str(OTHER_TRADE)]), id="foreign-trade"),
        valid_review(outcome_metrics={"holding_return": {"value": 99}}),
    ],
)
def test_v2_create_rejects_missing_scope_bad_dates_and_foreign_links(
    world: World, body: dict[str, Any]
) -> None:
    assert_error(world.client.post("/api/v1/reviews", json=body), 400, "VALIDATION_ERROR")


def test_v2_version_save_freezes_old_content(world: World) -> None:
    listed = world.client.get(f"/api/v1/reviews/{REVIEW_ID}/versions")
    assert listed.status_code == 200
    listed_payload = listed.json()
    assert_no_calculation_as_of(listed_payload)
    before = world.client.get(f"/api/v1/reviews/{REVIEW_ID}/versions/1")
    assert before.status_code == 200
    before_payload = before.json()
    old_lessons = before_payload["lessons"]
    assert_no_calculation_as_of(before_payload)
    saved = world.client.post(
        f"/api/v1/reviews/{REVIEW_ID}/versions",
        json=valid_version(lessons="新的合成经验"),
    )
    assert saved.status_code == 201
    saved_payload = saved.json()
    assert saved_payload["current_version_no"] > 1
    assert_no_calculation_as_of(saved_payload)
    after = world.client.get(f"/api/v1/reviews/{REVIEW_ID}/versions/1")
    assert after.status_code == 200
    after_payload = after.json()
    assert after_payload["lessons"] == old_lessons
    assert_no_calculation_as_of(after_payload)


def test_v2_version_base_conflict_has_current_version_no(world: World) -> None:
    error = assert_error(
        world.client.post(
            f"/api/v1/reviews/{REVIEW_ID}/versions",
            json=valid_version(base_version_no=2),
        ),
        409,
        "VERSION_CONFLICT",
    )
    assert error["details"]["current_version_no"] == 1


@pytest.mark.parametrize("method", ["patch", "delete"])
def test_v2_old_version_mutations_are_405(world: World, method: str) -> None:
    response = getattr(world.client, method)(f"/api/v1/reviews/{REVIEW_ID}/versions/1")
    assert_error(response, 405, "METHOD_NOT_ALLOWED")


def test_v3_timeline_and_judgement_preserve_three_part_attribution(world: World) -> None:
    payload = world.client.get(f"/api/v1/reviews/{REVIEW_ID}").json()
    assert any(
        any(part in str(item.get("kind", "")).lower() for part in ("plan", "trade"))
        for item in payload["timeline"]
    )
    attribution = payload["current_version"]["attribution"]
    assert attribution["judgement"][0]["fulfilled"] is True
    assert isinstance(attribution["execution"], list)
    assert isinstance(attribution["market"], list)
    assert_no_calculation_as_of(payload)


def test_v3_missing_evidence_stays_unknown_or_empty(world: World) -> None:
    attribution = world.client.get(f"/api/v1/reviews/{REVIEW_ID}").json()["current_version"]["attribution"]
    for key in ("execution", "market"):
        assert all(not item.get("evidence_ids") for item in attribution[key])


def test_v3_foreign_trade_same_security_cannot_enter_review(world: World) -> None:
    scope = {"plan_id": None, "plan_version_ids": [], "security_code": SYNTHETIC_CODE}
    response = world.client.post("/api/v1/reviews", json=valid_review(**scope, trade_ids=[str(OTHER_TRADE)]))
    assert_error(response, 400, "VALIDATION_ERROR")
    own_ids = [str(NULL_TRADED_AT_TRADE)]
    created = create_review(world, **scope, trade_ids=own_ids)
    detail = world.client.get(f"/api/v1/reviews/{created['id']}")
    assert detail.status_code == 200
    assert detail.json()["current_version"]["trade_ids"] == own_ids


def test_v4_outcome_metrics_are_stat_objects(world: World) -> None:
    payload = world.client.get(f"/api/v1/reviews/{REVIEW_ID}").json()
    metrics = payload["current_version"]["outcome_metrics"]
    assert set(metrics) == set(OUTCOME_METRIC_NAMES)
    assert_metric_gaps(payload["gaps"], reason="no_source")
    assert_metric_gaps(payload["current_version"]["gaps"], reason="no_source")
    for metric in metrics.values():
        assert_empty_stat(metric)
    assert_no_calculation_as_of(payload)


def test_v4_metrics_are_null_with_top_level_no_source_gaps(world: World) -> None:
    payload = world.client.get(f"/api/v1/reviews/{REVIEW_ID}").json()
    metrics = payload["current_version"]["outcome_metrics"]
    assert_metric_gaps(payload["gaps"], reason="no_source")
    assert_metric_gaps(payload["current_version"]["gaps"], reason="no_source")
    for name, metric in metrics.items():
        assert metric["value"] is None
        assert metric["n"] == 0
        assert metric["small_sample"] is True
        assert "gaps" not in metric


def test_v4_future_period_has_no_terminal_value(world: World) -> None:
    future = (dt.datetime.now(dt.UTC).date() + dt.timedelta(days=30)).isoformat()
    created = create_review(world, period_end=future)
    response = world.client.get(f"/api/v1/reviews/{created['id']}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["period_end"] == world.db.snapshots[-1].items["period_end"] == future
    metrics = payload["current_version"]["outcome_metrics"]
    for metric in metrics.values():
        assert metric["window"] == f"2026-01-01/{future}"
        assert metric["value"] is None
        assert metric["n"] == 0
        assert metric["small_sample"] is True
        assert "gaps" not in metric
    assert_metric_gaps(payload["gaps"], reason="no_source")
    assert_metric_gaps(payload["current_version"]["gaps"], reason="no_source")
    assert payload["data_status"] != "pending"
    assert all(item["reason"] != "not_yet_published" for item in payload["gaps"])
    assert all(
        item["reason"] != "not_yet_published"
        for item in payload["current_version"]["gaps"]
    )
    assert_no_calculation_as_of(payload)


CutoffReview = tuple[bool, dict[str, Any], dict[str, Any], dict[str, Any]]
_cutoff_fields_xfail = pytest.mark.xfail(strict=True, raises=AssertionError, reason="G-REVIEW-1128f/#351 待后端：reviews/service.py _snapshot_items trade_ids/data_as_of（api-contract §7.8.1/§7.8.4）")


@pytest.fixture(params=[("06:59", False), ("07:00", True), ("07:01", True)], ids=["14:59", "15:00", "15:01"])
def cutoff_review(
    world: World, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> CutoffReview:
    from app.reviews import service

    # docs/api-contract.md §7.8.1、§7.8.4。创建与提交均早于 07:00 UTC。
    cutoff, visible = request.param
    as_of = dt.datetime.fromisoformat(f"2026-01-02T{cutoff}:00+00:00")
    monkeypatch.setattr(service, "_now", lambda: as_of)
    created = create_review(world, plan_id=None, plan_version_ids=[], trade_ids=[str(NULL_TRADED_AT_TRADE)])
    monkeypatch.setattr(service, "_now", lambda: dt.datetime(2026, 1, 2, 7, 2, tzinfo=dt.UTC))
    detail = world.client.get(f"/api/v1/reviews/{created['id']}")
    assert detail.status_code == 200
    payload = detail.json()
    snapshot = world.db.snapshots[-1]
    assert payload["current_version"]["snapshot_id"] == str(snapshot.id)
    assert dt.datetime.fromisoformat(snapshot.items["calculation_as_of"]) == as_of
    return visible, created, payload, snapshot.items


def test_v4_null_traded_at_beijing_1500_cutoff(cutoff_review: CutoffReview) -> None:
    visible, created, payload, frozen = cutoff_review
    trade_id = str(NULL_TRADED_AT_TRADE)
    traded_at = dt.datetime(2026, 1, 2, 7, tzinfo=dt.UTC)
    evidence_id = f"trade:{trade_id}"
    for projection in (
        frozen, frozen["outcome_snapshot"], created, created["current_version"], payload, payload["current_version"]
    ):
        evidence = [
            item for item in projection["evidence"]
            if item["key"] == "trade" or item["id"] == evidence_id or item["value"] == trade_id
        ]
        assert [(item["id"], item["key"]) for item in evidence] == ([(evidence_id, "trade")] if visible else [])
        if visible:
            assert uuid.UUID(evidence[0]["value"]) == NULL_TRADED_AT_TRADE
            assert dt.datetime.fromisoformat(evidence[0]["data_as_of"]) == traded_at
    assert isinstance(payload["timeline"], list)
    trade_event = {
        "kind": "trade",
        "resource_id": trade_id,
        "at": "2026-01-02T15:00:00+08:00",
        "version_no": None,
        "evidence_ids": [evidence_id],
    }
    expected = [trade_event] if visible else []
    assert [item for item in payload["timeline"] if item["kind"] == "trade"] == expected


@pytest.mark.parametrize("cutoff_review", [
    pytest.param(("06:59", False), id="14:59", marks=_cutoff_fields_xfail),
    pytest.param(("07:00", True), id="15:00", marks=_cutoff_fields_xfail),
    pytest.param(("07:01", True), id="15:01", marks=_cutoff_fields_xfail),
], indirect=True)
def test_v4_cutoff_trade_ids_and_data_as_of_follow_frozen_visibility(cutoff_review: CutoffReview) -> None:
    visible, created, payload, frozen = cutoff_review
    version = payload["current_version"]
    expected_as_of = dt.datetime(2026, 1, 2, 7, tzinfo=dt.UTC) if visible else None
    expected_ids = [str(NULL_TRADED_AT_TRADE)] if visible else []
    for projection in (frozen, created, created["current_version"], payload, version):
        stamp = projection["data_as_of"]
        assert (dt.datetime.fromisoformat(stamp) if stamp is not None else None) == expected_as_of
    assert (created["current_version"]["trade_ids"], version["trade_ids"], frozen["outcome_snapshot"]["trade_ids"]) == (
        expected_ids, expected_ids, expected_ids
    )
