"""ADJ-01 行情契约，真实 HTTP 与共享测试 PG 中仅回滚的虚构夹具。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from inspect import unwrap
from ipaddress import ip_address
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Select, create_engine, event, func, insert, select, update
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import ExecutionContext, make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.common.errors import install_exception_handlers
from app.config import Settings, get_settings
from app.config_files import BusinessConfig
from app.db.tables.licences import user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata import daily_snapshot, quotes_read
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from tests.backend.unit import test_slice1_dailyuse
from tests.backend.unit.test_slice1_dailyuse import FixtureEngine, at

business_config = test_slice1_dailyuse.business_config

DAY = dt.date(2041, 6, 7)  # 虚构日历中的周五。
PREVIOUS = DAY - dt.timedelta(days=1)
WEEKEND = DAY + dt.timedelta(days=1)
HOLIDAY = DAY + dt.timedelta(days=3)
WATCH, ETF = "999991.SH", "999995.SH"
NULL_QUOTE_FIELDS = ("price", "change_pct", "volume", "amount", "t", "data_as_of")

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

    def snapshot(
        self, code: str, ts: dt.datetime, fetched_at: dt.datetime, price: int | None,
        *, revision: int = 0, volume: int = 20, amount: int = 200,
    ) -> None:
        self.conn.execute(insert(quotes_snapshot).values(
            code=code, ts=ts, fetched_at=fetched_at, price=price, pct_change=1,
            amount=amount, volume=volume, is_suspended=False, source="mairui",
            source_licence_id=self.licence, batch_id=uuid.uuid4(),
            revision=revision,
        ))

    def daily(
        self, code: str, day: dt.date, fetched_at: dt.datetime, price: int | str | None,
        *, pre_close: int | str | None = 10, suspended: bool = False,
    ) -> None:
        close = None if price is None else Decimal(price)
        stats = upsert_daily_bars(
            self.conn,
            DailyBarsResult(bars=[DailyBar(
                code=code, trade_date=day, adj_type="none",
                open=close, high=close, low=close, close=close,
                pre_close=None if pre_close is None else Decimal(pre_close),
                volume=Decimal(0 if suspended else 20), amount=Decimal(0 if suspended else 200),
                is_suspended=suspended,
            )]),
            source="mairui", licence_id=self.licence, fetched_at=fetched_at,
        )
        assert stats.inserted == 1, stats

    def get(self, path: str, **params: str) -> dict[str, Any]:
        with TestClient(self.app) as client:
            response = client.get(path, params=params)
        assert response.status_code == 200, (path, response.status_code, response.text)
        return cast(dict[str, Any], response.json())

    def quote(self, code: str = WATCH) -> dict[str, Any]:
        (item,) = self.get("/quotes", codes=code)["items"]
        assert item["security_code"] == code
        return cast(dict[str, Any], item)

    def ingest_count(self) -> int:
        return self.conn.execute(
            select(func.count()).select_from(ingest_request_log).where(
                ingest_request_log.c.licence_id == self.licence
            )
        ).scalar_one()


@pytest.fixture
def world(business_config: BusinessConfig, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL")
    try:
        url = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    assert url.get_backend_name() in {"postgres", "postgresql"}
    host = (url.host or "").lower()
    try:
        loopback = host == "localhost" or ip_address(host).is_loopback
    except ValueError:
        loopback = False
    assert loopback, "ADJ-01 需要回环测试库"
    assert not url.query, "测试库 DSN 不允许查询参数"
    assert url.database, "测试库 DSN 必须指定库名"
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"), connect_args={"connect_timeout": 3}
    )
    owner, licence = uuid.uuid4(), uuid.uuid4()
    settings = Settings.model_construct(business=business_config)
    app = FastAPI()
    install_exception_handlers(app)
    for router in (quotes.router, aggregates.router):
        app.include_router(router)

    try:
        try:
            connection = engine.connect()
        except OperationalError:
            message = "无法连接 AIA_TEST_DATABASE_URL 指定的测试库"
            if os.environ.get("GITHUB_ACTIONS") == "true":
                pytest.fail(message, pytrace=False)
            pytest.skip(message)
        with connection as conn, conn.begin() as transaction:
            # 共享测试库中的虚构夹具。整笔回滚，已有证券/日历行不覆盖。
            conn.execute(insert(users).values(
                id=owner, username=f"rt03_{owner.hex[:16]}", password_hash="unused",  # noqa: S106 - 虚构占位值
                role="user", status="approved",
            ))
            conn.execute(insert(user_data_licences).values(
                id=licence, user_id=owner, status="active", ciphertext=b"\x00",
                licence_hmac=uuid.uuid4().bytes, seal_key_version=1, tier="annual",
            ))
            conn.execute(pg_insert(securities).values(
                code=WATCH, type="stock", name=f"虚构 {WATCH}", exchange="SH",
                listing_status="listed",
            ).on_conflict_do_nothing())
            conn.execute(pg_insert(trading_calendar).on_conflict_do_nothing(), [
                {"date": day, "is_open": is_open}
                for day, is_open in (
                    (PREVIOUS, True), (DAY, True), (WEEKEND, False),
                    (WEEKEND + dt.timedelta(days=1), False), (HOLIDAY, False),
                )
            ])
            conn.execute(insert(watchlist_items).values(user_id=owner, security_code=WATCH))
            conn.execute(insert(user_realtime_prefs).values(user_id=owner, focus_codes=[WATCH]))
            fixture_engine = FixtureEngine(conn)
            app.dependency_overrides[deps.get_engine] = lambda: fixture_engine
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
            app.dependency_overrides[aggregates.terminal_connection] = lambda: conn
            state = World(conn, owner, licence, at(DAY, "10:00"), app)

            class FrozenDateTime(dt.datetime):
                @classmethod
                def now(cls, tz: dt.tzinfo | None = None) -> FrozenDateTime:
                    if tz is None:
                        return cls.combine(state.now.date(), state.now.time())
                    stamp = state.now.astimezone(tz)
                    return cls.combine(stamp.date(), stamp.timetz())

            for module in (quotes_read, aggregates):
                monkeypatch.setattr(
                    module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FrozenDateTime}))
                )
            try:
                yield state
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("github_actions", "outcome"),
    [("true", pytest.fail.Exception), ("false", pytest.skip.Exception)],
    ids=["ci-fails", "local-skips"],
)
def test_rt03_adj01_pg_connection_refused(
    business_config: BusinessConfig, monkeypatch: pytest.MonkeyPatch,
    github_actions: str, outcome: type[BaseException],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", github_actions)
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://localhost/fixture")
    engine = Mock()
    engine.connect.side_effect = OperationalError(None, None, OSError("connection refused"))
    monkeypatch.setattr(f"{__name__}.create_engine", Mock(return_value=engine))

    with pytest.raises(outcome, match="无法连接 AIA_TEST_DATABASE_URL"):
        next(unwrap(world)(business_config, monkeypatch))
    engine.connect.assert_called_once_with()
    engine.dispose.assert_called_once_with()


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
    print(path, "实际", actual, "期望", expected)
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
    world.snapshot(WATCH, at(DAY, "09:59:55"), at(DAY, "10:00:01"), 12)
    check_quotes(world, path, [
        (at(DAY, "10:00"), 11, stamp, "fresh"),
        (at(DAY, "10:00:01"), 12, at(DAY, "09:59:55"), "fresh"),
    ])


def test_rt03_quotes_1500(world: World) -> None:
    closing_bell(world, "/quotes")


def test_rt03_quotes_1710(world: World) -> None:
    finality(world, "/quotes")


@pytest.mark.parametrize(
    ("path", "params"),
    [("/quotes", {"codes": WATCH}), ("/terminal", {"scope": "watchlist"}), ("/today", {})],
    ids=["quotes", "terminal", "today"],
)
def test_rt03_adj01_formal_close_supersedes_late_realtime(
    world: World, business_config: BusinessConfig, path: str, params: dict[str, str],
) -> None:
    assert business_config.realtime.intervals.effective_stale_threshold_s == 30
    realtime = at(DAY, "14:59:45")
    cutoff = at(DAY, "17:10")
    world.snapshot(WATCH, realtime, realtime, 14)
    world.daily(WATCH, DAY, cutoff, 21)

    def view(body: dict[str, Any]) -> tuple[Decimal, dt.datetime | None, str]:
        if path == "/quotes":
            (quote,) = body["items"]
            status = quote["data_status"]
        else:
            (row,) = body["rows"] if path == "/terminal" else body["focus"]["items"]
            quote, status = row["quote"], row["data_status"]
        return Decimal(quote["price"]), instant(quote["t"]), status

    with TestClient(world.app) as client:
        world.now = at(DAY, "17:09:59")
        before = client.get(path, params=params)
        assert before.status_code == 200
        assert view(before.json()) == (Decimal(14), realtime, "fresh")

        world.now = cutoff
        after = client.get(path, params=params)
        conditional = client.get(
            path, params=params, headers={"If-None-Match": before.headers["ETag"]},
        )
        formal = (Decimal(21), at(DAY, "15:00"), "fresh")
        assert after.status_code == 200
        assert (view(after.json()), conditional.status_code) == (formal, 200)
        assert view(conditional.json()) == formal


def test_rt03_quotes_lunch(world: World) -> None:
    lunch(world, "/quotes")


def test_rt03_quotes_closed(world: World) -> None:
    closed(world, "/quotes")


def test_rt03_quotes_future(world: World) -> None:
    future(world, "/quotes")


def test_rt03_terminal_1500(world: World) -> None:
    closing_bell(world, "/terminal")


def test_rt03_terminal_lunch(world: World) -> None:
    lunch(world, "/terminal")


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
    print("/terminal 请求内时钟跨截止", "实际", actual, "期望", expected)
    assert actual == expected


def test_rt03_quotes_late_ts_revision_and_dual_cutoff(world: World) -> None:
    stamp = at(DAY, "09:59:50")
    world.snapshot(WATCH, stamp, stamp, 14, revision=2, volume=140, amount=1960)
    world.snapshot(WATCH, stamp, at(DAY, "09:59:59"), 91, revision=1, volume=91, amount=8281)
    older = at(DAY, "09:59:45")
    world.snapshot(WATCH, older, at(DAY, "10:00"), 92, revision=9, volume=92, amount=8464)
    world.snapshot(WATCH, stamp, at(DAY, "10:00:01"), 15, revision=3, volume=150, amount=2250)
    future_ts = at(DAY, "10:00:02")
    world.snapshot(WATCH, future_ts, stamp, 16, volume=160, amount=2560)
    for query, expected_ts, price, volume, amount in (
        (at(DAY, "10:00"), stamp, 14, 140, 1960),
        (at(DAY, "10:00:01"), stamp, 15, 150, 2250),
        (future_ts, future_ts, 16, 160, 2560),
    ):
        world.now = query
        item = world.quote()
        assert [Decimal(item[key]) for key in ("price", "volume", "amount")] == [
            price, volume, amount,
        ]
        assert instant(item["t"]) == instant(item["data_as_of"]) == expected_ts
        assert item["data_status"] == "fresh"


def test_rt03_quotes_empty_and_malformed_codes(world: World) -> None:
    with TestClient(world.app) as client:
        malformed = [
            client.get("/quotes").status_code,
            client.get("/quotes", params={"codes": ""}).status_code,
            client.get("/quotes", params={"codes": "999991.WRONG"}).status_code,
        ]
    assert malformed == [400, 400, 400]
    item = world.quote()
    assert item["data_status"] == "unavailable"
    assert all(item[field] is None for field in NULL_QUOTE_FIELDS)


def test_rt03_quotes_empty_cache_uses_not_yet_published_gap(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ingest.core import IngestCore
    from app.ingest.scheduler import Scheduler

    enqueue = Mock(side_effect=AssertionError("GET /quotes must never enqueue"))
    monkeypatch.setattr(IngestCore, "submit", enqueue)
    monkeypatch.setattr(Scheduler, "submit", enqueue)
    requests = world.ingest_count()
    item = world.quote()
    assert item["name"] == f"虚构 {WATCH}"
    assert item["data_status"] == "unavailable"
    assert all(item[field] is None for field in NULL_QUOTE_FIELDS)
    assert item["gaps"] == [{
        "key": "quotes", "reason": "not_yet_published", "message": "本人行情缓存尚无可用读取源",
    }]
    assert world.ingest_count() == requests == 0
    enqueue.assert_not_called()


def test_rt03_terminal_empty_and_conditional_get(world: World) -> None:
    with TestClient(world.app) as client:
        first = client.get("/terminal", params={"scope": "holdings"})
        second = client.get("/terminal", params={"scope": "holdings"},
                            headers={"If-None-Match": first.headers["ETag"]})
    body = first.json()
    assert (first.status_code, body["rows"], body["data_as_of"], second.status_code) == (
        200, [], None, 304,
    )


def test_rt03_daily_change_pct_rounds(world: World) -> None:
    world.now = at(DAY, "17:10")
    world.daily(WATCH, DAY, world.now, 4, pre_close=3)
    (item,) = world.get("/quotes", codes=WATCH)["items"]
    (row,) = world.get("/terminal", scope="watchlist")["rows"]
    actual = (item["change_pct"], row["quote"]["change_pct"])
    expected = ("33.3333", "33.3333")
    print("/quotes 与 /terminal 日线涨跌幅", "实际", actual, "期望", expected)
    assert actual == expected


def test_rt03_today_empty_quote_t_a193(world: World) -> None:
    body = world.get("/today")
    (row,) = body["focus"]["items"]
    assert row["security_code"] == WATCH
    assert row["quote"] is row["data_as_of"] is None
    assert row["data_status"] == "unavailable"
    assert "gaps" not in row
    assert body["data_status"] == "partial"
    assert "reason" not in body
    assert all(
        gap["key"] != "quotes" and gap["reason"] != "not_yet_published"
        for gap in body["gaps"]
    )


@pytest.mark.parametrize("licence_status", [None, "invalid"], ids=["absent", "not-active"])
def test_rt03_adj01_unusable_licence_precedes_old_cache(
    world: World, licence_status: str | None,
) -> None:
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 21)
    world.snapshot(WATCH, at(DAY, "09:59:50"), world.now, 14)
    assert Decimal(world.quote()["price"]) == 14
    if licence_status is None:
        owner_without_licence = uuid.uuid4()
        world.app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(
            user_id=owner_without_licence,
        )
    else:
        world.conn.execute(
            update(user_data_licences).where(user_data_licences.c.id == world.licence)
            .values(status=licence_status)
        )
    item = world.quote()
    assert item["data_status"] == "unavailable"
    assert all(item[field] is None for field in NULL_QUOTE_FIELDS)
    assert [(gap["key"], gap["reason"]) for gap in item["gaps"]] == [
        ("quotes", "data_licence_unavailable"),
    ]


def test_rt03_adj01_active_licence_keeps_suspended_gap(world: World) -> None:
    """停牌时丢弃有效前收、使用错误时间或状态、带出量额涨跌或改动缺口均会失败。"""
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 21)
    world.daily(WATCH, DAY, at(DAY, "09:40"), None, pre_close=21, suspended=True)
    item = world.quote()
    assert item["price"] == "21.0000"
    assert item["t"] == item["data_as_of"] == at(PREVIOUS, "15:00").isoformat()
    assert item["data_status"] == "stale"
    assert item["change_pct"] is None
    assert item["volume"] is None
    assert item["amount"] is None
    assert [(gap["key"], gap["reason"]) for gap in item["gaps"]] == [("quotes", "suspended")]


@pytest.mark.parametrize(
    "stamp_text",
    ["2041-06-07T03:29:30Z", "2041-06-07T11:29:30+08:00"],
    ids=["z", "beijing"],
)
def test_rt03_adj01_lunch_offsets_age_at_threshold(world: World, stamp_text: str) -> None:
    stamp = dt.datetime.fromisoformat(stamp_text)
    world.now = at(DAY, "12:00")
    # 仍按查询时刻选行，11:30 只用于计龄。
    world.snapshot(WATCH, stamp, at(DAY, "11:45"), 14)
    item = world.quote()
    assert Decimal(item["price"]) == 14
    assert instant(item["t"]) == stamp == at(DAY, "11:29:30")
    assert item["data_status"] == "fresh"


def test_rt03_adj01_lunch_age_over_threshold_is_stale(world: World) -> None:
    stamp = at(DAY, "11:29:29")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(DAY, "12:00")
    item = world.quote()
    assert instant(item["t"]) == stamp
    assert item["data_status"] == "stale"


@pytest.mark.parametrize(
    ("query", "stamp_day", "stamp", "status"),
    [
        ("09:20:00", PREVIOUS, "14:59:45", "fresh"),
        ("09:29:59", PREVIOUS, "14:59:45", "fresh"),
        ("09:30:00", PREVIOUS, "14:59:45", "stale"),
        ("11:30:00", DAY, "11:29:30", "fresh"),
        ("12:59:59", DAY, "11:29:30", "fresh"),
        ("13:00:00", DAY, "11:29:30", "stale"),
        ("15:00:00", DAY, "14:59:30", "fresh"),
    ],
    ids=["auction", "before-open", "open", "lunch-start", "lunch-end", "reopen", "close"],
)
def test_rt03_adj01_session_boundaries(
    world: World, query: str, stamp_day: dt.date, stamp: str, status: str,
) -> None:
    observed = at(stamp_day, stamp)
    world.snapshot(WATCH, observed, observed, 14)
    world.now = at(DAY, query)
    item = world.quote()
    assert instant(item["t"]) == observed
    assert item["data_status"] == status


def test_rt03_adj01_missing_calendar_uses_query_time(world: World) -> None:
    missing_day = HOLIDAY + dt.timedelta(days=1)
    assert world.conn.execute(select(trading_calendar.c.date).where(
        trading_calendar.c.date == missing_day,
    )).scalar_one_or_none() is None
    stamp = at(DAY, "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(missing_day, "10:00")
    item = world.quote()
    assert instant(item["t"]) == stamp
    assert item["data_status"] == "stale"


@pytest.mark.parametrize("day", [WEEKEND, HOLIDAY], ids=["weekend", "holiday"])
def test_rt03_adj01_closed_day_uses_previous_close(world: World, day: dt.date) -> None:
    stamp = at(DAY, "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(day, "13:00")
    item = world.quote()
    assert instant(item["t"]) == stamp
    assert item["data_status"] == "fresh"

    world.daily(WATCH, DAY, at(DAY, "17:10"), 21)
    item = world.quote()
    assert Decimal(item["price"]) == 21
    assert instant(item["t"]) == at(DAY, "15:00")
    assert item["data_status"] == "fresh"


def test_rt03_adj01_nan_close_falls_back_to_previous_session(world: World) -> None:
    world.now = at(DAY, "17:10")
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10"), 13)
    world.daily(WATCH, DAY, world.now, "NaN")

    item = world.quote()
    assert item["price"] == "13.0000"
    assert instant(item["t"]) == instant(item["data_as_of"]) == at(PREVIOUS, "15:00")
    assert item["data_status"] == "stale"


@pytest.mark.parametrize(
    "comparison", ["< CAST('Infinity' AS NUMERIC)", "> CAST('-Infinity' AS NUMERIC)"],
    ids=["positive-infinity", "negative-infinity"],
)
def test_rt03_adj01_daily_close_sql_excludes_infinity(comparison: str) -> None:
    # daily_bars.close 的定精度 numeric 不允许存储 ±Infinity。
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    quotes_read._daily_closes(conn, (WATCH,), uuid.uuid4(), at(DAY, "17:10"))

    statement = conn.execute.call_args.args[0]
    pg_dialect = dialect()  # type: ignore[no-untyped-call]
    sql = str(statement.compile(dialect=pg_dialect, compile_kwargs={"literal_binds": True}))
    assert f"market.daily_bars.close {comparison}" in sql


@pytest.mark.parametrize("pre_close", [None, 0, -3, "NaN"], ids=["null", "zero", "negative", "nan"])
def test_rt03_adj01_invalid_pre_close_returns_null(
    world: World, pre_close: int | str | None,
) -> None:
    world.now = at(DAY, "17:10")
    world.daily(WATCH, DAY, world.now, 4, pre_close=pre_close)
    item = world.quote()
    assert item["price"] == "4.0000"
    assert item["change_pct"] is None
    assert item["data_status"] == "fresh"


@pytest.mark.parametrize(
    ("close", "pre_close", "expected"),
    [(2, 3, "-33.3333"), ("199.9999", 200, "-0.0001")],
    ids=["negative", "half-away-from-zero"],
)
def test_rt03_adj01_daily_ratio_rounding(
    world: World, close: int | str, pre_close: int, expected: str,
) -> None:
    world.now = at(DAY, "17:10")
    world.daily(WATCH, DAY, world.now, close, pre_close=pre_close)
    assert world.quote()["change_pct"] == expected


def test_rt03_adj01_etf_price_and_ratio_precision(world: World) -> None:
    world.conn.execute(pg_insert(securities).values(
        code=ETF, type="etf", name=f"虚构 {ETF}", exchange="SH", listing_status="listed",
    ).on_conflict_do_nothing())
    world.now = at(DAY, "17:10")
    world.daily(ETF, DAY, world.now, "4.0012", pre_close=3)
    item = world.quote(ETF)
    assert item["price"] == "4.001"
    assert item["change_pct"] == "33.3733"


@pytest.mark.parametrize(
    ("close", "pre_close", "expected_price"),
    [
        ("4", "NaN", "4"), ("4", "Infinity", "4"), ("4", "-Infinity", "4"),
        ("NaN", "3", None), ("Infinity", "3", None), ("-Infinity", "3", None),
    ],
)
def test_rt03_adj01_non_finite_daily_decimals(
    monkeypatch: pytest.MonkeyPatch, close: str, pre_close: str, expected_price: str | None,
) -> None:
    # 有精度的 PG numeric 不支持 Infinity，注入读端行以覆盖这些输入。
    licence = uuid.uuid4()
    conn = Mock()
    conn.execute.return_value.all.return_value = [
        SimpleNamespace(code=WATCH, name=f"虚构 {WATCH}", type="stock"),
    ]
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: licence)
    monkeypatch.setattr(quotes_read, "_realtime_snapshots", lambda *_: {})
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_: {
        WATCH: SimpleNamespace(
            close=Decimal(close), pre_close=Decimal(pre_close), trade_date=DAY,
            volume=Decimal(20), amount=Decimal(200),
        ),
    })
    monkeypatch.setattr(quotes_read, "_fresh_close_day", lambda *_: DAY)
    result = quotes_read.read_quotes(conn, uuid.uuid4(), (WATCH,), as_of=at(DAY, "17:10"))
    (item,) = result.model_dump(mode="json")["items"]
    assert item["change_pct"] is None
    assert item["price"] == expected_price
