"""SLICE1 BE-3 acceptance: collection publishes owner SSE quote frames."""

from __future__ import annotations

import asyncio
import datetime as dt
import http.client
import json
import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import redis
from app.api.v1 import aggregates, notifications, quotes
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, SessionStore
from app.config import Settings, load_yaml_dir
from app.config_files import BusinessConfig
from app.db.tables.accounts import accounts, holdings, opening_positions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata import quotes_read, realtime_collect
from fastapi import FastAPI
from sqlalchemy import Connection, Engine, create_engine, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url

BEIJING = dt.timezone(dt.timedelta(hours=8))
DAY = dt.date(2041, 5, 9)
PREVIOUS = DAY - dt.timedelta(days=1)
CLOSED = DAY + dt.timedelta(days=1)
WATCH, HOLD = "999991.SH", "999992.SH"
INTERVAL = 11


def at(day: dt.date, time: str) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(time), BEIJING)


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

    for module in (aggregates, notifications, quotes_read):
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
    """Run real SQL and release collector savepoints inside a rollback-only test transaction."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        yield self.connection

    @contextmanager
    def begin(self) -> Iterator[Connection]:
        with self.connection.begin_nested():
            yield self.connection


@dataclass
class Rows:
    conn: Connection
    engine: FixtureEngine
    owner: uuid.UUID
    licence: uuid.UUID
    account: uuid.UUID


@pytest.fixture
def rows(db_engine: Engine) -> Iterator[Rows]:
    owner, licence, account = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with db_engine.connect() as conn:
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
    *,
    redis_url: str | None = None,
) -> Settings:
    config = business.model_dump()
    config["realtime"]["intervals"].update(
        quote_interval_s=INTERVAL,
        stale_threshold_s=threshold,
    )
    return Settings.model_construct(
        business=BusinessConfig.model_validate(config),
        realtime_quotes_source="mairui",
        redis_url=redis_url,
    )


def route_app(rows: Rows, settings: Settings) -> FastAPI:
    app = FastAPI()
    for router in (aggregates.router, quotes.router, notifications.router):
        app.include_router(router)
    app.dependency_overrides[deps.get_engine] = lambda: rows.engine
    app.dependency_overrides[deps.get_settings] = lambda: settings
    return app


@pytest.fixture
def streaming(rows, business_config, redis_url: str):
    address = urlsplit(redis_url)
    assert (
        address.scheme == "redis"
        and address.hostname
        and address.port
        and address.username is None
        and address.password is None
    ), "SSE 测试仅使用无口令的隔离 Redis"
    settings = settings_for(business_config, 47, redis_url=redis_url)
    with redis.Redis.from_url(
        redis_url, socket_timeout=2, socket_connect_timeout=2
    ) as client:
        assert client.ping(), "隔离 Redis 无法访问"
        store = SessionStore(client, idle_ttl_s=60, absolute_ttl_s=120)
        sid, session = store.create(str(rows.owner))
        app = route_app(rows, settings)
        app.dependency_overrides[deps.get_redis] = lambda: client
        app.dependency_overrides[deps.get_session_store] = lambda: store
        try:
            yield app, sid, settings
        finally:
            store.delete(session)
            prefix = f"p2n06:sse:{rows.owner}:"
            keys = list(client.scan_iter(match=f"{prefix}*"))
            if keys:
                client.delete(*keys)


def read_stream(
    app: FastAPI,
    sid: str,
    *,
    after_connect: Callable[[], None] = lambda: None,
    last_event_id: str | None = None,
) -> list[tuple[str, dict]]:
    """Read the authenticated HTTP stream through its first heartbeat, then disconnect."""
    chunks: list[str] = []

    async def read() -> None:
        disconnected = False

        async def receive():
            return {"type": "http.disconnect" if disconnected else "http.request"}

        async def send(message):
            nonlocal disconnected
            if message["type"] == "http.response.start":
                assert message["status"] == 200, message
                content_type = dict(message["headers"])[b"content-type"]
                assert content_type.startswith(b"text/event-stream"), content_type
                return
            chunk = message["body"].decode()
            chunks.append(chunk)
            if chunk.startswith("retry:"):
                after_connect()
            if chunk.startswith("event: heartbeat\n"):
                disconnected = True

        headers = [(b"cookie", f"{SESSION_COOKIE}={sid}".encode())]
        if last_event_id is not None:
            headers.append((b"last-event-id", last_event_id.encode()))
        request = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "method": "GET",
            "path": "/stream",
            "query_string": b"",
            "headers": headers,
        }
        async with asyncio.timeout(30):
            await app(request, receive, send)

    asyncio.run(read())
    events = []
    for frame in "".join(chunks).split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in frame.splitlines() if ": " in line
        )
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    assert any(kind == "heartbeat" for kind, _ in events), events
    return events


def fictional_quotes() -> list[dict[str, str]]:
    return [
        {
            "dm": code,
            "t": tick.strftime("%Y-%m-%d %H:%M:%S"),
            "p": price,
            "pc": "1.25",
            "cje": "2300",
            "v": "100",
        }
        for (code, tick), price in zip(QUOTE_TIMES.items(), ("12.34", "23.45"), strict=True)
    ]


def collect(
    rows: Rows,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> int:
    """Drive the production publish path: hook is None, fetch is stubbed below the hook seam.

    Passing ``upstream=`` is the documented test hook that writes rows but must not
    publish to Redis (PR-B: 注入测试上游不把虚构响应发到 stream). CI sets
    MAIRUI_MODE=replay, so ``verification_is_offline`` is forced off like the
    existing slice1 publish unit tests.
    """
    fetch = Mock(return_value=(200, fictional_quotes()))
    credential = Mock(side_effect=AssertionError("SLICE1 forbids reading credentials"))
    monkeypatch.setattr(realtime_collect, "verification_is_offline", lambda: False)
    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    written = realtime_collect.collect_realtime_quotes(
        rows.conn,
        settings,
        owner=rows.owner,
        now=COLLECT_AT,
        secret_loader=credential,
        engine=rows.engine,
        stop=tmp_path / "STOP",
        halt=tmp_path / "HALT",
    )
    fetch.assert_called()
    credential.assert_not_called()
    return written


def assert_collected_rows(rows: Rows) -> None:
    saved = rows.conn.execute(
        select(quotes_snapshot).where(
            quotes_snapshot.c.source_licence_id == rows.licence
        )
    ).all()
    assert {row.code: row.ts for row in saved} == QUOTE_TIMES, saved
    assert len(saved) == 2 and all(row.fetched_at == COLLECT_AT for row in saved), saved


def test_be1_sse_heartbeat_omits_threshold_and_row_fields(streaming, clock):
    app, sid, _ = streaming
    assert read_stream(app, sid) == [("heartbeat", {"at": clock.now.isoformat()})]


def test_be1_be3_collection_publishes_owner_quote_frame_in_section8_shape(
    rows,
    streaming,
    clock,
    tmp_path,
    monkeypatch,
):
    app, sid, settings = streaming

    def after_connect() -> None:
        assert collect(rows, settings, tmp_path, monkeypatch) == 2
        assert_collected_rows(rows)

    events = read_stream(app, sid, after_connect=after_connect)
    frames = [data for kind, data in events if kind == "quote"]
    assert len(frames) == 1, (
        f"采集成功落库后应见 1 帧 quote，实际 {frames!r}，事件 {events!r}"
    )
    (frame,) = frames
    assert set(frame) == {"items", "data_as_of"}, frame
    assert len(frame["items"]) == 2, frame
    items = {item["security_code"]: item for item in frame["items"]}
    assert set(items) == set(QUOTE_TIMES), frame
    for code, tick in QUOTE_TIMES.items():
        item = items[code]
        assert set(item) == {
            "security_code",
            "name",
            "price",
            "change_pct",
            "amount",
            "t",
        }, item
        assert item["name"] == f"虚构 {code}", item
        assert dt.datetime.fromisoformat(item["t"]) == tick, item
        assert all(
            isinstance(item[field], str) for field in ("price", "change_pct", "amount")
        ), item
        assert Decimal(item["price"]) == Decimal(
            "12.34" if code == WATCH else "23.45"
        ), item
        assert Decimal(item["change_pct"]) == Decimal("1.25"), item
        assert Decimal(item["amount"]) == Decimal(2300), item
    earliest = min(dt.datetime.fromisoformat(item["t"]) for item in items.values())
    assert dt.datetime.fromisoformat(frame["data_as_of"]) == earliest, frame


def test_be3_unchanged_collection_does_not_publish_another_quote(
    rows,
    streaming,
    clock,
    tmp_path,
    monkeypatch,
):
    app, sid, settings = streaming

    def first_collection() -> None:
        assert collect(rows, settings, tmp_path, monkeypatch) == 2
        assert_collected_rows(rows)

    def repeat_collection() -> None:
        assert collect(rows, settings, tmp_path, monkeypatch) == 0
        assert_collected_rows(rows)

    initial = read_stream(app, sid, after_connect=first_collection)
    repeated = read_stream(app, sid, after_connect=repeat_collection)
    assert repeated == [("heartbeat", {"at": clock.now.isoformat()})], repeated
    assert any(kind == "quote" for kind, _ in initial), (
        f"首轮未见 quote，实际 {initial!r}"
    )


def test_be3_publication_failure_leaves_no_quote_event(
    rows,
    streaming,
    clock,
    tmp_path,
    monkeypatch,
):
    app, sid, settings = streaming
    unavailable = Mock(side_effect=redis.ConnectionError("injected Redis outage"))

    def after_connect() -> None:
        with monkeypatch.context() as outage:
            outage.setattr(redis.Redis, "execute_command", unavailable)
            # The collection count reports rows in PostgreSQL, independently of SSE.
            assert collect(rows, settings, tmp_path, monkeypatch) == 2
        assert_collected_rows(rows)

    events = read_stream(app, sid, after_connect=after_connect)
    assert events == [("heartbeat", {"at": clock.now.isoformat()})], events
    assert unavailable.called, "未见发布 I/O，Redis 故障未经过报价发布路径"
