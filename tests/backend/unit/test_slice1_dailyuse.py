"""SLICE1 BE-1/2 acceptance using fictional rows in isolated PostgreSQL."""

from __future__ import annotations

import datetime as dt
import http.client
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.aggregates import products
from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.accounts import accounts, holdings, opening_positions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata import quotes_read
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

BEIJING = dt.timezone(dt.timedelta(hours=8))
DAY = dt.date(2041, 5, 9)
PREVIOUS = DAY - dt.timedelta(days=1)
CLOSED = DAY + dt.timedelta(days=1)
WATCH, HOLD = "999991.SH", "999992.SH"
INTERVAL = 11


def at(day: dt.date, time: str) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(time), BEIJING)


CLOSE = at(DAY, "15:00")
PRIOR_CLOSE = at(PREVIOUS, "15:00")
COLLECT_AT = at(DAY, "10:00:15")
QUOTE_TIMES = {WATCH: at(DAY, "10:00:11"), HOLD: at(DAY, "10:00:02")}


@dataclass
class Clock:
    now: dt.datetime


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock(COLLECT_AT)

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return clock.now.astimezone(tz) if tz else clock.now.replace(tzinfo=None)

    for module in (aggregates, quotes_read):
        monkeypatch.setattr(
            module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FrozenDateTime}))
        )
    return clock


@pytest.fixture(autouse=True)
def block_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    https = Mock(side_effect=AssertionError("SLICE1 forbids real HTTPS"))
    monkeypatch.setattr(http.client, "HTTPSConnection", https)
    yield
    https.assert_not_called()


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    database_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL 验收")
    url = make_url(database_url).set(drivername="postgresql+psycopg")
    engine = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        yield engine
    finally:
        engine.dispose()


class FixtureEngine:
    """Reuse the rollback-only test connection for HTTP reads."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        yield self.connection


@dataclass
class Rows:
    conn: Connection
    engine: FixtureEngine
    owner: uuid.UUID
    licence: uuid.UUID
    account: uuid.UUID

    def daily(
        self, fetched_at: dt.datetime, *, day: dt.date = DAY, price: str = "12"
    ) -> None:
        bar = DailyBar(
            code=WATCH,
            trade_date=day,
            adj_type="none",
            open=Decimal(10),
            high=Decimal(13),
            low=Decimal(9),
            close=Decimal(price),
            pre_close=Decimal(10),
            volume=Decimal(1000),
            amount=Decimal(12000),
            is_suspended=False,
        )
        stats = upsert_daily_bars(
            self.conn,
            DailyBarsResult(bars=[bar]),
            source="mairui",
            licence_id=self.licence,
            fetched_at=fetched_at,
        )
        assert stats.inserted == 1, stats

    def snapshot(self, ts: dt.datetime, fetched_at: dt.datetime) -> None:
        self.conn.execute(
            insert(quotes_snapshot).values(
                code=WATCH,
                ts=ts,
                fetched_at=fetched_at,
                price=Decimal(14),
                pct_change=Decimal("1.25"),
                amount=Decimal(280),
                source="mairui",
                source_licence_id=self.licence,
                batch_id=uuid.uuid4(),
            )
        )


@pytest.fixture
def rows(db_engine: Engine) -> Iterator[Rows]:
    owner, licence, account = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        connection = db_engine.connect()
    except OperationalError:
        pytest.skip("无法连接 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL 验收")
    with connection as conn:
        transaction = conn.begin()
        try:
            # All user, licence metadata, holdings and market rows are fictional.
            conn.execute(
                insert(users).values(
                    id=owner,
                    username=f"slice1_{owner.hex[:16]}",
                    password_hash="unused",
                    role="user",
                    status="approved",
                )
            )
            conn.execute(
                insert(user_data_licences).values(
                    id=licence,
                    user_id=owner,
                    status="active",
                    ciphertext=b"\x00",
                    licence_hmac=uuid.uuid4().bytes,
                    seal_key_version=1,
                    tier="annual",
                )
            )
            conn.execute(
                pg_insert(securities)
                .values(
                    [
                        {
                            "code": code,
                            "type": "stock",
                            "name": f"虚构 {code}",
                            "exchange": "SH",
                            "listing_status": "listed",
                        }
                        for code in (WATCH, HOLD)
                    ]
                )
                .on_conflict_do_nothing(index_elements=[securities.c.code])
            )
            for day, is_open in [(PREVIOUS, True), (DAY, True), (CLOSED, False)]:
                fact = pg_insert(trading_calendar).values(date=day, is_open=is_open)
                conn.execute(
                    fact.on_conflict_do_update(
                        index_elements=[trading_calendar.c.date],
                        set_={"is_open": is_open},
                    )
                )
            conn.execute(
                insert(accounts).values(id=account, user_id=owner, name="虚构账户")
            )
            conn.execute(
                insert(opening_positions).values(
                    account_id=account,
                    security_code=HOLD,
                    quantity=100,
                    cost_price=9,
                    as_of_date=PREVIOUS,
                )
            )
            conn.execute(
                insert(holdings).values(
                    account_id=account,
                    security_code=HOLD,
                    quantity=100,
                    avg_cost=9,
                )
            )
            conn.execute(
                insert(watchlist_items).values(user_id=owner, security_code=WATCH)
            )
            conn.execute(
                insert(user_realtime_prefs).values(user_id=owner, focus_codes=[WATCH])
            )
            yield Rows(conn, FixtureEngine(conn), owner, licence, account)
        finally:
            transaction.rollback()


@pytest.fixture(scope="module")
def business_config(repo_root: Path) -> BusinessConfig:
    return BusinessConfig.model_validate(load_yaml_dir(repo_root / "config"))


def settings_for(
    business: BusinessConfig,
    threshold: int | None,
) -> Settings:
    config = business.model_dump()
    config["realtime"]["intervals"].update(
        quote_interval_s=INTERVAL,
        stale_threshold_s=threshold,
    )
    return Settings.model_construct(
        business=BusinessConfig.model_validate(config),
        realtime_quotes_source="mairui",
        redis_url=None,
    )


def route_app(rows: Rows, settings: Settings) -> FastAPI:
    app = FastAPI()
    for router in (aggregates.router, quotes.router):
        app.include_router(router)
    app.dependency_overrides[deps.get_engine] = lambda: rows.engine
    # The synthetic setup and GET intentionally share uncommitted rollback-only fixtures.
    app.dependency_overrides[aggregates.terminal_connection] = lambda: rows.conn
    app.dependency_overrides[deps.get_settings] = lambda: settings
    return app


def api_get(
    rows: Rows,
    settings: Settings,
    path: str,
    **params: str,
) -> dict:
    app = route_app(rows, settings)
    session = Session("unused", str(rows.owner), "unused", COLLECT_AT.isoformat())
    app.dependency_overrides[deps.get_session_store] = lambda: SimpleNamespace(
        get=lambda sid: session if sid == "slice1-fixture-session" else None
    )
    with TestClient(app, cookies={SESSION_COOKIE: "slice1-fixture-session"}) as client:
        response = client.get(path, params=params)
    assert response.status_code == 200, (path, response.status_code, response.text)
    return response.json()


@pytest.mark.parametrize(
    "threshold", [pytest.param(None, id="null"), pytest.param(47, id="explicit")]
)
@pytest.mark.parametrize(
    ("path", "scope", "explicit_account"),
    [
        pytest.param("/terminal", "all", False, id="terminal-all"),
        pytest.param("/terminal", "watchlist", False, id="terminal-watchlist"),
        pytest.param("/terminal", "holdings", False, id="terminal-holdings"),
        pytest.param("/terminal", "all", True, id="terminal-account"),
        pytest.param("/terminal", "watchlist", True, id="terminal-account-watchlist"),
        pytest.param("/terminal", "holdings", True, id="terminal-account-holdings"),
        pytest.param("/today", None, False, id="today-default"),
        pytest.param("/today", None, True, id="today-account"),
    ],
)
def test_be1_aggregate_top_level_effective_threshold(
    rows,
    clock,
    business_config,
    threshold,
    path,
    scope,
    explicit_account,
):
    settings = settings_for(business_config, threshold)
    expected = 2 * INTERVAL if threshold is None else threshold
    assert settings.business.realtime.intervals.effective_stale_threshold_s == expected
    params = {"scope": scope} if scope else {}
    if explicit_account:
        params["account_id"] = str(rows.account)
    body = api_get(rows, settings, path, **params)
    assert body["account_id"] == str(rows.account), body
    if scope:
        expected_codes = {
            "all": {WATCH, HOLD},
            "watchlist": {WATCH},
            "holdings": {HOLD},
        }
        assert {row["security_code"] for row in body["rows"]} == expected_codes[
            scope
        ], body
    actual = body.get("stale_threshold_s")
    assert type(actual) is int and actual >= 1 and actual == expected, (
        f"{path} {scope=} {explicit_account=}: stale_threshold_s={actual!r}, "
        f"present={'stale_threshold_s' in body}; expected integer {expected}"
    )


@pytest.mark.parametrize("path", ["/terminal", "/today"], ids=["terminal", "today"])
@pytest.mark.parametrize(
    ("threshold", "age_s", "status"),
    [
        pytest.param(None, 25, "stale", id="null-22s"),
        pytest.param(47, 35, "fresh", id="explicit-47s"),
    ],
)
def test_be1_aggregates_use_effective_threshold_to_age_quotes(
    rows,
    clock,
    business_config,
    path,
    threshold,
    age_s,
    status,
):
    tick = clock.now - dt.timedelta(seconds=age_s)
    rows.snapshot(tick, clock.now)
    body = api_get(rows, settings_for(business_config, threshold), path)
    items = body["rows"] if path == "/terminal" else body["focus"]["items"]
    row = next(item for item in items if item["security_code"] == WATCH)
    assert dt.datetime.fromisoformat(row["quote"]["t"]) == tick, row
    assert row["data_status"] == status, (path, age_s, row)


def test_be1_quotes_omits_threshold(rows, clock, business_config):
    rows.snapshot(QUOTE_TIMES[WATCH], clock.now)
    body = api_get(rows, settings_for(business_config, 47), "/quotes", codes=WATCH)
    assert "stale_threshold_s" not in body, body
    assert len(body["items"]) == 1 and body["items"][0]["security_code"] == WATCH, body
    assert "stale_threshold_s" not in body["items"][0], body


@pytest.mark.parametrize("kind", ["daily-close", "realtime"])
def test_be2_quotes_item_data_as_of_matches_t(rows, clock, business_config, kind):
    if kind == "daily-close":
        clock.now = at(DAY, "17:10:01")
        tick, fetched_at = CLOSE, clock.now
        rows.daily(fetched_at)
        expected_price = Decimal(12)
    else:
        tick, fetched_at = QUOTE_TIMES[WATCH], clock.now
        rows.snapshot(tick, fetched_at)
        expected_price = Decimal(14)
    body = api_get(rows, settings_for(business_config, None), "/quotes", codes=WATCH)
    (item,) = body["items"]
    assert (
        item["security_code"] == WATCH and Decimal(item["price"]) == expected_price
    ), item
    assert item["t"] == tick.isoformat(), item
    assert "fetched_at" not in item, item
    assert (
        item["data_as_of"] == item["t"] and item["data_as_of"] != fetched_at.isoformat()
    ), item


@pytest.mark.parametrize(
    ("query_time", "fetch_time", "closed", "today_visible"),
    [
        pytest.param("12:00", "12:00", False, False, id="lunch"),
        pytest.param("14:59:59", "14:59:59", False, False, id="before-1500"),
        pytest.param("15:00", "15:00", False, False, id="at-1500"),
        pytest.param("15:00:01", "15:00:01", False, False, id="after-1500"),
        pytest.param("17:09:59", "17:09:59", False, False, id="before-1710"),
        pytest.param("17:10", "17:10", False, True, id="at-1710-fetched-equals-query"),
        pytest.param("17:10:01", "17:10", False, True, id="after-1710"),
        pytest.param("17:10:01", "14:59:59", False, False, id="old-intraday-at-final"),
        pytest.param("17:10:01", "17:09:59", False, False, id="early-close-at-final"),
        pytest.param("17:10:01", "17:10:02", False, False, id="future-fetch"),
        pytest.param("10:00", "17:10", True, True, id="closed-day"),
    ],
)
def test_be2_daily_close_1710_and_query_visibility(
    rows,
    clock,
    business_config,
    query_time,
    fetch_time,
    closed,
    today_visible,
):
    clock.now = at(CLOSED if closed else DAY, query_time)
    rows.daily(at(PREVIOUS, "17:10"), day=PREVIOUS, price="11")
    rows.daily(at(DAY, fetch_time))
    body = api_get(rows, settings_for(business_config, None), "/quotes", codes=WATCH)
    (item,) = body["items"]
    expected = CLOSE if today_visible else PRIOR_CLOSE
    assert item["t"] == expected.isoformat(), (
        f"query_as_of={clock.now.isoformat()}, fetched_at={at(DAY, fetch_time).isoformat()}",
        item,
    )
    assert Decimal(item["price"]) == Decimal("12" if today_visible else "11"), item


@pytest.mark.parametrize(
    "suggested_at",
    [
        pytest.param(at(DAY, "14:00"), id="suggestion-earlier"),
        pytest.param(at(DAY, "16:00"), id="quote-earlier"),
    ],
)
def test_be2_terminal_row_uses_earlier_of_quote_t_and_suggestion(
    rows,
    clock,
    business_config,
    monkeypatch,
    suggested_at,
):
    clock.now = at(DAY, "17:11")
    rows.daily(at(DAY, "17:10"))
    suggestion = SimpleNamespace(
        id=uuid.uuid4(),
        status="active",
        origin="daily_batch",
        name=f"虚构 {WATCH}",
        risk_flags=[],
        created_at=clock.now,
        supersedes_id=None,
        superseded_by_id=None,
        holding_context={
            "suggestion_view": {
                "security_code": WATCH,
                "data_as_of": suggested_at.isoformat(),
                "strategies": [],
                "executability": {"status": "not_applicable"},
                "consensus": {"status": "none"},
                "dimension_matrix": [],
            }
        },
    )
    monkeypatch.setattr(
        products, "owned_suggestions", lambda *_args: {WATCH: suggestion}
    )
    body = api_get(
        rows, settings_for(business_config, None), "/terminal", scope="watchlist"
    )
    (row,) = body["rows"]
    assert row["suggestion"]["id"] == str(suggestion.id), row
    assert dt.datetime.fromisoformat(row["quote"]["t"]) == CLOSE, row
    assert dt.datetime.fromisoformat(row["data_as_of"]) == min(CLOSE, suggested_at), row
