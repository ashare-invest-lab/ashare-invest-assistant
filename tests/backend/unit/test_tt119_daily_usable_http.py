"""T-T119：四功能 HTTP 矩阵。``create_app`` + 虚构隔离夹具，只走正式 ``/api/v1``。"""

from __future__ import annotations

import datetime as dt
import uuid
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import BinaryExpression, BindParameter

from app.api.v1 import aggregates
from app.auth import deps
from app.auth.sessions import CSRF_COOKIE, SESSION_COOKIE, Session
from app.config import Settings
from app.db.tables.market import daily_bars
from app.main import create_app

OWNER = uuid.UUID("00000000-0000-4000-8000-000000000101")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000102")
LICENCE = uuid.UUID("00000000-0000-4000-8000-000000000111")
OTHER_LICENCE = uuid.UUID("00000000-0000-4000-8000-000000000112")
ACCOUNT = uuid.UUID("00000000-0000-4000-8000-000000000121")
CODE = "999991.SH"
OTHER_CODE = "999992.SZ"
NOW = dt.datetime(2041, 5, 6, 8, 5, tzinfo=dt.UTC)

class Row(SimpleNamespace):
    @property
    def _mapping(self) -> dict[str, Any]:
        return vars(self)

def _security(code: str = CODE, *, name: str | None = None) -> Row:
    return Row(code=code, name=name or f"synthetic {code}", type="stock")

def _bar(
    *,
    source_licence_id: uuid.UUID = LICENCE,
    trade_date: dt.date = dt.date(2041, 5, 5),
    fetched_at: dt.datetime = dt.datetime(2041, 5, 5, 9, 5, tzinfo=dt.UTC),
    close: Decimal = Decimal("7.8750"),
) -> Row:
    return Row(
        code=CODE,
        trade_date=trade_date,
        fetched_at=fetched_at,
        source="mairui",
        adj_type="none",
        source_licence_id=source_licence_id,
        is_suspended=False,
        open=Decimal("7.0"),
        high=Decimal("8.0"),
        low=Decimal("7.0"),
        close=close,
        pre_close=Decimal("7.5"),
        volume=Decimal("123"),
        amount=Decimal("456"),
    )

def _restriction(*, identifier: int, until: dt.datetime | None, target_id: str, user_id: uuid.UUID = OWNER) -> Row:
    return Row(
        id=uuid.UUID(int=identifier), user_id=user_id, kind="blocklist", target_type="security",
        target_id=target_id, until=until, reason="synthetic", created_at=NOW, removed_at=None,
    )

class Result:
    def __init__(self, rows: list[Any] | None = None, *, one_value: Any = None) -> None:
        self.rows = rows or []
        self.one_value = one_value

    def __iter__(self):
        return iter(self.rows)

    def all(self) -> list[Any]:
        return self.rows

    def first(self) -> Any | None:
        return self.rows[0] if self.rows else None

    def one(self) -> Any:
        if self.one_value is not None:
            return self.one_value
        if len(self.rows) != 1:
            raise AssertionError(f"expected one row, got {len(self.rows)}")
        return self.rows[0]

    def scalar_one_or_none(self) -> Any | None:
        if self.one_value is not None:
            return self.one_value
        row = self.first()
        if row is None:
            return None
        if hasattr(row, "_mapping"):
            return next(iter(row._mapping.values()))
        if isinstance(row, (tuple, list)):
            return row[0]
        for name in ("id", "date", "is_open", "count"):
            if hasattr(row, name):
                return getattr(row, name)
        return row

    def scalar_one(self) -> Any:
        value = self.scalar_one_or_none()
        if value is None:
            raise AssertionError("expected scalar")
        return value

    def scalar(self) -> Any:
        return self.scalar_one_or_none()

    def scalars(self) -> "Result":
        values = []
        for row in self.rows:
            if isinstance(row, (tuple, list)):
                values.append(row[0])
            elif hasattr(row, "status"):
                values.append(row.status)
            else:
                values.append(row)
        return Result(values)

@dataclass
class State:
    licence_owner: bool = True
    licence_status: str = "active"
    securities: dict[str, Any] = field(default_factory=lambda: {CODE: _security()})
    bars: list[Any] = field(default_factory=list)
    restrictions: list[Any] = field(default_factory=list)
    watchlist: list[Any] = field(default_factory=list)
    reviews: list[Any] = field(default_factory=list)
    review_versions: list[Any] = field(default_factory=list)
    data_snapshots: list[Any] = field(default_factory=list)
    trades: list[Any] = field(default_factory=list)
    import_batches: list[Any] = field(default_factory=list)
    calendar_end: dt.date = dt.date(2030, 12, 31)


class Engine:
    def __init__(self, state: State) -> None:
        self.state = state

    @contextmanager
    def connect(self):
        yield Connection(self.state)

    @contextmanager
    def begin(self):
        yield Connection(self.state)

class Connection:
    invalidated = False

    def __init__(self, state: State) -> None:
        self.state = state

    def execute(self, statement: Any, parameters: Any = None, *, execution_options: Any = None) -> Result:
        rendered = str(statement.compile(dialect=postgresql.dialect()))
        params = parameters if parameters is not None else statement.compile().params
        if "app.users" in rendered:
            user_id = params.get("id_1", OWNER)
            return Result([SimpleNamespace(id=user_id, status="approved", role="user")])
        if "market.securities" in rendered:
            requested = params.get("code_1", tuple(self.state.securities))
            if isinstance(requested, str):
                requested = (requested,)
            return Result([self.state.securities[code] for code in requested if code in self.state.securities])
        if "app.user_data_licence_status" in rendered:
            owner = params.get("user_id_1")
            if owner == OWNER and self.state.licence_owner and self.state.licence_status == "active":
                return Result([SimpleNamespace(id=LICENCE)])
            return Result([])
        if "market.daily_bars" in rendered:
            # The other fetched_at comparison uses the row's trading date.
            # Evaluate the query-time comparison with its actual SQL operator.
            (cutoff,) = (
                clause
                for clause in statement.whereclause.clauses
                if isinstance(clause, BinaryExpression)
                and clause.left.compare(daily_bars.c.fetched_at)
                and isinstance(clause.right, BindParameter)
                and isinstance(clause.right.value, dt.datetime)
            )
            source_licence = params.get("source_licence_id_1")
            if "market.daily_bars.is_suspended IS true" in rendered:
                assert list(statement.selected_columns.keys()) == ["code"]
                assert source_licence == LICENCE and params["source_1"] == "mairui"
                assert params["adj_type_1"] == "none"
                return Result([
                    row for row in self.state.bars
                    if row.code in params["code_1"] and row.source_licence_id == source_licence
                    and row.source == params["source_1"] and row.adj_type == params["adj_type_1"]
                    and row.trade_date == params["trade_date_1"]
                    and row.is_suspended is True
                    and cutoff.operator(row.fetched_at, cutoff.right.value)
                ])
            rows = [
                row
                for row in self.state.bars
                if (source_licence is None or row.source_licence_id == source_licence)
                and cutoff.operator(row.fetched_at, cutoff.right.value)
            ]
            return Result(rows)
        if "market.trading_calendar" in rendered:
            if "min(" in rendered and "max(" in rendered:
                return Result(one_value=(dt.date(2020, 1, 1), self.state.calendar_end))
            if "is_open" in rendered and "SELECT market.trading_calendar.is_open" in rendered:
                return Result([SimpleNamespace(is_open=True)])
            # reviews.metrics.period_pending_state selects both endpoint columns.
            if set(statement.selected_columns.keys()) == {"date", "is_open"}:
                return Result([SimpleNamespace(date=params["date_1"], is_open=True)])
            return Result([SimpleNamespace(date=dt.date(2041, 5, 6))])
        if "app.watchlist_items" in rendered:
            return Result(list(self.state.watchlist))
        if "app.import_batches" in rendered:
            return Result(list(self.state.import_batches))
        if "app.trades" in rendered:
            return Result(list(self.state.trades))
        if "app.user_restrictions" in rendered:
            if rendered.lstrip().upper().startswith("INSERT"):
                values = params
                item = Row(
                    id=values["id"], user_id=values["user_id"], kind=values["kind"],
                    target_type=values["target_type"], target_id=values["target_id"],
                    until=values["until"], reason=values["reason"],
                    created_at=dt.datetime.now(dt.UTC), removed_at=None,
                )
                self.state.restrictions.append(item)
                return Result([])
            identifier = params.get("id_1")
            rows = [r for r in self.state.restrictions if identifier is None or r.id == identifier]
            user_id = params.get("user_id_1")
            if user_id is not None:
                rows = [r for r in rows if r.user_id == user_id]
            if "removed_at IS NULL" in rendered:
                rows = [r for r in rows if r.removed_at is None]
            return Result(rows)
        bucket = (
            "review_versions" if "review_versions" in rendered else
            "data_snapshots" if "data_snapshots" in rendered else
            "reviews" if "app.reviews" in rendered else None
        )
        if bucket is not None:
            rows = getattr(self.state, bucket)
            verb = rendered.lstrip().split(None, 1)[0].upper()
            if verb == "INSERT":
                row = Row(**params)
                if bucket == "reviews" and not hasattr(row, "current_version_id"):
                    row.current_version_id = None
                if not hasattr(row, "created_at"):
                    row.created_at = NOW
                rows.append(row)
                return Result([])
            if verb == "UPDATE":
                for row in rows:
                    if any(
                        (field := key[:-2] if key.endswith("_1") else "")
                        and hasattr(row, field)
                        and getattr(row, field) != value
                        for key, value in params.items()
                    ):
                        continue
                    for key, value in params.items():
                        if not key.endswith("_1"):
                            setattr(row, key, value)
                return Result(rows)
            selected = list(rows)
            for key, value in params.items():
                field = key[:-2] if key.endswith("_1") else key
                if selected and hasattr(selected[0], field):
                    selected = [row for row in selected if getattr(row, field) == value]
            if bucket == "review_versions" and "ORDER BY app.review_versions.version_no DESC" in rendered:
                selected.sort(key=lambda row: row.version_no, reverse=True)
            return Result(selected)
        if "count(" in rendered:
            return Result([0])
        if "alembic_version" in rendered:
            return Result([None])
        return Result([])

class Store:
    def __init__(self) -> None:
        self.sessions = {
            "owner-session": Session("owner", str(OWNER), "owner-csrf", NOW.isoformat()),
            "other-session": Session("other", str(OTHER), "other-csrf", NOW.isoformat()),
        }

    def get(self, sid: str | None) -> Session | None:
        return self.sessions.get(sid)

    def delete(self, _session: Session) -> None:
        return None

    def revoke_user(self, user_id: str, *, keep: Session | None = None) -> int:
        return 0

class Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def set(
        self,
        name: str,
        value: str,
        ex: Any = None,
        px: Any = None,
        nx: bool = False,
        xx: bool = False,
        keepttl: bool = False,
        get: bool = False,
        exat: Any = None,
        pxat: Any = None,
        ifeq: Any = None,
        ifne: Any = None,
        ifdeq: Any = None,
        ifdne: Any = None,
    ) -> bool:
        if nx and name in self.values:
            return False
        self.values[name] = value
        return True

    def get(self, _key: str) -> None:
        return self.values.get(_key)

    def delete(self, key: str) -> None:
        self.values.pop(key, None)

@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Any:
    state = State(bars=[])
    engine = Engine(state)
    store = Store()
    redis = Redis()
    settings = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)
    app = create_app(settings)
    app.dependency_overrides[deps.get_engine] = lambda: engine
    # This HTTP matrix uses a fixed in-memory view per GET. PG transactions are tested separately.
    app.dependency_overrides[aggregates.terminal_connection] = lambda: Connection(deepcopy(state))
    app.dependency_overrides[deps.get_session_store] = lambda: store
    app.dependency_overrides[deps.get_redis] = lambda: redis
    with TestClient(app, raise_server_exceptions=False) as client:
        def login(user: str = "owner") -> None:
            sid = f"{user}-session"
            csrf = f"{user}-csrf"
            client.cookies.set(SESSION_COOKIE, sid)
            client.cookies.set(CSRF_COOKIE, csrf)

        yield SimpleNamespace(client=client, state=state, login=login, app=app)

def _json_error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code

def _assert_quote_unavailable(response: Any, *, reason: str) -> None:
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["security_code"] == CODE
    assert item["data_status"] == "unavailable"
    assert all(item[key] is None for key in ("price", "change_pct", "volume", "amount", "t", "data_as_of"))
    assert item["gaps"][0]["reason"] == reason

def test_tt119_realtime_quotes_empty_cache_is_unavailable_without_enqueue(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ingest.core import IngestCore
    from app.ingest.scheduler import Scheduler

    monkeypatch.setattr(IngestCore, "submit", lambda *_a, **_k: pytest.fail("quotes must not enqueue"))
    monkeypatch.setattr(Scheduler, "submit", lambda *_a, **_k: pytest.fail("quotes must not enqueue"))
    world.login()
    _assert_quote_unavailable(
        world.client.get("/api/v1/quotes", params={"codes": CODE}), reason="not_yet_published"
    )

def _freeze_quotes_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.marketdata import quotes_read

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(quotes_read, "dt", SimpleNamespace(datetime=Clock, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC))

def test_tt119_realtime_quotes_stale_cache_is_stale(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    world.state.bars = [_bar()]
    _freeze_quotes_clock(monkeypatch)
    world.login()
    response = world.client.get("/api/v1/quotes", params={"codes": CODE})
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["data_status"] == "stale"
    assert item["price"] == "7.8750"

def test_tt119_realtime_quotes_future_fetched_at_is_not_visible(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # docs/contracts/T-A232-quote-semantics.md §2.1, §2.3.
    world.state.bars = [
        _bar(trade_date=NOW.date(), fetched_at=NOW + dt.timedelta(minutes=1), close=Decimal("7.9500"))
    ]
    _freeze_quotes_clock(monkeypatch)
    world.login()
    _assert_quote_unavailable(
        world.client.get("/api/v1/quotes", params={"codes": CODE}), reason="not_yet_published"
    )

    world.state.bars.append(_bar(fetched_at=NOW - dt.timedelta(minutes=1)))
    response = world.client.get("/api/v1/quotes", params={"codes": CODE})
    assert response.status_code == 200, response.text
    (item,) = response.json()["items"]
    assert item["security_code"] == CODE
    assert item["data_status"] == "stale"
    assert item["price"] == "7.8750"

def test_tt119_realtime_quotes_unusable_certificate_cannot_borrow_other_user(world: Any) -> None:
    world.state.licence_owner = False
    world.state.bars = [_bar(source_licence_id=OTHER_LICENCE, close=Decimal("9876.54"))]
    world.login()
    response = world.client.get("/api/v1/quotes", params={"codes": CODE})
    _assert_quote_unavailable(response, reason="data_licence_unavailable")
    assert "9876.54" not in response.text

@pytest.mark.parametrize(
    "path",
    [
        f"/api/v1/quotes?codes={CODE}",
        "/api/v1/market/overview",
        "/api/v1/terminal",
        "/api/v1/restrictions",
    ],
)
def test_tt119_http_requires_session(world: Any, path: str) -> None:
    _json_error(world.client.get(path), 401, "AUTH_REQUIRED")

def test_tt119_market_overview_empty_shape(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import aggregates

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    # 北京 16:05 尚未到日快照门槛，空证券列表会走 _latest_intraday。
    monkeypatch.setattr(aggregates, "dt", SimpleNamespace(datetime=Clock, UTC=dt.UTC))
    world.state.calendar_end = NOW.date()
    world.state.securities.clear()
    world.login()
    response = world.client.get("/api/v1/market/overview")
    assert response.status_code == 200
    body = response.json()
    assert "stale_threshold_s" not in body  # noqa: S101
    for key in ("trade_date", "session", "indices", "breadth", "regime", "regime_position_range", "turnover_total", "basis", "data_status", "data_as_of", "gaps"):
        assert key in body
    assert body["indices"] == []
    assert body["basis"] is None
    assert body["data_status"] == "unavailable"
    assert body["data_as_of"] is None

def test_tt119_sector_flows_empty_and_owner_scoped(world: Any) -> None:
    world.login()
    response = world.client.get("/api/v1/market/sector-flows", params={"kind": "industry"})
    assert response.status_code == 200
    body = response.json()
    assert body["items"] == [] and body["data_as_of"] is None
    assert body["gaps"][0]["reason"] == "no_source"
    world.state.licence_owner = False
    response = world.client.get("/api/v1/market/sector-flows", params={"kind": "industry"})
    assert response.status_code == 200
    assert response.json()["gaps"][0]["reason"] == "data_licence_unavailable"

def test_tt119_terminal_without_account_or_rows_is_fresh(world: Any) -> None:
    world.login()
    response = world.client.get("/api/v1/terminal")
    assert response.status_code == 200
    body = response.json()
    assert body["data_status"] == "fresh"
    assert body["account"] is None
    assert body["rows"] == []
    assert "data_as_of" in body and "gaps" in body

def test_tt119_terminal_certificate_isolation_keeps_foreign_quote_out(world: Any) -> None:
    world.state.watchlist = [
        SimpleNamespace(user_id=OWNER, security_code=CODE, removed_at=None, added_at=NOW)
    ]
    world.state.licence_owner = False
    world.state.bars = [_bar(source_licence_id=OTHER_LICENCE, close=Decimal("9876.54"))]
    world.login()
    response = world.client.get("/api/v1/terminal")
    assert response.status_code == 200
    row = response.json()["rows"][0]
    assert row["security_code"] == CODE and row["quote"] is None
    assert row["data_status"] == "unavailable"
    assert "9876.54" not in response.text

def test_tt119_restrictions_empty_list_shape(world: Any) -> None:
    world.login()
    response = world.client.get("/api/v1/restrictions")
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["next_cursor"] is None

def test_tt119_restrictions_create_returns_201_and_json_paths(world: Any) -> None:
    world.login()
    payload = {
        "kind": "blocklist",
        "target_type": "security",
        "target_id": CODE,
        "until": None,
        "reason": "synthetic",
    }
    response = world.client.post(
        "/api/v1/restrictions",
        json=payload,
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["kind"] == payload["kind"]
    assert body["target_type"] == payload["target_type"]
    assert body["target_id"] == payload["target_id"]
    assert body["until"] is None
    assert body["reason"] == payload["reason"]
    restriction_id = uuid.UUID(body["id"])
    assert restriction_id.int != 0
    created_at = body["created_at"]
    assert created_at
    dt.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))

def test_tt119_restrictions_missing_resource_is_404(world: Any) -> None:
    world.login()
    response = world.client.delete(
        f"/api/v1/restrictions/{uuid.UUID(int=999)}",
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    _json_error(response, 404, "NOT_FOUND")

def test_tt119_restrictions_other_user_resource_is_404(world: Any) -> None:
    world.state.restrictions.append(_restriction(identifier=998, until=None, target_id=CODE, user_id=OTHER))
    world.login()
    response = world.client.delete(
        f"/api/v1/restrictions/{uuid.UUID(int=998)}",
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    _json_error(response, 404, "NOT_FOUND")

def test_tt119_restrictions_idempotency_conflict_is_409(world: Any) -> None:
    world.login()
    payload = {"kind": "blocklist", "target_type": "security", "target_id": CODE, "until": None, "reason": "synthetic"}
    headers = {"X-CSRF-Token": "owner-csrf", "Idempotency-Key": "matrix-key"}
    assert world.client.post("/api/v1/restrictions", json=payload, headers=headers).status_code == 201
    conflict = dict(payload, reason="different synthetic reason")
    _json_error(world.client.post("/api/v1/restrictions", json=conflict, headers=headers), 409, "IDEMPOTENCY_CONFLICT")

def test_tt119_restrictions_until_pit_pending_mainline(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import restrictions

    # docs/api-contract.md §7.5 treats the until boundary as expired.
    monkeypatch.setattr(restrictions, "_now", lambda: NOW)
    world.state.restrictions.extend(
        [
            _restriction(identifier=0x121, until=NOW, target_id=CODE),
            _restriction(identifier=0x122, until=NOW + dt.timedelta(minutes=1), target_id=OTHER_CODE),
        ]
    )
    world.login()
    response = world.client.get("/api/v1/restrictions")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    by_target = {item["target_id"]: item for item in items}
    assert CODE in by_target and OTHER_CODE in by_target
    expired = by_target[CODE]
    active = by_target[OTHER_CODE]
    assert expired["status"] == "expired"
    assert active["status"] == "active"

def _review_create_payload() -> dict[str, Any]:
    return {
        "plan_id": None,
        "security_code": CODE,
        "period_start": "2041-05-01",
        "period_end": "2041-05-05",
        "plan_version_ids": [],
        "trade_ids": [],
        "judgement": [],
        "tags": [],
        "lessons": None,
    }
def test_tt119_reviews_empty_http_matrix_cell(world: Any) -> None:
    world.login()
    response = world.client.get("/api/v1/reviews")
    assert response.status_code == 200
    assert "items" in response.json()
def test_tt119_reviews_create_http_matrix_cell(world: Any) -> None:
    world.login()
    response = world.client.post(
        "/api/v1/reviews",
        json=_review_create_payload(),
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    assert response.status_code == 201, response.text

def test_tt119_reviews_available_at_pit_pending_mainline(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.reviews import service

    monkeypatch.setattr(service, "_now", lambda: NOW)
    visible_batch_id = uuid.UUID("00000000-0000-4000-8000-000000000123")
    late_batch_id = uuid.UUID("00000000-0000-4000-8000-000000000122")
    visible_trade_id = uuid.UUID("00000000-0000-4000-8000-000000000131")
    late_trade_id = uuid.UUID("00000000-0000-4000-8000-000000000132")
    visible_commit = NOW - dt.timedelta(minutes=1)
    late_commit = NOW + dt.timedelta(minutes=1)
    world.state.import_batches = [
        Row(id=visible_batch_id, user_id=OWNER, account_id=ACCOUNT, committed_at=visible_commit),
        Row(id=late_batch_id, user_id=OWNER, account_id=ACCOUNT, committed_at=late_commit),
    ]
    # Both trades already executed and exist at save time. Only their batch
    # commitments differ relative to calculation_as_of (§7.8.4).
    world.state.trades = [
        Row(
            id=trade_id,
            user_id=OWNER,
            account_id=ACCOUNT,
            security_code=CODE,
            import_batch_id=batch_id,
            trade_date=dt.date(2041, 5, 5),
            traded_at=dt.datetime(2041, 5, 5, 6, tzinfo=dt.UTC),
            created_at=NOW - dt.timedelta(minutes=2),
            voided_at=None,
            epistemic_type="execution",
            source="import",
            side="buy",
            quantity=Decimal("10"),
            net_amount=Decimal("100"),
        )
        for trade_id, batch_id in ((visible_trade_id, visible_batch_id), (late_trade_id, late_batch_id))
    ]
    world.login()
    payload = _review_create_payload()
    payload["trade_ids"] = [str(visible_trade_id), str(late_trade_id)]
    response = world.client.post(
        "/api/v1/reviews",
        json=payload,
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    review_id = body["id"]
    assert body["security_code"] == payload["security_code"]
    assert body["period_start"] == payload["period_start"]
    assert body["period_end"] == payload["period_end"]
    uuid.UUID(str(review_id))
    assert dt.datetime.fromisoformat(body["created_at"]) == NOW

    monkeypatch.setattr(service, "_now", lambda: late_commit)
    detail = world.client.get(f"/api/v1/reviews/{review_id}")
    assert detail.status_code == 200, detail.text

    # §7.8.4 freezes both the visible and excluded IDs at save time.
    for review in (body, detail.json()):
        version = review["current_version"]
        assert version["version_no"] == 1
        assert version["trade_ids"] == [str(visible_trade_id)]
        assert version["excluded_trade_ids"] == [str(late_trade_id)]
        assert review["evidence"] == version["evidence"]
        trade_evidence = [item for item in review["evidence"] if item["key"] == "trade"]
        assert [item["value"] for item in trade_evidence] == [str(visible_trade_id)]
        assert dt.datetime.fromisoformat(trade_evidence[0]["data_as_of"]) == visible_commit
        assert str(late_trade_id) not in str(review["evidence"])
        trade_events = [item for item in review["timeline"] if item["kind"] == "trade"]
        assert [item["resource_id"] for item in trade_events] == [str(visible_trade_id)]
        assert trade_events[0]["evidence_ids"] == [trade_evidence[0]["id"]]

    # At the second batch's commit instant, explicitly resubmit both trades.
    versions = f"/api/v1/reviews/{review_id}/versions"
    revised = world.client.post(
        versions, json={**payload, "base_version_no": 1},
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    assert revised.status_code == 201, revised.text
    current = revised.json()["current_version"]
    assert current["version_no"] == 2
    assert current["trade_ids"] == payload["trade_ids"]
    assert current["excluded_trade_ids"] == []
    assert {
        item["value"]: dt.datetime.fromisoformat(item["data_as_of"])
        for item in current["evidence"] if item["key"] == "trade"
    } == {
        str(visible_trade_id): visible_commit, str(late_trade_id): late_commit,
    }
    monkeypatch.setattr(service, "_now", lambda: late_commit + dt.timedelta(minutes=1))
    original = world.client.get(f"{versions}/1")
    assert original.status_code == 200, original.text
    assert original.json() == body["current_version"]


def test_tt119_reviews_other_user_isolation_pending_route(world: Any) -> None:
    # docs/api-contract.md §7.8.2 requires owner-only review details.
    world.login()
    created = world.client.post(
        "/api/v1/reviews",
        json=_review_create_payload(),
        headers={"X-CSRF-Token": "owner-csrf"},
    )
    assert created.status_code == 201, created.text
    review_id = created.json()["id"]
    path = f"/api/v1/reviews/{review_id}"
    detail = world.client.get(path)
    assert detail.status_code == 200, detail.text
    assert detail.json()["id"] == review_id

    world.login("other")
    _json_error(world.client.get(path), 404, "NOT_FOUND")

def test_tt119_reviews_versions_http_matrix_cell(world: Any) -> None:
    path = "/api/v1/reviews/00000000-0000-4000-8000-000000000999/versions"
    _json_error(world.client.get(path), 401, "AUTH_REQUIRED")
    world.login()
    _json_error(world.client.get(path), 404, "NOT_FOUND")
