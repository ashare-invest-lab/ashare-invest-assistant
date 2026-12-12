"""T-T113: offline HTTP contract probes for T-A219 market overview.

The facts below are deliberately fictional. The endpoint is exercised through
the real FastAPI route. A missing aggregate is reported as a single-case xfail
until T-B210 wires the production reader; tests never replace the route response
with a hand-built MarketOverview.
"""

from __future__ import annotations

import datetime as dt
import inspect
import operator
import re
import socket
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, DateTime
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    Cast,
    False_,
    Grouping,
    Null,
    True_,
    UnaryExpression,
)
from sqlalchemy.sql.functions import Function
from sqlalchemy.sql.selectable import ScalarSelect, Select

from app.aggregates import market_overview
from app.aggregates import models as aggregate_models
from app.aggregates.market_overview import MarketOverview, _daily_rows, build_market_overview
from app.api.v1 import aggregates as routes
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE
from app.common.errors import install_exception_handlers
from app.config import Settings
from app.db.tables.licences import user_data_licence_holds, user_data_licence_status
from app.db.tables.market import (
    daily_bars,
    quotes_snapshot,
    securities,
    security_listing_status_history,
)
from app.db.tables.ops import ingest_request_log
from app.schemas.enums import MarketSession


OWNER = uuid.UUID("00000000-0000-0000-0000-00000000b210")
LICENCE_A = uuid.UUID("00000000-0000-0000-0000-00000000a219")
LICENCE_B = uuid.UUID("00000000-0000-0000-0000-00000000a220")
QUERY = dt.datetime(2026, 11, 13, 10, 0, tzinfo=dt.timezone.utc)
INTRADAY_QUERY = dt.datetime(2026, 11, 13, 6, 0, tzinfo=dt.timezone.utc)
TRADE_DATE = dt.date(2026, 11, 13)
SHANGHAI = dt.timezone(dt.timedelta(hours=8))
INTRADAY_BATCH = uuid.UUID("00000000-0000-0000-0000-00000000b371")
PIT_FUTURE_BATCH = uuid.UUID("00000000-0000-0000-0000-00000000b372")


def fixture_settings() -> Settings:
    return Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The contract fixtures must not reach PG, Redis, or a vendor."""

    def denied(*args: object, **kwargs: object) -> None:
        raise AssertionError("T-T113 is offline and must not open a socket")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)


@dataclass(frozen=True)
class MarketFact:
    code: str
    query_as_of: dt.datetime
    ts: dt.datetime
    fetched_at: dt.datetime
    source: str
    source_licence_id: uuid.UUID | None
    batch_id: uuid.UUID | None = None
    price: Decimal | None = None
    pct_change: Decimal | None = None
    volume: Decimal | None = None
    amount: Decimal | None = None
    kind: str = "stock"
    pre_close: Decimal | None = None
    close: Decimal | None = None
    is_suspended: bool | None = False
    listing_status: str = "listed"
    risk_flag: str | None = None
    is_daily_bar: bool = False


@dataclass
class OverviewState:
    facts: list[MarketFact] = field(default_factory=list)
    licence: uuid.UUID | None = None
    query_as_of: dt.datetime = QUERY
    clock: aggregate_models.MarketClock = field(
        default_factory=lambda: aggregate_models.MarketClock(
            trade_date=TRADE_DATE, session=MarketSession.MORNING
        )
    )


class FixtureRow:
    def __init__(self, mapping: Mapping[str, object]) -> None:
        self._mapping = dict(mapping)


class FixtureResult:
    def __init__(self, rows: list[FixtureRow]) -> None:
        self._rows = rows

    def all(self) -> list[FixtureRow]:
        return self._rows

    def first(self) -> FixtureRow | None:
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self) -> object | None:
        if len(self._rows) > 1:
            raise AssertionError("fixture scalar query returned multiple rows")
        row = self.first()
        return next(iter(row._mapping.values())) if row is not None else None


def _table_key(table: object) -> tuple[object, object]:
    return (getattr(table, "schema", None), getattr(table, "name", None))


def _record(table: object, values: Mapping[str, object]) -> dict[tuple[tuple[object, object], str], object]:
    return {
        (_table_key(table), column.name): values.get(column.name)
        for column in table.c
    }


FixtureValues = Mapping[tuple[tuple[object, object], str], object]


def _expression_value(
    expression: object, values: FixtureValues, source_rows: Sequence[FixtureValues] | None = None
) -> object:
    if isinstance(expression, Null):
        return None
    if isinstance(expression, True_):
        return True
    if isinstance(expression, False_):
        return False
    if isinstance(expression, BindParameter):
        return expression.value
    if isinstance(expression, Grouping):
        return _expression_value(expression.element, values, source_rows)
    if isinstance(expression, Cast) and isinstance(expression.type, DateTime) and not expression.type.timezone:
        day = _expression_value(expression.clause, values)
        if day is None:
            return None
        if type(day) is dt.date:
            return dt.datetime.combine(day, dt.time.min)
    if isinstance(expression, BinaryExpression) and expression.operator is operators.add:
        timestamp = _expression_value(expression.left, values)
        offset = _expression_value(expression.right, values)
        if timestamp is None or offset is None:
            return None
        if isinstance(timestamp, dt.datetime) and isinstance(offset, dt.timedelta):
            return timestamp + offset
    if isinstance(expression, Function) and expression.name == "timezone" and not expression.packagenames:
        zone_expr, timestamp_expr = expression.clauses
        zone = _expression_value(zone_expr, values)
        timestamp = _expression_value(timestamp_expr, values)
        if zone == "Asia/Shanghai":
            if timestamp is None:
                return None
            if isinstance(timestamp, dt.datetime) and timestamp.tzinfo is None:
                return timestamp.replace(tzinfo=ZoneInfo(zone)).astimezone(dt.timezone.utc)
    if isinstance(expression, ScalarSelect):
        statement = expression.element
        if statement.get_final_froms() == [ingest_request_log]:
            return ()  # The legacy fixture has no request receipts.
        selected = list(statement.selected_columns)
        if (
            source_rows is not None
            and (_table_key(daily_bars), "trade_date") in values
            and isinstance(statement, Select)
            and len(selected) == 1
            and isinstance(aggregate := selected[0], Function)
            and aggregate.name == "max"
            and not aggregate.packagenames
            and len(aggregate.clauses) == 1
            and next(iter(aggregate.clauses)) is daily_bars.c.trade_date
            and statement.get_final_froms() == [daily_bars]
            and not statement._group_by_clauses
            and not statement._having_criteria
            and statement._limit_clause is None
            and statement._offset_clause is None
            and statement._fetch_clause is None
        ):
            return max(
                (
                    day
                    for row in source_rows
                    if all(_matches(clause, row) for clause in statement._where_criteria)
                    and (day := _expression_value(daily_bars.c.trade_date, row)) is not None
                ),
                default=None,
            )
    table = getattr(expression, "table", None)
    name = getattr(expression, "name", None)
    if table is not None and name is not None:
        key = (_table_key(table), name)
        if key not in values:
            raise AssertionError(f"unknown fixture SQL column: {expression!r}")
        return values[key]
    raise AssertionError(f"unsupported fixture SQL value: {expression!r}")


def _matches(
    expression: object, values: FixtureValues, source_rows: Sequence[FixtureValues] | None = None
) -> bool:
    if isinstance(expression, Grouping):
        return _matches(expression.element, values, source_rows)
    if isinstance(expression, BooleanClauseList):
        parts = [_matches(part, values, source_rows) for part in expression.clauses]
        if expression.operator is operators.and_:
            return all(parts)
        if expression.operator is operators.or_:
            return any(parts)
        raise AssertionError(f"unsupported fixture boolean operator: {expression.operator!r}")
    if isinstance(expression, UnaryExpression) and expression.operator is operators.inv:
        return not _matches(expression.element, values, source_rows)
    if not isinstance(expression, BinaryExpression):
        raise AssertionError(f"unsupported fixture SQL predicate: {expression!r}")
    left = _expression_value(expression.left, values, source_rows)
    right = _expression_value(expression.right, values, source_rows)
    operation = expression.operator
    if isinstance(expression.right, ScalarSelect):
        if operation is operators.in_op:
            # max() returns a single NULL when there are no matching dates.
            return right is not None and left == right
        if operation is operators.not_in_op and right == ():
            return True
        raise AssertionError(f"unsupported fixture subquery operator: {operation!r}")
    if operation in {operator.eq, operators.eq}:
        return left == right
    if operation in {operator.ne, operators.ne}:
        return left != right
    if operation in {operator.lt, operators.lt}:
        return left is not None and right is not None and left < right
    if operation in {operator.le, operators.le}:
        return left is not None and right is not None and left <= right
    if operation in {operator.gt, operators.gt}:
        return left is not None and right is not None and left > right
    if operation in {operator.ge, operators.ge}:
        return left is not None and right is not None and left >= right
    if operation is operators.in_op:
        return left in (right or ())
    if operation is operators.not_in_op:
        return left not in (right or ())
    if operation is operators.is_:
        return left is right
    if operation is operators.is_not:
        return left is not right
    raise AssertionError(f"unsupported fixture SQL operator: {operation!r}")


def _fact_day(fact: MarketFact) -> dt.date:
    return fact.ts.astimezone(SHANGHAI).date()


class FixtureConnection:
    """Read-only SQLAlchemy-shaped connection over the test's fictional facts."""

    def __init__(self, state: OverviewState) -> None:
        self.state = state

    def _securities(self) -> list[dict[tuple[tuple[object, object], str], object]]:
        names = {"600000.SH": "示例银行", "000001.SZ": "演示电子"}
        by_code: dict[str, MarketFact] = {}
        for fact in self.state.facts:
            by_code.setdefault(fact.code, fact)
        return [
            _record(
                securities,
                {
                    "code": fact.code,
                    "type": fact.kind,
                    "name": names.get(fact.code, fact.code),
                    "exchange": fact.code.rsplit(".", 1)[-1],
                    "listing_status": fact.listing_status,
                    "list_date": None,
                    "delist_date": None,
                    "risk_flag": fact.risk_flag,
                },
            )
            for fact in by_code.values()
        ]

    def _listing_history(self) -> list[dict[tuple[tuple[object, object], str], object]]:
        by_code: dict[str, dict[dt.date, str]] = {}
        for fact in self.state.facts:
            by_code.setdefault(fact.code, {})[_fact_day(fact)] = fact.listing_status
        rows: list[dict[tuple[tuple[object, object], str], object]] = []
        for code, statuses in by_code.items():
            days = sorted(statuses)
            for index, day in enumerate(days):
                rows.append(
                    _record(
                        security_listing_status_history,
                        {
                            "code": code,
                            "listing_status": statuses[day],
                            "valid_from": day,
                            "valid_until": days[index + 1] if index + 1 < len(days) else None,
                        },
                    )
                )
        return rows

    def _quotes(self) -> list[dict[tuple[tuple[object, object], str], object]]:
        rows = []
        for fact in self.state.facts:
            if fact.is_daily_bar:
                continue
            payload = {
                key: value
                for key, value in {
                    "pct_change": fact.pct_change,
                    "volume": fact.volume,
                    "amount": fact.amount,
                    "is_suspended": fact.is_suspended,
                }.items()
                if value is not None
            }
            rows.append(
                _record(
                    quotes_snapshot,
                    {
                        "code": fact.code,
                        "ts": fact.ts,
                        "price": fact.price,
                        "pct_change": fact.pct_change,
                        "payload": {"price": fact.price, **payload},
                        "source": fact.source,
                        "source_licence_id": fact.source_licence_id,
                        "row_id": uuid.uuid5(
                            uuid.NAMESPACE_URL,
                            f"quote:{fact.code}:{fact.ts}:{fact.fetched_at}:{fact.source_licence_id}",
                        ),
                        "revision": 0,
                        "content_fingerprint": None,
                        "volume": fact.volume,
                        "amount": fact.amount,
                        "is_suspended": fact.is_suspended,
                        "limit_up": None,
                        "limit_down": None,
                        "batch_id": fact.batch_id,
                        "fetched_at": fact.fetched_at,
                    },
                )
            )
        return rows

    def _daily_bars(self) -> list[dict[tuple[tuple[object, object], str], object]]:
        return [
            _record(
                daily_bars,
                {
                    "code": fact.code,
                    "trade_date": _fact_day(fact),
                    "adj_type": "none",
                    "close": fact.close,
                    "pre_close": fact.pre_close,
                    "volume": fact.volume,
                    "amount": fact.amount,
                    "is_suspended": fact.is_suspended,
                    "source": fact.source,
                    "source_licence_id": fact.source_licence_id,
                    "fetched_at": fact.fetched_at,
                },
            )
            for fact in self.state.facts
            if fact.is_daily_bar
        ]

    def _licences(self) -> list[dict[tuple[tuple[object, object], str], object]]:
        licence = self.state.licence
        if licence is None:
            return []
        return [
            {
                **_record(
                    user_data_licence_status,
                    {
                        "id": licence,
                        "user_id": OWNER,
                        "status": "active",
                        "deleted_at": None,
                        "paused_until": None,
                        "expires_on": None,
                    },
                ),
                **_record(user_data_licence_holds, {"user_id": None}),
            }
        ]

    def _candidates(self, statement: Any) -> list[dict[tuple[tuple[object, object], str], object]]:
        selected = list(statement.selected_columns)
        if not selected:
            raise AssertionError(f"fixture cannot execute statement without columns: {statement!r}")
        table = getattr(selected[0], "table", None)
        name = getattr(table, "name", None)
        if name == securities.name:
            return self._securities()
        if name == security_listing_status_history.name:
            return self._listing_history()
        if name == quotes_snapshot.name:
            return self._quotes()
        if name == ingest_request_log.name:
            return []
        if name == daily_bars.name:
            return self._daily_bars()
        if name == user_data_licence_status.name:
            return self._licences()
        raise AssertionError(f"unknown fixture SELECT source: {statement!r}")

    def execute(self, statement: Any) -> FixtureResult:
        if not hasattr(statement, "selected_columns") or not hasattr(statement, "_where_criteria"):
            raise AssertionError(f"fixture only executes SQLAlchemy SELECT statements: {statement!r}")
        if "index_daily_bar_versions" in str(statement):
            return FixtureResult([])
        source_rows = self._candidates(statement)
        legacy_head = list(statement.selected_columns) == [quotes_snapshot.c.batch_id]
        criteria = statement._where_criteria
        # Emulate the old unreceipted data here; the isolated PG test runs the real SQL.
        candidate_filters = criteria[:2] if legacy_head else criteria
        candidates = [
            values
            for values in source_rows
            if all(_matches(clause, values, source_rows) for clause in candidate_filters)
        ]
        if legacy_head:
            batches = defaultdict(list)
            for row in candidates:
                batches[_expression_value(quotes_snapshot.c.batch_id, row)].append(row)
            cutoff = criteria[2].right.value
            visible = []
            for batch, rows in batches.items():
                stamp = max(_expression_value(quotes_snapshot.c.ts, row) for row in rows)
                fetched = max(_expression_value(quotes_snapshot.c.fetched_at, row) for row in rows)
                if stamp <= cutoff and fetched <= cutoff:
                    visible.append((fetched, stamp, batch))
            return FixtureResult([FixtureRow({"batch_id": max(visible)[2]})] if visible else [])
        for ordering in reversed(list(statement._order_by_clauses)):
            descending = isinstance(ordering, UnaryExpression) and ordering.modifier is operators.desc_op
            expression = ordering.element if isinstance(ordering, UnaryExpression) else ordering
            candidates.sort(
                key=lambda values: (
                    _expression_value(expression, values) is None,
                    _expression_value(expression, values),
                ),
                reverse=descending,
            )
        rows = [
            FixtureRow(
                {
                    column.key: _expression_value(column, values)
                    for column in statement.selected_columns
                }
            )
            for values in candidates
        ]
        return FixtureResult(rows)


class FixtureEngine:
    def __init__(self, state: OverviewState) -> None:
        self.state = state

    def connect(self) -> Any:
        return nullcontext(FixtureConnection(self.state))


def intraday_fact(
    code: str,
    change: str,
    *,
    query_as_of: dt.datetime = QUERY,
    ts: dt.datetime | None = None,
    fetched_at: dt.datetime | None = None,
    licence: uuid.UUID | None = LICENCE_A,
    batch_id: uuid.UUID | None = None,
    volume: str | None = "100",
    amount: str | None = "1000",
    kind: str = "stock",
    **extra: Any,
) -> MarketFact:
    observed = ts or dt.datetime(2026, 11, 13, 2, 0, tzinfo=dt.timezone.utc)
    return MarketFact(
        code=code,
        query_as_of=query_as_of,
        ts=observed,
        fetched_at=fetched_at or observed,
        source="mairui",
        source_licence_id=licence,
        batch_id=batch_id,
        price=Decimal("10.00"),
        pct_change=Decimal(change),
        volume=Decimal(volume) if volume is not None else None,
        amount=Decimal(amount) if amount is not None else None,
        kind=kind,
        **extra,
    )


def close_fact(
    code: str,
    close: str,
    pre_close: str,
    *,
    trade_date: dt.date = TRADE_DATE,
    query_as_of: dt.datetime = dt.datetime(2026, 11, 13, 9, 15, tzinfo=dt.timezone.utc),
    fetched_at: dt.datetime | None = None,
    licence: uuid.UUID | None = LICENCE_A,
    kind: str = "stock",
    source: str = "mairui",
    volume: str = "100",
    amount: str = "1000",
    **extra: Any,
) -> MarketFact:
    observed = dt.datetime.combine(trade_date, dt.time(15), tzinfo=SHANGHAI)
    visible_at = fetched_at or dt.datetime.combine(
        trade_date, dt.time(9, 15), tzinfo=dt.timezone.utc
    )
    return MarketFact(
        code=code,
        query_as_of=query_as_of,
        ts=observed,
        fetched_at=visible_at,
        source=source,
        source_licence_id=licence,
        close=Decimal(close),
        pre_close=Decimal(pre_close),
        price=Decimal(close),
        volume=Decimal(volume),
        amount=Decimal(amount),
        kind=kind,
        is_daily_bar=True,
        **extra,
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> OverviewState:
    state = OverviewState()
    engine = FixtureEngine(state)
    settings = fixture_settings()

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            value = state.query_as_of
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(routes.router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.get_settings] = lambda: settings
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    monkeypatch.setattr(routes, "market_clock", lambda conn, now, rules: state.clock)
    monkeypatch.setattr(routes.dt, "datetime", FrozenDateTime)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE, "synthetic-session")
        state.client = client  # type: ignore[attr-defined]
        yield state


def get_overview(state: OverviewState) -> dict[str, Any]:
    response = state.client.get("/api/v1/market/overview")  # type: ignore[attr-defined]
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["data_status"] != "pending"
    return payload


def is_unwired_empty_state(payload: dict[str, Any]) -> bool:
    indices = payload.get("indices") or []
    empty_indices = not indices or all(
        item.get("price") is None
        and item.get("change_pct") is None
        and item.get("amount") is None
        for item in indices
    )
    gaps = payload.get("gaps") or []
    return (
        payload.get("basis") is None
        and payload.get("breadth") is None
        and payload.get("turnover_total") is None
        and payload.get("data_status") == "unavailable"
        and empty_indices
        and bool(gaps)
        and all(
            gap.get("key") == "market"
            and gap.get("reason") == "no_source"
            and "行情聚合尚未接线" in gap.get("message", "")
            for gap in gaps
        )
    )


def require_component(payload: dict[str, Any], condition: bool, reason: str) -> None:
    if not condition and is_unwired_empty_state(payload):
        pytest.xfail(f"T-B210 未实现：{reason}")
    assert condition


def market_overview_reader_is_wired() -> bool:
    market = getattr(routes.service, "market", None)
    if not callable(market):
        return False
    try:
        parameters = inspect.signature(market).parameters
    except (TypeError, ValueError):
        return False
    return {"conn", "user_id", "clock", "query_as_of"}.issubset(parameters)


def assert_decimal_ratio(value: Any, expected: Decimal) -> None:
    assert isinstance(value, str)
    parsed = Decimal(value)
    assert parsed == expected
    assert len(value.split(".")[1]) >= 4


def assert_decimal_string(value: Any, expected: Decimal) -> None:
    assert isinstance(value, str)
    assert Decimal(value) == expected


def complete_intraday_facts(
    *, query_as_of: dt.datetime = INTRADAY_QUERY
) -> list[MarketFact]:
    return [
        intraday_fact(
            "600000.SH",
            "2",
            query_as_of=query_as_of,
            batch_id=INTRADAY_BATCH,
            amount="1200",
        ),
        intraday_fact(
            "000001.SZ",
            "1",
            query_as_of=query_as_of,
            batch_id=INTRADAY_BATCH,
            amount="800",
        ),
        intraday_fact(
            "688001.SH",
            "-1",
            query_as_of=query_as_of,
            batch_id=INTRADAY_BATCH,
            amount="600",
        ),
    ]


def test_market_overview_empty_state_is_honest(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = []
    payload = get_overview(world)
    assert payload["indices"] == [] or all(
        item["price"] is None and item["change_pct"] is None and item["amount"] is None
        for item in payload["indices"]
    )
    assert payload["breadth"] is None
    assert payload["regime"] is None
    assert payload["regime_position_range"] is None
    assert payload["turnover_total"] is None
    assert payload["data_status"] == "unavailable"
    assert payload["data_as_of"] is None
    assert payload["gaps"]
    regime_gap = next((gap for gap in payload["gaps"] if gap["key"] == "market.regime"), None)
    if is_unwired_empty_state(payload) and regime_gap is None:
        pytest.xfail("T-B210 未实现：空态须含契约 §7 的 market.regime/no_source")
    assert regime_gap is not None and regime_gap["reason"] == "no_source" and "F25/G-02 参数未批准" in regime_gap["message"]
    assert all(gap["reason"] == "no_source" for gap in payload["gaps"])
    assert all(gap["reason"] != "pending" for gap in payload["gaps"])


def test_market_overview_requires_authentication(monkeypatch: pytest.MonkeyPatch) -> None:
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(routes.router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: FixtureEngine(OverviewState())
    app.dependency_overrides[deps.get_session_store] = lambda: SimpleNamespace(get=lambda _: None)
    app.dependency_overrides[deps.get_settings] = fixture_settings
    monkeypatch.setattr(routes, "market_clock", lambda conn, now, rules: OverviewState().clock)
    response = TestClient(app).get("/api/v1/market/overview")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"


def test_market_overview_rejects_unsupported_method(world: OverviewState) -> None:
    response = world.client.post("/api/v1/market/overview")  # type: ignore[attr-defined]
    assert response.status_code == 405


def test_market_overview_complete_intraday_batch(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = INTRADAY_QUERY
    world.facts = complete_intraday_facts()
    payload = get_overview(world)
    breadth = payload["breadth"]
    basis = payload["basis"]
    require_component(
        payload,
        breadth is not None and basis is not None and payload["turnover_total"] is not None,
        "完整盘中宽度比例与同批 basis/turnover，契约 §5.1/§9",
    )
    assert (breadth["up"], breadth["down"], breadth["flat"]) == (2, 1, 0)
    assert all(isinstance(breadth[field], int) for field in ("up", "down", "flat"))
    # §5.2：完整批次若无规则出处，limit_* 仍应是 null，而不是 int。
    assert all(
        breadth[field] is None or isinstance(breadth[field], int)
        for field in ("limit_up", "limit_down")
    )
    assert_decimal_ratio(breadth["up_ratio"], Decimal("0.6667"))
    assert_decimal_ratio(breadth["down_ratio"], Decimal("0.3333"))
    assert_decimal_ratio(breadth["flat_ratio"], Decimal("0"))
    assert basis["mode"] == "intraday"
    assert basis["observed_date"] == "2026-11-13"
    assert basis["source"] == "mairui"
    assert_decimal_string(payload["turnover_total"], Decimal("2600"))


def test_market_overview_intraday_missing_volume_amount_is_partial(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = INTRADAY_QUERY
    world.facts = [
        intraday_fact(
            "600000.SH",
            "1",
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
            volume=None,
            amount=None,
        ),
        intraday_fact(
            "000001.SZ",
            "-1",
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
            volume=None,
            amount=None,
        ),
        intraday_fact(
            "000300.SH",
            "1",
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
            volume=None,
            amount=None,
            kind="index",
        ),
        intraday_fact(
            "399001.SZ",
            "-1",
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
            volume=None,
            amount=None,
            kind="index",
        ),
    ]
    payload = get_overview(world)
    require_component(
        payload,
        bool(payload["indices"])
        and any(item["price"] is not None for item in payload["indices"])
        and (
            payload["data_status"] == "partial"
            or any(
                g["key"] in {"market.breadth", "market.turnover_total"}
                for g in payload["gaps"]
            )
        ),
        "盘中缺量额不得补零，契约 §2/§5.3/§9",
    )
    assert all(
        item["amount"] is None
        for item in payload["indices"]
        if item["security_code"] in {"000300.SH", "399001.SZ"}
    )
    assert payload["turnover_total"] is None


@pytest.mark.parametrize(
    ("query_as_of", "expect_close"),
    [
        (dt.datetime(2026, 11, 13, 6, 59, 59, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2026, 11, 13, 7, 0, 1, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2026, 11, 13, 9, 9, 59, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2026, 11, 13, 9, 15, 1, tzinfo=dt.timezone.utc), True),
    ],
)
def test_market_overview_1500_and_1710_selection(
    world: OverviewState, query_as_of: dt.datetime, expect_close: bool
) -> None:
    world.licence = LICENCE_A
    world.query_as_of = query_as_of
    world.facts = [
        intraday_fact(
            "600000.SH",
            "1",
            query_as_of=query_as_of,
            batch_id=INTRADAY_BATCH if not expect_close else None,
        ),
        close_fact(
            "600000.SH",
            "11",
            "10",
            query_as_of=query_as_of,
            fetched_at=dt.datetime(2026, 11, 13, 9, 11, tzinfo=dt.timezone.utc),
        ),
    ]
    payload = get_overview(world)
    basis = payload["basis"]
    require_component(
        payload,
        basis is not None,
        "15:00/17:10 时点门槛与 PIT 选择，契约 §4/§9",
    )
    if expect_close:
        assert basis["mode"] == "close"
    else:
        assert basis["mode"] != "close"


def test_market_overview_daily_close_uses_decimal_amounts(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = dt.datetime(2026, 11, 13, 9, 15, tzinfo=dt.timezone.utc)
    world.facts = [
        close_fact("600000.SH", "11.25", "10.00", fetched_at=world.query_as_of),
        close_fact("000001.SZ", "9.50", "10.00", fetched_at=world.query_as_of),
    ]
    payload = get_overview(world)
    require_component(
        payload,
        payload["basis"] is not None and payload["basis"]["mode"] == "close",
        "合格 daily_bars 收盘模式与元单位，契约 §2/§4/§9",
    )
    assert_decimal_string(payload["turnover_total"], Decimal("2000"))


def test_market_overview_excludes_suspended_zero_delisted_but_keeps_st(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = [
        close_fact("600000.SH", "11", "10", is_suspended=True),
        close_fact("000001.SZ", "11", "10", volume="0"),
        close_fact("688001.SH", "11", "10", listing_status="delisted"),
        close_fact("000002.SZ", "11", "10", risk_flag="st"),
    ]
    payload = get_overview(world)
    breadth = payload["breadth"]
    require_component(
        payload,
        breadth is not None
        and any(g["key"] == "market.breadth.limit_counts" for g in payload["gaps"]),
        "停牌/零量/退市资格排除与 ST 基础宽度，契约 §3.1/§5.2/§9",
    )
    assert payload["basis"]["trading"] == 1
    assert breadth["up"] + breadth["down"] + breadth["flat"] == 1
    assert breadth["limit_up"] is None and breadth["limit_down"] is None


def test_market_overview_etf_index_and_bj_scope(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = [
        close_fact("510001.SH", "1.01", "1.00", kind="etf"),
        close_fact("000300.SH", "4000", "3990", kind="index"),
        close_fact("830001.BJ", "10.1", "10.0"),
        close_fact("600000.SH", "11", "10"),
    ]
    payload = get_overview(world)
    require_component(
        payload,
        payload["basis"] is not None and payload["breadth"] is not None,
        "ETF/指数/BJ 沪深股票口径过滤，契约 §3.1/§9",
    )
    assert payload["basis"]["scope"] == "沪深股票口径"
    assert payload["breadth"]["up"] + payload["breadth"]["down"] + payload["breadth"]["flat"] == 1
    assert all(item["security_code"] != "510001.SH" for item in payload["indices"])
    assert any(item["security_code"] == "000300.SH" for item in payload["indices"])


def test_market_overview_limit_counts_need_rule_evidence(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = [close_fact("600000.SH", "11", "10")]
    payload = get_overview(world)
    breadth = payload["breadth"]
    require_component(
        payload,
        breadth is not None
        and any(
            gap["key"] == "market.breadth.limit_counts" and gap["reason"] == "no_source"
            for gap in payload["gaps"]
        ),
        "缺 T 日规则或最小价位单位时 limit_* 为 null，契约 §5.2/§9",
    )
    assert breadth["limit_up"] is None and breadth["limit_down"] is None


def test_market_overview_coverage_threshold_stays_disabled(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = INTRADAY_QUERY
    world.facts = complete_intraday_facts()
    payload = get_overview(world)
    basis = payload["basis"]
    no_source_gaps = [gap for gap in payload["gaps"] if gap["reason"] == "no_source"]
    require_component(
        payload,
        basis is not None
        and payload.get("coverage_threshold") is None
        and basis.get("coverage_threshold") is None
        and bool(no_source_gaps)
        and all(gap["reason"] != "coverage_unknown" for gap in payload["gaps"]),
        "coverage_threshold 保持 disabled，相关值为 null 且不冒充覆盖率证据，契约 §3.1",
    )
    assert payload.get("coverage_threshold") is None
    assert basis.get("coverage_threshold") is None
    assert all(gap["reason"] != "coverage_unknown" for gap in payload["gaps"])


@pytest.mark.parametrize("previous_day", [False, True], ids=["same-day", "fallback"])
def test_market_overview_close_keeps_turnover_for_missing_previous_close(
    world: OverviewState, previous_day: bool,
) -> None:
    world.licence = LICENCE_A
    day = TRADE_DATE - dt.timedelta(days=1) if previous_day else TRADE_DATE
    world.facts = [
        replace(close_fact("999991.SH", "10", "10", amount="100", trade_date=day), pre_close=None),
        close_fact("999992.SZ", "10", "0", amount="200", trade_date=day),
        close_fact("999993.SH", "10", "-1", amount="300", trade_date=day),
    ]
    if not previous_day:
        world.facts.append(close_fact("999994.SZ", "10", "0", is_suspended=True))

    payload = get_overview(world)

    assert payload["basis"]["mode"] == "close"
    assert payload["basis"]["observed_date"] == day.isoformat()
    assert payload["basis"]["trading"] == 3
    assert Decimal(payload["turnover_total"]) == Decimal("600")
    breadth = payload["breadth"]
    assert breadth["missing_change"] == 3
    assert (breadth["up"], breadth["down"], breadth["flat"]) == (None, None, None)
    assert {
        (gap["key"], gap["reason"], gap["message"]) for gap in payload["gaps"]
        if gap["key"] == "market.breadth"
    } == {("market.breadth", "no_source", "3 行缺涨跌幅比较值，未计入涨跌家数")}


def test_market_overview_zero_denominator_keeps_width_null(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = [
        close_fact("600000.SH", "11", "10", is_suspended=True),
        close_fact("000001.SZ", "11", "10", volume="0"),
    ]
    payload = get_overview(world)
    breadth = payload["breadth"]
    width_fields = (
        "up",
        "down",
        "flat",
        "up_ratio",
        "down_ratio",
        "flat_ratio",
        "limit_up",
        "limit_down",
    )
    require_component(
        payload,
        breadth is not None
        and all(breadth[field] is None for field in width_fields)
        and any(gap["reason"] == "no_source" for gap in payload["gaps"]),
        "宽度分母 N=0 时计数与比例均为 null，契约 §1/§5.1",
    )
    assert all(breadth[field] is None for field in width_fields)


@pytest.mark.parametrize("catalog_status", ["declared", "verified_live"])
def test_market_overview_regime_remains_gated(catalog_status: str, world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.facts = [close_fact("000300.SH", "4000", "3990", kind="index")]
    world.regime_feature = {  # type: ignore[attr-defined]
        "f.market_regime": "uptrend",
        "catalog_status": catalog_status,
    }
    payload = get_overview(world)
    assert payload["regime"] is None
    assert payload["regime_position_range"] is None
    regime_gap = next(
        (gap for gap in payload["gaps"] if gap["key"] == "market.regime"),
        None,
    )
    if is_unwired_empty_state(payload) and regime_gap is None:
        pytest.xfail("T-B210 未实现：F25/G-02 未批准时 regime 门控，契约 §7/§9")
    assert regime_gap is not None
    assert regime_gap["reason"] == "no_source"
    assert "F25/G-02 参数未批准" in regime_gap["message"]


def test_market_overview_no_licence_or_all_future_is_unavailable(world: OverviewState) -> None:
    world.query_as_of = QUERY
    world.facts = [
        intraday_fact("600000.SH", "1", licence=None),
        intraday_fact(
            "000001.SZ",
            "-1",
            fetched_at=QUERY + dt.timedelta(minutes=1),
            licence=None,
        ),
    ]
    payload = get_overview(world)
    require_component(
        payload,
        payload["data_status"] == "unavailable"
        and all(item["price"] is None for item in payload["indices"])
        and any(gap["reason"] == "data_licence_unavailable" for gap in payload["gaps"]),
        "无证书与全空 PIT 响应，契约 §6/§8/§9",
    )
    assert payload["data_as_of"] is None
    assert payload["basis"] is None
    assert payload["breadth"] is None
    assert payload["turnover_total"] is None
    assert any(gap["reason"] == "no_source" for gap in payload["gaps"])


def test_fixture_connection_does_not_infer_owner_licence_from_market_facts() -> None:
    state = OverviewState(
        facts=[
            close_fact(
                "830001.BJ",
                "10.1",
                "10.0",
                source="tdx_local",
                licence=LICENCE_B,
            )
        ]
    )

    assert FixtureConnection(state)._licences() == []


@pytest.mark.parametrize(
    ("session", "trade_date"),
    [
        (MarketSession.NON_TRADING_DAY, dt.date(2026, 11, 14)),
        (MarketSession.PRE_OPEN, dt.date(2026, 11, 13)),
    ],
)
def test_market_overview_nontrading_and_preopen_use_stale_close(
    world: OverviewState, session: MarketSession, trade_date: dt.date, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.licence = LICENCE_A
    world.clock = aggregate_models.MarketClock(
        trade_date=trade_date, session=session
    )
    world.query_as_of = dt.datetime.combine(
        trade_date, dt.time(0), tzinfo=dt.timezone.utc
    )
    # 11-14 为休市日，最近已完成收盘批是 11-13；开盘前（11-13 08:00）则用 11-12。
    previous_trade_date = (
        dt.date(2026, 11, 13)
        if session is MarketSession.NON_TRADING_DAY
        else dt.date(2026, 11, 12)
    )
    early_same_day = world.query_as_of - dt.timedelta(minutes=30)
    world.facts = [
        close_fact(
            "600000.SH",
            "11",
            "10",
            trade_date=previous_trade_date,
            query_as_of=world.query_as_of,
        ),
        close_fact(
            "000300.SH",
            "4001",
            "4000",
            trade_date=previous_trade_date,
            query_as_of=world.query_as_of,
            kind="index",
        ),
        # 查询时已可见的当日（或休市日清晨）盘中行，仍不得被当作回退收盘。
        intraday_fact(
            "600000.SH",
            "1",
            query_as_of=world.query_as_of,
            ts=early_same_day,
            fetched_at=early_same_day,
            batch_id=INTRADAY_BATCH,
        ),
        intraday_fact(
            "000300.SH",
            "1",
            query_as_of=world.query_as_of,
            ts=early_same_day,
            fetched_at=early_same_day,
            batch_id=INTRADAY_BATCH,
            kind="index",
        ),
    ]
    # Without a dedicated receipt the old batch is incomplete, even with an amount.
    incomplete = get_overview(world)
    assert incomplete["data_status"] == "partial"
    assert incomplete["indices"][0]["amount"] is None
    # Preserve the stale-only case with a verified previous index version.
    version = dict(vars(world.facts[1]), trade_date=previous_trade_date, raw_amount_present=True)
    monkeypatch.setattr(market_overview, "_index_daily_rows", lambda *_: [version])
    payload = get_overview(world)
    require_component(
        payload,
        payload["data_status"] == "stale"
        and payload["session"] == session.value
        and payload["basis"] is not None
        and payload["basis"]["mode"] == "close"
        and payload["basis"]["observed_date"] == previous_trade_date.isoformat()
        and any(
            item["security_code"] == "000300.SH" and item["price"] == "4001"
            for item in payload["indices"]
        )
        and all(
            item["change_pct"] != "1"
            for item in payload["indices"]
            if item["security_code"] == "000300.SH"
        ),
        "非交易日/开盘前沿用上一完整收盘且不读当日盘中，契约 §4/§8/§9",
    )
    assert payload["trade_date"] == trade_date.isoformat()
    assert payload["basis"]["mode"] == "close"
    assert payload["basis"]["observed_date"] == previous_trade_date.isoformat()
    selected = [
        item for item in payload["indices"] if item["security_code"] == "000300.SH"
    ]
    assert len(selected) == 1
    assert selected[0]["price"] == "4001"
    assert selected[0]["change_pct"] != "1"


def test_market_overview_bj_gate_stays_closed_below_twenty_clean_rows(world: OverviewState) -> None:
    world.licence = LICENCE_A
    if not market_overview_reader_is_wired():
        pytest.xfail("待 #182/T-A172 §10：BJ 门闩运行能力尚未接入")
    world.facts = [
        close_fact(f"830{i:03d}.BJ", "10.1", "10.0", source=source)
        for i in range(1, 20)
        for source in ("mairui", "tdx_local")
    ] + [
        close_fact("830020.BJ", "10.1", "10.0", volume="0", source="mairui"),
        close_fact("830020.BJ", "10.1", "10.0", volume="0", source="tdx_local"),
        close_fact("830021.BJ", "10.1", "10.0", is_suspended=True, source="mairui"),
    ]
    payload = get_overview(world)
    assert payload["basis"] is None
    assert payload["breadth"] is None or (
        payload["breadth"]["up"]
        + payload["breadth"]["down"]
        + payload["breadth"]["flat"]
        == 0
    )


@pytest.mark.xfail(strict=True, reason="待 #182/T-A172 §10.10 可信证据投影（后续单）")
def test_market_overview_bj_gate_positive_requires_twenty_clean_pairs(
    world: OverviewState,
) -> None:
    world.licence = LICENCE_A
    if not market_overview_reader_is_wired():
        pytest.xfail("待 #182/T-A172 §10：BJ 门闩运行能力尚未接入")
    world.facts = [
        close_fact(
            f"830{i:03d}.BJ",
            "10.1",
            "10.0",
            source=source,
            licence=licence,
        )
        for i in range(1, 21)
        for source, licence in (("mairui", LICENCE_A), ("tdx_local", LICENCE_B))
    ] + [
        close_fact(
            "830021.BJ", "10.1", "10.0", source=source, licence=licence, is_suspended=True
        )
        for source, licence in (("mairui", LICENCE_A), ("tdx_local", LICENCE_B))
    ] + [
        close_fact("830022.BJ", "10.1", "10.0", source=source, licence=licence, volume="0")
        for source, licence in (("mairui", LICENCE_A), ("tdx_local", LICENCE_B))
    ]
    # 对照结果、来源时点和规则版本可追溯；该门闩待合入，不宣称主线已验收。
    world.bj_gate_evidence = {  # type: ignore[attr-defined]
        "rule_version": "synthetic-T-A219-bj-2026-11-13",
        "sources": ("mairui", "tdx_local"),
        "reconciled_on": TRADE_DATE.isoformat(),
        "clean_codes": 20,
    }
    payload = get_overview(world)
    breadth = payload["breadth"]
    basis = payload["basis"]
    admitted = (
        basis is not None
        and basis["mode"] == "close"
        and basis["observed_date"] == "2026-11-13"
        and (
            (breadth is not None and breadth["up"] + breadth["down"] + breadth["flat"] == 20)
            or basis.get("eligible") == 20
        )
    )
    assert admitted
    if breadth is not None:
        assert breadth["up"] + breadth["down"] + breadth["flat"] == 20
    else:
        assert basis["eligible"] == 20


def test_market_overview_pit_cross_licence_does_not_borrow_rows(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = INTRADAY_QUERY
    world.facts = [
        intraday_fact(
            "600000.SH",
            "1",
            licence=LICENCE_A,
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
        ),
        intraday_fact(
            "600000.SH",
            "-1",
            licence=LICENCE_B,
            query_as_of=INTRADAY_QUERY,
            batch_id=INTRADAY_BATCH,
        ),
        # 证书 A 下第二只股票使用更晚的行情时点，用以断言 data_as_of 取参与源最早 ts。
        intraday_fact(
            "688001.SH",
            "2",
            licence=LICENCE_A,
            query_as_of=INTRADAY_QUERY,
            ts=dt.datetime(2026, 11, 13, 2, 5, tzinfo=dt.timezone.utc),
            batch_id=INTRADAY_BATCH,
        ),
        intraday_fact(
            "000300.SH",
            "3",
            licence=LICENCE_A,
            query_as_of=INTRADAY_QUERY,
            kind="index",
            batch_id=INTRADAY_BATCH,
        ),
        intraday_fact(
            "000300.SH",
            "-3",
            licence=LICENCE_B,
            query_as_of=INTRADAY_QUERY,
            kind="index",
            batch_id=INTRADAY_BATCH,
        ),
        intraday_fact(
            "600000.SH",
            "5",
            licence=LICENCE_A,
            query_as_of=INTRADAY_QUERY,
            fetched_at=INTRADAY_QUERY + dt.timedelta(minutes=1),
            batch_id=PIT_FUTURE_BATCH,
        ),
        intraday_fact(
            "000301.SH",
            "1",
            licence=None,
            query_as_of=INTRADAY_QUERY,
            kind="index",
            batch_id=INTRADAY_BATCH,
        ),
    ]
    payload = get_overview(world)
    require_component(
        payload,
        payload["data_as_of"] == "2026-11-13T02:00:00Z"
        and len(
            [
                item
                for item in payload["indices"]
                if item["security_code"] == "000300.SH"
            ]
        )
        == 1,
        "同码同日证书归属与未来 fetched_at PIT 过滤，契约 §2/§4/§9",
    )
    assert payload["data_as_of"] <= world.query_as_of.isoformat()
    selected = [
        item for item in payload["indices"] if item["security_code"] == "000300.SH"
    ]
    assert len(selected) == 1
    assert selected[0]["change_pct"] == "3"
    assert dt.datetime.fromisoformat(selected[0]["t"]).astimezone(dt.timezone.utc) == dt.datetime(
        2026, 11, 13, 2, tzinfo=dt.timezone.utc
    )
    assert payload["data_as_of"] == "2026-11-13T02:00:00Z"
    unowned = [
        item for item in payload["indices"] if item["security_code"] == "000301.SH"
    ]
    assert not unowned or (
        unowned[0]["price"] is None and unowned[0]["change_pct"] is None
    )


def test_m1206_mo01_legacy_as_of_follows_selected_rows(world: OverviewState) -> None:
    world.licence = LICENCE_A
    world.query_as_of = dt.datetime.combine(TRADE_DATE, dt.time(6), dt.UTC)
    old, middle, latest, competing, future = (
        world.query_as_of + dt.timedelta(seconds=offset) for offset in (-40, -30, -20, -10, 10)
    )
    old_index = intraday_fact("999991.SH", "-1", kind="index", ts=old, batch_id=INTRADAY_BATCH)
    world.facts = [
        replace(old_index, ts=latest, fetched_at=latest, price=Decimal("11.00")),
        intraday_fact("999992.SZ", "2", ts=middle, batch_id=INTRADAY_BATCH),
        old_index,
    ]

    selected = get_overview(world)
    assert dt.datetime.fromisoformat(selected["indices"][0]["t"]) == latest
    assert selected["indices"][0]["price"] == "11.00"
    assert dt.datetime.fromisoformat(selected["data_as_of"]) == middle

    # A visible quote in either competing batch cannot rescue its future peer.
    future_fetch_batch = uuid.UUID(int=PIT_FUTURE_BATCH.int + 1)
    competing_index = replace(old_index, ts=competing, fetched_at=competing)
    world.facts.extend([
        replace(competing_index, source_licence_id=LICENCE_B),
        intraday_fact("999993.BJ", "-2", ts=old, batch_id=INTRADAY_BATCH),
        replace(competing_index, batch_id=PIT_FUTURE_BATCH),
        replace(competing_index, batch_id=PIT_FUTURE_BATCH, ts=future, price=Decimal("98.00")),
        replace(competing_index, batch_id=future_fetch_batch),
        replace(
            competing_index, batch_id=future_fetch_batch, fetched_at=future, price=Decimal("99.00")
        ),
    ])

    filtered = get_overview(world)
    assert filtered["indices"] == selected["indices"]
    assert filtered["data_as_of"] == selected["data_as_of"]
    assert "intraday_observation" not in filtered
    assert filtered["basis"]["snapshot_id"] is None
    assert (filtered["basis"]["eligible"], filtered["basis"]["observed"]) == (1, 1)
    assert (filtered["breadth"]["up"], filtered["breadth"]["down"]) == (1, 0)
    assert get_overview(world) == filtered  # The fake connection allows only reads.

    world.facts.clear()
    empty = get_overview(world)
    assert empty["data_as_of"] is None
    assert empty["data_status"] == "unavailable"
    assert any(gap["key"] == "market" and gap["reason"] == "no_source" for gap in empty["gaps"])


def test_m1206_mo01_as_of_includes_separate_intraday_observation(
    world: OverviewState,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.licence = LICENCE_A
    world.query_as_of = dt.datetime.combine(TRADE_DATE, dt.time(6), dt.UTC)
    world.facts = [
        intraday_fact(code, "1", ts=world.query_as_of - dt.timedelta(seconds=age))
        for code, age in (("999992.SZ", 20), ("999993.BJ", 40), ("999993.BJ", 30))
    ]
    settled_quotes = [
        {
            "code": fact.code,
            "ts": fact.ts,
            "fetched_at": fact.fetched_at,
            "price": fact.price,
            "pct_change": fact.pct_change,
            "volume": fact.volume,
            "amount": fact.amount,
            "is_suspended": False,
            "limit_up": False,
            "limit_down": False,
            "payload": {"endpoint": market_overview.FULL_MARKET_ENDPOINT, "shares_per_unit": "1"},
        }
        for fact in world.facts
    ]
    monkeypatch.setattr(market_overview, "_latest_full_market", lambda *_args: settled_quotes)

    payload = get_overview(world)

    assert payload["breadth"]["up"] == 1
    observation = payload["intraday_observation"]
    assert observation["observed"] == observation["breadth"]["up"] == 2
    assert dt.datetime.fromisoformat(observation["data_as_of"]) == world.facts[-1].ts
    assert payload["data_as_of"] == observation["data_as_of"]


def test_m1206_mo01_as_of_ignores_superseded_index_close(
    world: OverviewState,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.licence = LICENCE_A
    world.query_as_of = dt.datetime.combine(TRADE_DATE, dt.time(10), dt.UTC)
    world.clock.session = MarketSession.CLOSED
    previous = TRADE_DATE - dt.timedelta(days=1)
    index = "999991.SH"
    world.facts = [close_fact(index, "9", "8", trade_date=previous, kind="index")]
    version = close_fact(index, "11", "9", kind="index")
    version_row = {
        "code": index,
        "trade_date": TRADE_DATE,
        "close": version.close,
        "pre_close": version.pre_close,
        "fetched_at": version.fetched_at,
        "amount": None,
        "volume": None,
        "is_suspended": False,
    }
    monkeypatch.setattr(market_overview, "_index_daily_rows", lambda *_args: [version_row])

    payload = get_overview(world)

    assert payload["indices"][0]["price"] == "11"
    assert dt.datetime.fromisoformat(payload["data_as_of"]) == version.ts


SUSPENSION_AS_OF = dt.datetime.combine(TRADE_DATE, dt.time(17, 15), SHANGHAI)
SUSPENSION_FINAL_AT = dt.datetime.combine(TRADE_DATE, dt.time(17, 10), SHANGHAI)
SUSPENSION_PREVIOUS_DAY = TRADE_DATE - dt.timedelta(days=1)
TRADING_STOCK, SUSPENDED_STOCK, MISSING_STOCK = "999991.SH", "999992.SH", "999993.SH"


def _suspended_bar(
    code: str = SUSPENDED_STOCK,
    *,
    trade_date: dt.date = TRADE_DATE,
    **changes: object,
) -> MarketFact:
    bar = close_fact(
        code, "10", "10", trade_date=trade_date, volume="0", amount="0", is_suspended=True
    )
    return replace(bar, **changes)


def _suspended_placeholder(
    code: str = SUSPENDED_STOCK,
    *,
    trade_date: dt.date = TRADE_DATE,
    **changes: object,
) -> MarketFact:
    # Contract §7④: OHLC, pre_close, volume, and amount are all NULL.
    bar = MarketFact(
        code=code,
        query_as_of=SUSPENSION_AS_OF,
        ts=dt.datetime.combine(trade_date, dt.time(15), SHANGHAI),
        fetched_at=SUSPENSION_FINAL_AT,
        source="mairui",
        source_licence_id=LICENCE_A,
        is_suspended=True,
        is_daily_bar=True,
    )
    return replace(bar, **changes)


def _suspension_overview(facts: list[MarketFact]) -> MarketOverview:
    conn = cast(Connection, FixtureConnection(OverviewState(facts=facts, licence=LICENCE_A)))
    clock = aggregate_models.MarketClock(trade_date=TRADE_DATE, session=MarketSession.CLOSED)
    return build_market_overview(conn, OWNER, clock, SUSPENSION_AS_OF)


@pytest.mark.parametrize("has_missing", [True, False], ids=["missing-bar", "complete-coverage"])
def test_close_suspension_counts_separately_from_observed_and_trading(has_missing: bool) -> None:
    facts = [close_fact(TRADING_STOCK, "11", "10", amount="12.50"), _suspended_bar()]
    if has_missing:
        facts.append(intraday_fact(MISSING_STOCK, "0"))  # Listed stock with no daily bar.

    result = _suspension_overview(facts)

    basis = result.basis
    assert basis is not None
    assert basis.mode == "close"
    assert basis.suspended == 1
    assert basis.eligible == (3 if has_missing else 2)
    assert basis.observed == basis.trading == 1
    assert basis.missing == int(has_missing)
    assert result.breadth is not None
    assert (result.breadth.up, result.breadth.down, result.breadth.flat) == (1, 0, 0)
    assert result.turnover_total == (None if has_missing else "12.50")


def test_close_suspension_counts_unpriced_placeholder() -> None:
    result = _suspension_overview([
        close_fact(TRADING_STOCK, "11", "10", amount="12.50"),
        _suspended_placeholder(),
    ])

    basis = result.basis
    assert basis is not None
    assert basis.mode == "close"
    assert basis.eligible == 2
    assert (basis.observed, basis.trading, basis.suspended, basis.missing) == (1, 1, 1, 0)
    assert result.breadth is not None
    assert (result.breadth.up, result.breadth.down, result.breadth.flat) == (1, 0, 0)
    assert result.turnover_total == "12.50"
    assert all(gap.key != "market.turnover_total" for gap in result.gaps)


@pytest.mark.parametrize(
    "invalid_bar",
    [
        pytest.param(
            _suspended_placeholder(MISSING_STOCK, source_licence_id=LICENCE_B), id="other-licence"
        ),
        pytest.param(
            _suspended_placeholder(MISSING_STOCK, trade_date=SUSPENSION_PREVIOUS_DAY),
            id="other-day",
        ),
        pytest.param(_suspended_placeholder(MISSING_STOCK, source="tdx_local"), id="other-source"),
        pytest.param(
            _suspended_placeholder(
                MISSING_STOCK, fetched_at=SUSPENSION_FINAL_AT - dt.timedelta(seconds=1)
            ),
            id="before-final",
        ),
        pytest.param(
            _suspended_placeholder(
                MISSING_STOCK, fetched_at=SUSPENSION_AS_OF + dt.timedelta(seconds=1)
            ),
            id="after-as-of",
        ),
    ],
)
def test_close_suspension_rejects_untrusted_bar(invalid_bar: MarketFact) -> None:
    result = _suspension_overview([
        close_fact(TRADING_STOCK, "11", "10"),
        _suspended_bar(),
        invalid_bar,
    ])

    basis = result.basis
    assert basis is not None
    assert (basis.suspended, basis.missing) == (1, 1)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"close": None}, id="missing-close"),
        pytest.param({"is_suspended": None}, id="unknown-suspension"),
    ],
)
def test_close_requires_prices_and_known_suspension_status(changes: dict[str, object]) -> None:
    incomplete_bar = replace(close_fact(MISSING_STOCK, "10", "10"), **changes)
    result = _suspension_overview([close_fact(TRADING_STOCK, "11", "10"), incomplete_bar])

    basis = result.basis
    assert basis is not None
    assert (basis.observed, basis.trading, basis.suspended, basis.missing) == (1, 1, 0, 1)


def test_close_suspension_alone_keeps_current_trade_date() -> None:
    result = _suspension_overview([
        _suspended_bar(),
        close_fact(TRADING_STOCK, "11", "10", trade_date=SUSPENSION_PREVIOUS_DAY),
    ])

    basis = result.basis
    assert basis is not None
    assert basis.observed_date == TRADE_DATE
    assert (basis.observed, basis.trading, basis.suspended, basis.missing) == (0, 0, 1, 1)


def test_suspension_outside_market_scope_preserves_prior_close() -> None:
    result = _suspension_overview([
        _suspended_placeholder("999994.BJ"),
        close_fact(TRADING_STOCK, "11", "10", trade_date=SUSPENSION_PREVIOUS_DAY),
    ])

    basis = result.basis
    assert basis is not None and basis.observed_date == SUSPENSION_PREVIOUS_DAY
    assert (basis.eligible, basis.observed, basis.trading, basis.suspended, basis.missing) == (1, 1, 1, 0, 0)
    assert result.turnover_total == "1000"
    assert any("BJ" in gap.message for gap in result.gaps)


def test_zero_eligible_stocks_preserves_independent_index_quote() -> None:
    result = _suspension_overview([
        close_fact("999994.BJ", "12", "11"),
        close_fact("999995.SH", "11", "10", kind="index"),
    ])

    assert result.basis is None and result.breadth is None
    assert any(gap.key == "market.breadth" and gap.reason.value == "no_source" for gap in result.gaps)
    assert [(card.security_code, card.price) for card in result.indices] == [("999995.SH", "11")]


@pytest.mark.parametrize("with_prices", [False, True])
def test_suspended_index_cannot_select_a_close_batch(with_prices: bool) -> None:
    index_fact = _suspended_bar if with_prices else _suspended_placeholder
    result = _suspension_overview([
        index_fact("999995.SH", kind="index"),
        close_fact(TRADING_STOCK, "11", "10", trade_date=SUSPENSION_PREVIOUS_DAY),
    ])

    assert result.basis is not None and result.basis.observed_date == SUSPENSION_PREVIOUS_DAY
    assert result.basis.trading == 1 and result.turnover_total == "1000"
    assert len(result.indices) == 1 and result.indices[0].price is None


def test_zero_volume_zero_amount_preserves_proven_total() -> None:
    result = _suspension_overview([
        close_fact(TRADING_STOCK, "11", "10", amount="15"),
        close_fact(MISSING_STOCK, "10", "10", volume="0", amount="0"),
    ])
    assert result.basis is not None and result.basis.trading == 1
    assert result.turnover_total == "15"


@pytest.mark.parametrize("exact_day", [True, False], ids=["exact-day", "fallback"])
def test_close_suspension_daily_rows_sql_predicate(exact_day: bool) -> None:
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []

    _daily_rows(conn, (SUSPENDED_STOCK,), LICENCE_A, TRADE_DATE, SUSPENSION_AS_OF, exact_day=exact_day)

    conn.execute.assert_called_once()
    statement = conn.execute.call_args.args[0]
    where = str(statement.compile(dialect=postgresql.dialect())).split("WHERE", 1)[1]
    exclusions = re.findall(r"\bis_suspended\s*(?:IS\s+|=\s*)FALSE\b", where, re.IGNORECASE)
    # Exact-day prices still require an unsuspended row. Fallback applies it in both selects.
    assert len(exclusions) == (1 if exact_day else 2)
    for price in ("close", "pre_close"):
        assert where.count(f"market.daily_bars.{price} IS NOT NULL") == (1 if exact_day else 2)
