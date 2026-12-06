"""RT-03：以虚构夹具验收四条真实 HTTP/SSE 读发布路径的时点契约。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any, Self, cast
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import redis
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import (
    Connection,
    Engine,
    Select,
    column,
    create_engine,
    event,
    insert,
    literal,
    select,
    table,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import ExecutionContext, make_url

from app.api.v1 import aggregates, notifications, quotes
from app.auth import deps
from app.auth.sessions import SessionStore
from app.common.errors import install_exception_handlers
from app.config import Settings, get_settings
from app.config_files import BusinessConfig
from app.db.tables.licences import user_data_licence_status, user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars_consumer
from app.marketdata import (
    daily_snapshot,
    quotes_read,
    realtime_close,
    realtime_collect,
    realtime_publish,
)
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.notify import transport
from tests.backend.unit import test_slice1_dailyuse
from tests.backend.unit.test_slice1_be3_sse import read_stream
from tests.backend.unit.test_slice1_dailyuse import FixtureEngine, at

business_config = test_slice1_dailyuse.business_config

DAY = dt.date(2041, 6, 7)  # 虚构日历中的周五。
PREVIOUS = DAY - dt.timedelta(days=1)
OLDER = DAY - dt.timedelta(days=2)
WEEKEND = DAY + dt.timedelta(days=1)
HOLIDAY = DAY + dt.timedelta(days=3)
WATCH, SECOND, INDEX, OTHER_INDEX, OUTSIDE = (
    f"99999{i}.SH" for i in range(1, 6)
)

QUOTE_FIELDS = {
    "security_code", "name", "price", "change_pct", "volume", "amount", "t",
    "data_status", "data_as_of", "gaps",
}
TERMINAL_FIELDS = {
    "account_id", "server_time", "trade_date", "session", "account", "stale_threshold_s",
    "rows", "truncated", "unread_notifications", "data_status", "data_as_of", "gaps",
}
TERMINAL_ROW_FIELDS = {
    "security_code", "name", "security_type", "in_watchlist", "focus", "quote", "holding",
    "suggestion", "active_reason_count", "max_risk_level", "data_status", "data_as_of",
}
OVERVIEW_FIELDS = {
    "basis", "trade_date", "session", "indices", "breadth", "regime", "regime_position_range",
    "turnover_total", "data_status", "data_as_of", "gaps",
}
SSE_FIELDS = {"security_code", "name", "price", "change_pct", "amount", "t"}


def instant(value: str | None) -> dt.datetime | None:
    if value is None:
        return None
    stamp = dt.datetime.fromisoformat(value)
    assert stamp.utcoffset() is not None, value
    return stamp


@dataclass
class World:
    conn: Connection
    owner: uuid.UUID
    licence: uuid.UUID
    now: dt.datetime
    app: FastAPI
    settings: Settings

    def snapshot(
        self, code: str, ts: dt.datetime, fetched_at: dt.datetime, price: int | None,
        *, batch: uuid.UUID | None = None, revision: int = 0,
    ) -> None:
        self.conn.execute(insert(quotes_snapshot).values(
            code=code, ts=ts, fetched_at=fetched_at, price=price, pct_change=1,
            amount=200, volume=20, is_suspended=False, source="mairui",
            source_licence_id=self.licence, batch_id=batch or uuid.uuid4(),
            revision=revision,
        ))

    def daily(
        self, code: str, day: dt.date, fetched_at: dt.datetime, price: int, *, pre_close: int = 10,
    ) -> None:
        stats = upsert_daily_bars(
            self.conn,
            DailyBarsResult(bars=[DailyBar(
                code=code, trade_date=day, adj_type="none", open=Decimal(price),
                high=Decimal(price), low=Decimal(price), close=Decimal(price),
                pre_close=Decimal(pre_close), volume=Decimal(20), amount=Decimal(200),
                is_suspended=False,
            )]),
            source="mairui", licence_id=self.licence, fetched_at=fetched_at,
        )
        assert stats.inserted == 1, stats

    def get(self, path: str, **params: str) -> dict[str, Any]:
        with TestClient(self.app) as client:
            response = client.get(path, params=params)
        assert response.status_code == 200, (path, response.status_code, response.text)
        body = response.json()
        assert isinstance(body, dict)
        return body


@pytest.fixture
def world(business_config: BusinessConfig, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    assert raw, "缺少隔离测试环境 AIA_TEST_DATABASE_URL"
    url = make_url(raw)
    ci = os.environ.get("GITHUB_ACTIONS") == "true" and url.database == "o67_aia_test"
    assert url.host in {"127.0.0.1", "localhost"}
    assert not url.query
    local = url.port == 55432 and url.database in {"aia", "aia_0057"}
    assert local or (ci and url.port == 5432), "RT-03 需要已迁移的隔离测试库"
    engine = create_engine(url.set(drivername="postgresql+psycopg"),
                           connect_args={"connect_timeout": 3})
    owner, licence = uuid.uuid4(), uuid.uuid4()
    settings = Settings.model_construct(business=business_config)
    app = FastAPI()
    install_exception_handlers(app)
    for router in (quotes.router, aggregates.router, notifications.router):
        app.include_router(router)

    try:
        with engine.connect() as conn, conn.begin() as transaction:
            # 共享测试库中的虚构夹具。整笔回滚，已有证券/日历行不覆盖。
            conn.execute(insert(users).values(
                id=owner, username=f"rt03_{owner.hex[:16]}", password_hash="unused",  # noqa: S106 - 虚构占位值
                role="user", status="approved",
            ))
            conn.execute(insert(user_data_licences).values(
                id=licence, user_id=owner, status="active", ciphertext=b"\x00",
                licence_hmac=uuid.uuid4().bytes, seal_key_version=1, tier="annual",
            ))
            conn.execute(pg_insert(securities).on_conflict_do_nothing(), [
                {"code": code, "type": kind, "name": f"虚构 {code}", "exchange": "SH",
                 "listing_status": "listed"}
                for code, kind in (
                    (WATCH, "stock"), (SECOND, "stock"), (INDEX, "index"), (OTHER_INDEX, "index"),
                )
            ])
            conn.execute(pg_insert(trading_calendar).on_conflict_do_nothing(), [
                {"date": day, "is_open": is_open}
                for day, is_open in (
                    (OLDER, True), (PREVIOUS, True), (DAY, True), (WEEKEND, False),
                    (WEEKEND + dt.timedelta(days=1), False), (HOLIDAY, False),
                )
            ])
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=WATCH))
            fixture_engine = FixtureEngine(conn)
            app.dependency_overrides[deps.get_engine] = lambda: fixture_engine
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
            app.dependency_overrides[aggregates.terminal_connection] = lambda: conn
            state = World(conn, owner, licence, at(DAY, "10:00"), app, settings)

            class FrozenDateTime(dt.datetime):
                @classmethod
                def now(cls, tz: dt.tzinfo | None = None) -> Self:
                    local = cls.fromisoformat(state.now.isoformat())
                    return local.replace(tzinfo=None) if tz is None else local.astimezone(tz)

            for module in (quotes_read, aggregates, notifications):
                monkeypatch.setattr(
                    module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FrozenDateTime}))
                )
            try:
                yield state
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def quote_view(world: World, path: str) -> dict[str, Any]:
    extra_fields: set[str] = set()
    if path == "/quotes":
        body = world.get(path, codes=WATCH)
        assert set(body) == {"items"}
        (item,) = body["items"]
        assert item.keys() >= QUOTE_FIELDS
        extra_fields = item.keys() - QUOTE_FIELDS
        quote, status, data_as_of = item, item["data_status"], item["data_as_of"]
    else:
        body = world.get(path, scope="watchlist")
        assert set(body) == TERMINAL_FIELDS
        assert body["stale_threshold_s"] == 30
        (row,) = body["rows"]
        assert set(row) == TERMINAL_ROW_FIELDS
        assert instant(body["data_as_of"]) == instant(row["data_as_of"])
        quote, status, data_as_of = row["quote"], row["data_status"], row["data_as_of"]
        if quote is not None:
            fields = {"price", "change_pct", "amount", "t"}
            assert fields <= quote.keys()
            extra_fields = quote.keys() - fields
    view = {
        "price": Decimal(quote["price"]) if quote and quote["price"] is not None else None,
        "t": instant(quote["t"]) if quote else None,
        "data_as_of": instant(data_as_of),
        "status": status,
    }
    if extra_fields:
        view["extra_fields"] = sorted(extra_fields)
    return view


def check_quotes(
    world: World, path: str,
    samples: list[tuple[dt.datetime, int | None, dt.datetime | None, str]],
) -> None:
    actual, expected = [], []
    for query, price, stamp, status in samples:
        world.now = query
        actual.append(quote_view(world, path))
        expected.append({"price": price, "t": stamp, "data_as_of": stamp, "status": status})
    assert actual == expected


def closing_bell(world: World, path: str) -> None:
    stamp = at(DAY, "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.daily(WATCH, DAY, at(DAY, "17:10"), 21)
    check_quotes(world, path, [
        (at(DAY, "14:59:59"), 14, stamp, "fresh"),
        (at(DAY, "15:00"), 14, stamp, "fresh"),
        (at(DAY, "15:00:31"), 14, stamp, "fresh"),
    ])


def finality(world: World, path: str) -> None:
    stamp = at(DAY, "14:55")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.daily(WATCH, DAY, at(DAY, "17:10"), 21)
    check_quotes(world, path, [
        (at(DAY, "17:09:59"), 14, stamp, "stale"),
        (at(DAY, "17:10"), 21, at(DAY, "15:00"), "fresh"),
        (at(DAY, "17:10:01"), 21, at(DAY, "15:00"), "fresh"),
    ])


def lunch(world: World, path: str) -> None:
    stamp = at(DAY, "11:29:30")
    world.snapshot(WATCH, stamp, stamp, 14)
    check_quotes(world, path, [
        (at(DAY, "11:30"), 14, stamp, "fresh"),
        (at(DAY, "12:00"), 14, stamp, "fresh"),
        (at(DAY, "12:59:59"), 14, stamp, "fresh"),
        (at(DAY, "13:00"), 14, stamp, "stale"),
    ])


def closed(world: World, path: str) -> None:
    stamp = at(DAY, "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    # 即使过了 17:10，早于收盘的这行也不能升格为正式收盘。
    world.daily(WATCH, DAY, at(DAY, "14:59:59"), 90)
    check_quotes(world, path, [
        (at(DAY, "21:00"), 14, stamp, "fresh"),
        (at(WEEKEND, "10:00"), 14, stamp, "fresh"),
        (at(HOLIDAY, "10:00"), 14, stamp, "fresh"),
    ])


def future(world: World, path: str) -> None:
    stamp = dt.datetime.fromisoformat("2041-06-07T01:59:50Z")
    world.snapshot(WATCH, stamp, stamp, 11, revision=2)
    # 后到的旧时点、同一时点的较低修订都不能盖过最新可见整行。
    world.snapshot(WATCH, at(DAY, "09:59:45"), at(DAY, "09:59:59"), 90)
    world.snapshot(WATCH, at(DAY, "09:59:50"), at(DAY, "09:59:59"), 91, revision=1)
    world.snapshot(WATCH, at(DAY, "09:59:55"), at(DAY, "10:00:01"), 12)
    world.snapshot(WATCH, at(DAY, "10:00:03"), at(DAY, "09:59:59"), 92)
    check_quotes(world, path, [
        (at(DAY, "10:00"), 11, stamp, "fresh"),
        (at(DAY, "10:00:01"), 12, at(DAY, "09:59:55"), "fresh"),
    ])


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_quotes_1500(world: World) -> None:
    closing_bell(world, "/quotes")


def test_rt03_quotes_1710(world: World) -> None:
    finality(world, "/quotes")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_quotes_lunch(world: World) -> None:
    lunch(world, "/quotes")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_quotes_closed(world: World) -> None:
    closed(world, "/quotes")


def test_rt03_quotes_future(world: World) -> None:
    future(world, "/quotes")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_terminal_1500(world: World) -> None:
    closing_bell(world, "/terminal")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-02")
def test_rt03_terminal_1710(world: World) -> None:
    finality(world, "/terminal")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_terminal_lunch(world: World) -> None:
    lunch(world, "/terminal")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_terminal_closed(world: World) -> None:
    closed(world, "/terminal")


def test_rt03_terminal_future(world: World) -> None:
    future(world, "/terminal")


def test_rt03_terminal_query_clock_stays_fixed_during_read(world: World) -> None:
    stamp = at(DAY, "09:59:45")
    world.snapshot(WATCH, stamp, stamp, 11)
    world.snapshot(WATCH, at(DAY, "09:59:55"), at(DAY, "10:00:01"), 12)

    def advance_after_calendar_select(
        _conn: Connection, _cursor: object, _statement: str, _parameters: object,
        context: ExecutionContext, _executemany: bool,
    ) -> None:
        statement = context.compiled.statement if context.compiled is not None else None
        if isinstance(statement, Select) and trading_calendar in statement.get_final_froms():
            world.now = at(DAY, "10:00:01")

    event.listen(world.conn, "after_cursor_execute", advance_after_calendar_select)
    try:
        first = quote_view(world, "/terminal")
    finally:
        event.remove(world.conn, "after_cursor_execute", advance_after_calendar_select)
    assert world.now == at(DAY, "10:00:01")
    second = quote_view(world, "/terminal")
    actual = [(item["price"], item["t"]) for item in (first, second)]
    expected = [(11, stamp), (12, at(DAY, "09:59:55"))]
    assert actual == expected


def overview_view(
    world: World, *, query: dt.datetime, session: str, mode: str, observed_day: dt.date,
    price: int, stamp: dt.datetime,
) -> dict[str, Any]:
    world.now = query
    body = world.get("/market/overview")
    assert OVERVIEW_FIELDS <= body.keys() <= OVERVIEW_FIELDS | {"intraday_observation"}
    cards = {card["security_code"]: card for card in body["indices"]}
    assert set(cards[INDEX]) == {"security_code", "name", "price", "change_pct", "amount", "t"}
    basis = body["basis"] or {}
    actual = {
        "session": body["session"], "mode": basis.get("mode"),
        "observed_date": basis.get("observed_date"), "trade_date": body["trade_date"],
        "price": Decimal(cards[INDEX]["price"]) if cards[INDEX]["price"] is not None else None,
        "t": instant(cards[INDEX]["t"]), "data_as_of": instant(body["data_as_of"]),
        "other_index_price": cards[OTHER_INDEX]["price"],
    }
    expected = {
        "session": session, "mode": mode,
        "observed_date": observed_day.isoformat(), "trade_date": DAY.isoformat(),
        "price": price, "t": stamp, "data_as_of": stamp, "other_index_price": None,
    }
    assert actual == expected
    return body


def overview_batch(world: World, stamp: dt.datetime, price: int) -> uuid.UUID:
    batch = uuid.uuid4()
    for code in (WATCH, INDEX):
        world.snapshot(code, stamp, stamp, price, batch=batch)
    return batch


def overview_daily(world: World, day: dt.date, fetch: dt.datetime, price: int) -> None:
    for code in (WATCH, INDEX):
        world.daily(code, day, fetch, price)


def test_rt03_overview_1500(world: World) -> None:
    stamp = at(DAY, "14:59:45")
    overview_batch(world, stamp, 14)
    overview_daily(world, DAY, at(DAY, "17:10"), 21)
    for seconds in ("15:00", "15:00:31"):
        overview_view(world, query=at(DAY, seconds), session="closed", mode="intraday",
                      observed_day=DAY, price=14, stamp=stamp)


def test_rt03_overview_1710(world: World) -> None:
    stamp = at(DAY, "14:55")
    overview_batch(world, stamp, 14)
    overview_daily(world, DAY, at(DAY, "17:10"), 21)
    # 上一日的指数缺口行及当日的未来日线均不得补进终值批。
    world.daily(OTHER_INDEX, PREVIOUS, at(PREVIOUS, "17:10"), 88)
    world.daily(OTHER_INDEX, DAY, at(DAY, "17:10:02"), 89)
    overview_view(world, query=at(DAY, "17:09:59"), session="closed", mode="intraday",
                  observed_day=DAY, price=14, stamp=stamp)
    for boundary in ("17:10", "17:10:01"):
        overview_view(world, query=at(DAY, boundary), session="closed", mode="close",
                      observed_day=DAY, price=21, stamp=at(DAY, "15:00"))


def test_rt03_overview_lunch(world: World) -> None:
    stamp = at(DAY, "11:29:30")
    overview_batch(world, stamp, 14)
    for boundary in ("11:30", "12:00", "12:59:59"):
        body = overview_view(world, query=at(DAY, boundary), session="lunch_break",
                             mode="intraday", observed_day=DAY, price=14, stamp=stamp)
        assert body["data_status"] in {"stale", "partial"}


def test_rt03_overview_closed(world: World) -> None:
    overview_daily(world, DAY, at(DAY, "17:10"), 21)
    world.daily(OTHER_INDEX, PREVIOUS, at(PREVIOUS, "17:10"), 88)
    world.daily(SECOND, DAY, at(DAY, "14:59:59"), 90)
    for query, session in (
        (at(DAY, "21:00"), "closed"),
        (at(WEEKEND, "10:00"), "non_trading_day"),
        (at(HOLIDAY, "10:00"), "non_trading_day"),
    ):
        body = overview_view(world, query=query, session=session, mode="close",
                             observed_day=DAY, price=21, stamp=at(DAY, "15:00"))
        assert body["basis"]["observed"] == 1
        if session == "non_trading_day":
            assert body["data_status"] in {"stale", "partial"}


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 #836（未验证映射）")
def test_rt03_overview_future(world: World) -> None:
    """#836 所涉旧式批次：范围外的未来行同样推迟整批可见性。"""
    old = dt.datetime.fromisoformat("2041-06-07T01:59:40Z")
    new = at(DAY, "09:59:55")
    overview_batch(world, old, 11)
    newest = overview_batch(world, new, 12)
    world.snapshot(OUTSIDE, new, at(DAY, "10:00:01"), 90, batch=newest)
    # 独立的入池反例在新批之后才可见，防止部分选批。
    even_newer = overview_batch(world, at(DAY, "09:59:57"), 13)
    world.snapshot(OTHER_INDEX, at(DAY, "09:59:58"), at(DAY, "10:00:02"), 91,
                   batch=even_newer)
    actual = []
    for boundary in ("10:00", "10:00:01"):
        world.now = at(DAY, boundary)
        body = world.get("/market/overview")
        cards = {card["security_code"]: card for card in body["indices"]}
        actual.append((
            Decimal(cards[INDEX]["price"]), instant(body["data_as_of"]),
            cards[OTHER_INDEX]["price"],
        ))
    expected = [(Decimal(11), old, None), (Decimal(12), new, None)]
    assert actual == expected


@dataclass
class Stream:
    world: World
    redis: redis.Redis
    session_id: str

    def events(self, after_connect: Callable[[], None] = lambda: None) -> list[dict[str, Any]]:
        return [
            data for kind, data in read_stream(
                self.world.app, self.session_id, after_connect=after_connect,
            ) if kind == "quote"
        ]

    def batch(self, batch: uuid.UUID, codes: tuple[str, ...] = (WATCH, SECOND)) -> None:
        world = self.world
        # 共享连接内同步调用真实发布器，让它读取本例未提交的虚构批次。
        realtime_publish.publish_committed_batch(
            cast(Engine, FixtureEngine(world.conn)), world.settings, owner=world.owner,
            batch_id=batch, codes=codes, clock=lambda: world.now,
        )


def allowed_redis_url(raw: str, *, ci: bool) -> bool:
    # 拒绝空 query/fragment 分隔符。redis-py 会优先使用 query 中的 db。
    if "?" in raw or "#" in raw or any(ord(char) <= 32 for char in raw):
        return False
    try:
        address = urlsplit(raw)
        return (
            address.scheme == "redis"
            and address.hostname in {"127.0.0.1", "localhost"}
            and address.username is None
            and address.password is None
            and address.path == "/0"
            and address.port is not None
            and 0 < address.port <= 65535
            and (ci or address.port == 56379)
        )
    except ValueError:
        return False


def test_rt03_redis_url_boundaries() -> None:
    prefix = "redis" + "://"
    endpoint = "127.0.0.1:56379/0"
    local = prefix + endpoint
    dynamic = prefix + "localhost:49152/0"
    for ci in (False, True):
        assert allowed_redis_url(local, ci=ci)
        assert allowed_redis_url(dynamic, ci=ci) is ci
        for bad in (
            "", local + "?db=2", local + "#frag", local + "?", local + "#",
            prefix + "user@" + endpoint, prefix + ":dummy@" + endpoint,
            prefix + "@" + endpoint, local[:-1] + "2", local.replace("redis", "http"),
            prefix + "example.invalid:56379/0", prefix + "localhost/0",
            prefix + "localhost:x/0", prefix + "localhost:65536/0",
        ):
            assert not allowed_redis_url(bad, ci=ci)


@pytest.fixture
def stream(
    world: World, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
) -> Iterator[Stream]:
    ci = os.environ.get("GITHUB_ACTIONS") == "true"
    raw = os.environ.get("AIA_TEST_REDIS_URL")
    if ci and raw is None:
        raw = request.getfixturevalue("redis_url")
    if not raw or not allowed_redis_url(raw, ci=ci):
        pytest.fail("RT-03 需要指定的隔离 Redis 测试端点")
    world.settings = world.settings.model_copy(update={"redis_url": raw})
    world.conn.execute(insert(watchlist_items).values(
        user_id=world.owner, security_code=SECOND,
    ))
    # 通知调度队列属于整个 Redis 测试库。本例只读取己方 quote 流。
    monkeypatch.setattr(notifications, "flush", lambda *_args: 0)
    with redis.Redis.from_url(raw, socket_timeout=2, socket_connect_timeout=2) as client:
        assert client.ping()
        store = SessionStore(client, idle_ttl_s=60, absolute_ttl_s=120)
        sid, session = store.create(str(world.owner))
        world.app.dependency_overrides[deps.get_redis] = lambda: client
        world.app.dependency_overrides[deps.get_session_store] = lambda: store
        try:
            yield Stream(world, client, sid)
        finally:
            store.delete(session)
            keys = list(client.scan_iter(match=f"p2n06:sse:{world.owner}:*"))
            if keys:
                client.delete(*keys)


def check_frame(
    frames: list[dict[str, Any]], expected: dict[str, tuple[int, dt.datetime]],
) -> None:
    # 未验证（待 ADJ-03）：此处逐键验现行 §8 的 quote 帧形状。
    (frame,) = frames
    assert set(frame) == {"items", "data_as_of"}
    actual = {}
    for item in frame["items"]:
        assert set(item) == SSE_FIELDS
        assert item["security_code"] not in actual
        actual[item["security_code"]] = (Decimal(item["price"]), instant(item["t"]))
    assert actual == {code: (Decimal(price), stamp) for code, (price, stamp) in expected.items()}
    assert instant(frame["data_as_of"]) == min(stamp for _, stamp in expected.values())


def test_rt03_stream_1500(stream: Stream) -> None:
    world = stream.world
    world.now = at(DAY, "15:00")
    batch = uuid.uuid4()
    visible = at(DAY, "14:59:45")
    world.snapshot(WATCH, visible, world.now, 14, batch=batch)
    world.snapshot(SECOND, at(DAY, "15:00:01"), world.now, 90, batch=batch)
    check_frame(stream.events(lambda: stream.batch(batch)), {WATCH: (14, visible)})


def check_explicit_quote(stream: Stream, price: int, stamp: dt.datetime) -> None:
    """未验证（待 ADJ-03）：只验立即重复，精确去重时长待定。"""
    world = stream.world
    result = quotes_read.read_quotes(world.conn, world.owner, (WATCH,), as_of=world.now)
    outcomes: list[bool] = []

    def publish() -> None:
        created = realtime_publish.publish_quote(stream.redis, world.owner, result, world.now)
        outcomes.append(created)

    check_frame(stream.events(publish), {WATCH: (price, stamp)})
    assert stream.events(publish) == []
    assert outcomes == [True, False]


def test_rt03_stream_1710(stream: Stream) -> None:
    """R1：门槛两侧无自动 quote，由 REST 读取当时可见的正式终值。"""
    world = stream.world
    stamp = at(DAY, "14:55")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.daily(WATCH, DAY, at(DAY, "17:10"), 21)
    for boundary, price, tick in (
        ("17:09:59", 14, stamp), ("17:10", 21, at(DAY, "15:00")),
    ):
        world.now = at(DAY, boundary)
        assert len(stream.events()) == 0
        item = quote_view(world, "/quotes")
        assert (item["price"], item["t"], item["data_as_of"]) == (price, tick, tick)
        check_explicit_quote(stream, price, tick)


def test_rt03_stream_daily_bars_status(stream: Stream) -> None:
    """R1：只验日线收盘发布入口的状态通知。具体字段未验证（待 ADJ-03）。"""
    world = stream.world
    world.now = at(DAY, "17:10")
    world.daily(WATCH, DAY, world.now, 21)
    run = world.conn.execute(insert(pipeline_runs).values(
        kind="daily_batch", run_date=DAY, status="partial",
        stats={"inserted": 1, "fetched_at": world.now.isoformat()},
    ).returning(pipeline_runs.c.id)).scalar_one()
    item = world.conn.execute(select(
        literal(run).label("pipeline_run_id"), literal(uuid.uuid4()).label("id"),
        literal(world.owner).label("user_id"), literal(DAY).label("trade_date"),
    )).mappings().one()

    def finish_daily_batch() -> None:
        daily_bars_consumer._publish_routine_close(
            cast(Engine, FixtureEngine(world.conn)), stream.redis, item, world.now,
        )

    events = read_stream(world.app, stream.session_id, after_connect=finish_daily_batch)
    assert not any(kind == "quote" for kind, _ in events)
    assert any(kind == "data_status" and data == {
        "dataset": "daily_bars", "data_status": "partial", "data_as_of": world.now.isoformat(),
    } for kind, data in events)


def test_rt03_stream_lunch(stream: Stream) -> None:
    world = stream.world
    world.now = at(DAY, "12:00")
    batch = uuid.uuid4()
    oldest, latest = at(DAY, "11:20"), at(DAY, "11:29:45")
    world.snapshot(WATCH, latest, latest, 14, batch=batch)
    world.snapshot(SECOND, oldest, oldest, 11, batch=batch)
    check_frame(stream.events(lambda: stream.batch(batch)), {
        WATCH: (14, latest), SECOND: (11, oldest),
    })


def test_rt03_stream_closed(stream: Stream) -> None:
    """R2：四个闭市时段各自验无自动帧、首发成功、紧接着的重复被去重。"""
    world = stream.world
    for query, stamp, price in (
        (at(DAY, "12:00"), at(DAY, "11:29:30"), 11),
        (at(DAY, "21:00"), at(DAY, "14:59:45"), 14),
        (at(WEEKEND, "10:00"), at(DAY, "14:59:46"), 15),
        (at(HOLIDAY, "10:00"), at(DAY, "14:59:47"), 16),
    ):
        # 每段给出不同的虚构历史行情，避免前一段的内容认领吞掉本段首发。
        world.now = query
        world.snapshot(WATCH, stamp, stamp, price)
        assert len(stream.events()) == 0
        check_explicit_quote(stream, price, stamp)


def test_rt03_stream_future(stream: Stream) -> None:
    world = stream.world
    world.now = at(DAY, "10:00")
    batch = uuid.uuid4()
    stamp = at(DAY, "09:59:45")
    world.snapshot(WATCH, stamp, world.now, 14, batch=batch)
    world.snapshot(SECOND, stamp, at(DAY, "10:00:01"), 90, batch=batch)
    check_frame(stream.events(lambda: stream.batch(batch)), {WATCH: (14, stamp)})
    world.now = at(DAY, "10:00:01")
    check_frame(stream.events(lambda: stream.batch(batch)), {
        WATCH: (14, stamp), SECOND: (90, stamp),
    })


@pytest.fixture
def close_engine(world: World, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """会话级临时表容许采集器真实 COMMIT；断开物理连接即全部清理。"""
    engine = create_engine(
        world.conn.engine.url, pool_size=1, max_overflow=0, pool_timeout=2,
        execution_options={
            "schema_translate_map": dict.fromkeys(("market", "ops", "app"), "pg_temp"),
        },
    )
    try:
        with engine.begin() as conn:
            for relation in (
                "app.accounts", "app.users", "app.watchlist_items", "app.user_data_licence_status",
                "app.user_data_licence_holds", "market.securities", "market.trading_calendar",
                "market.security_listing_status_history", "market.quotes_snapshot",
                "ops.ingest_request_log",
            ):
                name = relation.split(".")[1]
                conn.exec_driver_sql(f"CREATE TEMP TABLE {name} (LIKE {relation} INCLUDING ALL)")
            conn.execute(insert(users).values(id=world.owner, username="rt03_observer",
                         password_hash="unused", role="user", status="approved"))  # noqa: S106
            conn.exec_driver_sql(
                "INSERT INTO pg_temp.user_data_licence_status (id, user_id, status)"
                " VALUES (%s, %s, 'active')", (world.licence, world.owner),
            )
            conn.execute(insert(securities).values(code=WATCH, type="stock", name="虚构",
                         exchange="SH", listing_status="listed"))
            conn.execute(insert(watchlist_items).values(user_id=world.owner, security_code=WATCH))
            conn.execute(insert(trading_calendar), [
                {"date": day, "is_open": True} for day in (PREVIOUS, DAY)
            ])
            proof = at(OLDER, "15:05")
            conn.execute(insert(ingest_request_log).values(
                licence_id=world.licence, requester="market.close", priority="P0",
                endpoint_key=realtime_close.SOURCE_KEY, requested_at=proof, finished_at=proof,
                status="done", http_status=200,
            ))
        # 许可状态是轻量 SQL 视图引用，须显式指向本会话的虚构元数据。
        view = user_data_licence_status
        monkeypatch.setattr(daily_snapshot, "licence_status", table(
            view.name, *(column(c.name, c.type) for c in view.c), schema="pg_temp",
        ))
        yield engine
    finally:
        engine.dispose()


def test_rt03_stream_close_observation(
    stream: Stream, close_engine: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """未验证（待 ADJ-03）：[15:05, 17:00) 的归属、帧集合和 quotes/stale 是否必发。"""
    world = stream.world
    settings = world.settings.model_copy(update={"realtime_quotes_source": "mairui"})
    fetch = Mock()
    monkeypatch.setattr(realtime_close, "verification_is_offline", lambda: False)
    monkeypatch.setattr(realtime_collect, "_fetch_with_egress", fetch)
    monkeypatch.setattr(realtime_collect, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(realtime_collect, "HALT", tmp_path / "HALT")
    # 两个反例都先于任何成功回执，避免当日批次去重掩盖窗口误放。
    for day, boundary, allowed in (
        (PREVIOUS, "15:04:59", False), (PREVIOUS, "17:00", False),
        (PREVIOUS, "15:05", True), (DAY, "16:59:59", True),
    ):
        world.now = at(day, boundary)
        stamp = at(day, "15:00")
        fetch.reset_mock()
        fetch.return_value = (200, [
            {"dm": WATCH, "p": "14", "t": stamp.isoformat()},
            {"dm": "999992.WRONG", "p": "90", "t": stamp.isoformat()},
        ])

        def collect(expected_count: int = int(allowed)) -> None:
            result = realtime_close.request_market(
                settings, close_engine, world.owner, clock=lambda: world.now,
                secret_loader=Mock(side_effect=AssertionError("不得读取凭证")),
            )
            assert result["written"] == expected_count, (world.now, result, fetch.call_count)

        events = read_stream(world.app, stream.session_id, after_connect=collect)
        frames = [data for kind, data in events if kind == "quote"]
        with close_engine.connect() as conn:
            q, log = quotes_snapshot.c, ingest_request_log.c
            saved = conn.execute(select(q.ts, log.status).join_from(
                quotes_snapshot, ingest_request_log, q.batch_id == log.id,
            ).where(q.source_licence_id == world.licence, q.fetched_at == world.now)).all()
        if allowed:
            fetch.assert_called_once()
            assert saved == [(stamp, "done")]
            check_frame(frames, {WATCH: (14, stamp)})
            for kind, data in events:
                if kind == "data_status" and data.get("dataset") == "quotes":
                    assert data["data_status"] == "stale"
                    assert instant(data["data_as_of"]) == stamp
        else:
            fetch.assert_not_called()
            assert frames == []
            assert saved == []


def test_rt03_stream_empty_subscription(stream: Stream) -> None:
    world = stream.world
    batch = uuid.uuid4()
    world.snapshot(WATCH, world.now, world.now, 14, batch=batch)
    assert stream.events(lambda: stream.batch(batch, codes=())) == []
    frames = stream.events(lambda: stream.batch(batch, codes=(WATCH,)))
    check_frame(frames, {WATCH: (14, world.now)})


def test_rt03_stream_historical_offsets(stream: Stream) -> None:
    """重放缓冲区的历史帧保留原偏移，无须经新帧生成器再编码。"""
    world = stream.world
    anchor = transport.publish(stream.redis, world.owner, "data_status", {
        "dataset": "quotes", "data_status": "stale", "data_as_of": world.now.isoformat(),
    }, world.now)
    oldest = "2041-06-07T01:59:50Z"
    payload = {"data_as_of": oldest, "items": [
        {"security_code": code, "name": code, "price": "14", "amount": "200",
         "change_pct": "1", "t": stamp}
        for code, stamp in ((WATCH, oldest), (SECOND, "2041-06-07T09:59:50+08:00"))
    ]}
    assert transport.publish(stream.redis, world.owner, "quote", payload, world.now)
    events = read_stream(world.app, stream.session_id, last_event_id=anchor)
    assert [data for kind, data in events if kind == "quote"] == [payload]


def test_rt03_stream_concurrent_duplicate_publishes_once(stream: Stream) -> None:
    world = stream.world
    stamp = at(DAY, "09:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    result = quotes_read.read_quotes(world.conn, world.owner, (WATCH,), as_of=world.now)
    # 未验证（待 ADJ-03）：精确窗口时长待定，此处两次发布同时发生。
    barrier = Barrier(2)
    results: list[bool] = []

    def publish() -> bool:
        barrier.wait(timeout=30)
        return realtime_publish.publish_quote(stream.redis, world.owner, result, world.now)

    def race() -> None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(publish), pool.submit(publish)
            results.extend([first.result(), second.result()])

    check_frame(stream.events(race), {WATCH: (14, stamp)})
    assert sorted(results) == [False, True]


def test_rt03_quotes_empty_and_malformed_codes(world: World) -> None:
    with TestClient(world.app) as client:
        malformed = [
            client.get("/quotes").status_code,
            client.get("/quotes", params={"codes": ""}).status_code,
            client.get("/quotes", params={"codes": "999991.WRONG"}).status_code,
            client.get("/quotes", params={"codes": f"{WATCH},999992.WRONG"}).status_code,
        ]
    (item,) = world.get("/quotes", codes=WATCH)["items"]
    for field in ("price", "change_pct", "volume", "amount", "t", "data_as_of"):
        assert item[field] is None
    empty = quote_view(world, "/quotes")
    expected = {"price": None, "t": None, "data_as_of": None, "status": "unavailable"}
    assert malformed == [400, 400, 400, 400]
    assert empty == expected


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_quotes_empty_cache_uses_not_yet_published_gap(world: World) -> None:
    """L-046 / T-B170：§1.1 将目标 reason 与已知主线缺口分别记录。"""
    (item,) = world.get("/quotes", codes=WATCH)["items"]
    actual = [(gap["key"], gap["reason"]) for gap in item["gaps"]]
    expected = [("quotes", "not_yet_published")]
    assert actual == expected


def test_rt03_terminal_empty_and_conditional_get(world: World) -> None:
    with TestClient(world.app) as client:
        first = client.get("/terminal", params={"scope": "holdings"})
        second = client.get("/terminal", params={"scope": "holdings"},
                            headers={"If-None-Match": first.headers["ETag"]})
    body = first.json()
    actual = (first.status_code, body["rows"], body["data_as_of"], second.status_code)
    assert actual == (200, [], None, 304)


def test_rt03_overview_empty(world: World) -> None:
    body = world.get("/market/overview")
    actual = {key: body[key] for key in ("basis", "breadth", "turnover_total", "data_as_of")}
    expected = dict.fromkeys(actual)
    assert (body["data_status"], actual) == ("unavailable", expected)


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-09（未验证映射）")
def test_rt03_stream_malformed_missing_naive_and_mixed_offsets(stream: Stream) -> None:
    world = stream.world
    stamps = (
        (WATCH, "2041-06-07T09:59:55+08:00", 14),
        (SECOND, "2041-06-07T01:59:50Z", 11),
        (OUTSIDE, "2041-06-07T09:59:49", 90),
        (INDEX, "malformed", 91),
        (OTHER_INDEX, None, 92),
        (INDEX, "2041-06-07T09:59:50+08:00", 12),
    )
    rows = [SimpleNamespace(
        security_code=code, name=f"虚构 {code}", t=stamp, price=price, change_pct=1, amount=20,
    ) for code, stamp, price in stamps]

    # 较晚的 Z 字符串按字面排序在前；按瞬时排序应取 +08:00 的前一秒。
    earlier = SimpleNamespace(**(vars(rows[0]) | {"t": "2041-06-07T09:59:49+08:00"}))
    projected = realtime_publish.build_quote_data(SimpleNamespace(items=[rows[1], earlier]))
    assert projected is not None
    assert instant(projected["data_as_of"]) == at(DAY, "09:59:49")

    def publish() -> None:
        for empty in ([], rows[2:5]):
            assert not realtime_publish.publish_quote(
                stream.redis, world.owner, SimpleNamespace(items=empty), world.now,
            )
        assert realtime_publish.publish_quote(
            stream.redis, world.owner, SimpleNamespace(items=rows), world.now,
        )

    frames = stream.events(publish)
    check_frame(frames, {
        WATCH: (14, at(DAY, "09:59:55")), SECOND: (11, at(DAY, "09:59:50")),
        INDEX: (12, at(DAY, "09:59:50")),
    })
    actual = {(item["security_code"], item["t"]) for item in frames[0]["items"]}
    expected = {(WATCH, "2041-06-07T09:59:55+08:00"), (SECOND, "2041-06-07T09:59:50+08:00")}
    expected.add((INDEX, "2041-06-07T09:59:50+08:00"))
    assert (actual, frames[0]["data_as_of"]) == (expected, "2041-06-07T09:59:50+08:00")


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-ADJ-01")
def test_rt03_daily_change_pct_rounds(world: World) -> None:
    world.now = at(DAY, "17:10")
    world.daily(WATCH, DAY, world.now, 4, pre_close=3)
    (item,) = world.get("/quotes", codes=WATCH)["items"]
    (row,) = world.get("/terminal", scope="watchlist")["rows"]
    actual = (item["change_pct"], row["quote"]["change_pct"])
    expected = ("33.3333", "33.3333")
    assert actual == expected


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-08（未验证映射）")
def test_rt03_terminal_timestamps_use_beijing_offset(world: World) -> None:
    world.snapshot(WATCH, at(DAY, "09:59:45"), world.now, 14)
    body = world.get("/terminal", scope="watchlist")
    actual = (body["server_time"], body["data_as_of"], body["rows"][0]["quote"]["t"])
    stamp = at(DAY, "09:59:45").isoformat()
    expected = (world.now.isoformat(), stamp, stamp)
    assert actual == expected


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03 并入 TZ-07（未验证映射）")
def test_rt03_overview_timestamps_use_beijing_offset(world: World) -> None:
    stamp = at(DAY, "09:59:45")
    overview_batch(world, stamp, 14)
    body = world.get("/market/overview")
    card = next(row for row in body["indices"] if row["security_code"] == INDEX)
    actual = (card["t"], body["data_as_of"])
    expected = (stamp.isoformat(), stamp.isoformat())
    assert actual == expected
