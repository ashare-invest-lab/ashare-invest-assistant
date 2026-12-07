"""Routine-close and quote visibility with fictional fixtures in a rollback-only PG test DB."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
import redis
from fastapi import FastAPI
from sqlalchemy import Connection, Engine, create_engine, insert, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping, make_url

from app.api.v1 import aggregates, quotes
from app.auth import deps
from app.common.errors import install_exception_handlers
from app.config import Settings, get_settings
from app.config_files import BusinessConfig
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs, user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars_consumer as consumer
from app.marketdata import quotes_read, realtime_publish
from app.notify import transport
from app.workers import jobs
from tests.backend.unit import test_daily_bars_consumer_c2, test_slice1_dailyuse
from tests.backend.unit.test_rt03_quote_pit import World
from tests.backend.unit.test_slice1_dailyuse import FixtureEngine, at

business_config = test_slice1_dailyuse.business_config
close_sse_client = test_daily_bars_consumer_c2.close_sse_client

DAY = dt.date(2041, 5, 7)
PREVIOUS = DAY - dt.timedelta(days=1)
NEXT = DAY + dt.timedelta(days=1)
CODES = tuple(f"99999{i}.SH" for i in range(1, 6))
NOW = at(DAY, "17:30")
MICROSECOND = dt.timedelta(microseconds=1)


@pytest.fixture
def world(business_config: BusinessConfig, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    assert raw, "缺少隔离测试环境 AIA_TEST_DATABASE_URL"
    url = make_url(raw)
    assert url.host in {"127.0.0.1", "localhost"}
    assert url.port is not None
    assert not url.query
    engine = create_engine(url.set(drivername="postgresql+psycopg"),
                           connect_args={"connect_timeout": 3})
    owner, licence = uuid.uuid4(), uuid.uuid4()
    settings = Settings.model_construct(business=business_config, redis_url="redis://fake.invalid")
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(quotes.router)
    app.include_router(aggregates.router)
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(insert(users).values(
                id=owner, username=f"http_time_{owner.hex[:16]}", password_hash="unused",  # noqa: S106
                role="user", status="approved",
            ))
            conn.execute(insert(user_data_licences).values(
                id=licence, user_id=owner, status="active", ciphertext=b"\x00",
                licence_hmac=uuid.uuid4().bytes, seal_key_version=1, tier="annual",
            ))
            conn.execute(pg_insert(securities).on_conflict_do_nothing(), [
                {"code": code, "type": "stock", "name": f"虚构 {code}", "exchange": "SH",
                 "listing_status": "listed"}
                for code in CODES
            ])
            conn.execute(pg_insert(trading_calendar).on_conflict_do_nothing(), [
                {"date": day, "is_open": True} for day in (PREVIOUS, DAY)
            ])
            app.dependency_overrides[deps.get_engine] = lambda: FixtureEngine(conn)
            app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[aggregates.terminal_connection] = lambda: conn
            state = World(conn, owner, licence, NOW, app, settings)

            class FrozenDateTime(dt.datetime):
                @classmethod
                def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
                    if tz is None:
                        return state.now.replace(tzinfo=None)
                    return state.now.astimezone(tz)

            for module in (aggregates, quotes_read):
                monkeypatch.setattr(
                    module, "dt", SimpleNamespace(**(vars(dt) | {"datetime": FrozenDateTime}))
                )
            try:
                yield state
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


@dataclass
class Stream:
    client: SimpleNamespace
    frames: list[dict[str, Any]]


@pytest.fixture
def stream(close_sse_client: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Stream:
    """Use the C2 SET NX fake with an in-memory implementation of SSE transport dedup."""
    lock = Lock()
    frames: list[dict[str, Any]] = []

    def claim(key: str, value: str, *, nx: bool, ex: int) -> bool | None:
        with lock:
            return close_sse_client.set(key, value, nx=nx, ex=ex)

    def delete(key: str) -> None:
        with lock:
            close_sse_client.delete(key)

    def evaluate(
        script: str, numkeys: int, _seq: str, _order: str, _body: str, dedup: str,
        _at: float, body: str, _old: float, _ttl: int, token: str,
    ) -> str:
        assert script == transport.PUBLISH
        assert numkeys == 4
        with lock:
            if token and not close_sse_client.set(dedup, "1", nx=True, ex=600):
                return ""
            frames.append(json.loads(body))
            return str(len(frames))

    client = SimpleNamespace(
        set=Mock(side_effect=claim), delete=Mock(side_effect=delete),
        eval=Mock(side_effect=evaluate), close=Mock(),
    )
    monkeypatch.setattr(jobs, "_redis", lambda _settings: client)
    return Stream(client, frames)


def routine_batch(
    world: World, *, status: str = "ok", sequence: int = 0, **stats: object,
) -> RowMapping:
    run = world.conn.execute(insert(pipeline_runs).values(
        kind="daily_batch", run_date=DAY, status=status, step="daily_bars.fetch",
        started_at=NOW, finished_at=NOW, stats={"inserted": 1, **stats},
    ).returning(pipeline_runs.c.id)).scalar_one()
    item_id = world.conn.execute(insert(outbox).values(
        kind=consumer.fetcher.KIND, trade_date=DAY, user_id=world.owner, pipeline_run_id=run,
        batch_kind="daily", batch_seq=sequence, source_licence_id=world.licence,
        idempotency_key=f"{world.owner}:{DAY}:None:daily:{sequence}",
        receipt_id=uuid.uuid4(), receipt_digest="synthetic", status="done",
        created_at=NOW, finished_at=NOW,
    ).returning(outbox.c.id)).scalar_one()
    return world.conn.execute(consumer.ITEMS.where(outbox.c.id == item_id)).mappings().one()


def publish_close(world: World, stream: Stream, item: RowMapping) -> None:
    consumer._publish_routine_close(
        cast(Engine, FixtureEngine(world.conn)), cast(redis.Redis, stream.client), item, world.now,
    )


def close_frame(status: str, fetched_at: str) -> dict[str, Any]:
    return {"event": "data_status", "data": {
        "dataset": "daily_bars", "data_status": status, "data_as_of": fetched_at,
    }}


def assert_no_publication(stream: Stream) -> None:
    assert stream.frames == []
    stream.client.eval.assert_not_called()
    stream.client.set.assert_not_called()


@pytest.mark.parametrize("status", ["ok", "partial"])
@pytest.mark.parametrize(("offset", "visible"), [
    pytest.param(-MICROSECOND, True, id="before-by-one-microsecond"),
    pytest.param(dt.timedelta(), True, id="equal"),
    pytest.param(MICROSECOND, False, id="after-by-one-microsecond"),
    pytest.param(dt.timedelta(hours=5), False, id="far-future-same-day"),
])
def test_routine_fetch_is_visible_at_the_cutoff(
    world: World, stream: Stream, status: str, offset: dt.timedelta, visible: bool,
) -> None:
    # 17:10 之前的早放行属基线 ADJ-04（#850 暂缓），本用例不断言其为正确结果。
    fetched_at = (NOW + offset).isoformat()
    publish_close(world, stream, routine_batch(world, fetched_at=fetched_at, status=status))
    if visible:
        expected = "fresh" if status == "ok" else "partial"
        assert stream.frames == [close_frame(expected, fetched_at)]
        assert stream.client.set.call_count == int(expected == "fresh")
    else:
        assert_no_publication(stream)


@pytest.mark.parametrize("session_tz", ["UTC", "Asia/Shanghai"])
def test_routine_naive_time_is_rejected_in_each_pg_timezone(
    world: World, stream: Stream, caplog: pytest.LogCaptureFixture, session_tz: str,
) -> None:
    world.conn.execute(text("SELECT set_config('TimeZone', :zone, true)"), {"zone": session_tz})
    publish_close(world, stream, routine_batch(world, fetched_at="2041-05-07T17:30:00"))
    assert_no_publication(stream)
    assert "daily_bars_close_read_failed" not in caplog.text


MALFORMED_TIMES = [
    pytest.param(None, id="null"),
    pytest.param(20410507, id="number"),
    pytest.param(10**100, id="oversized-integer"),
    pytest.param(True, id="boolean"),
    pytest.param({"time": "2041-05-07T17:30:00+08:00"}, id="object"),
    pytest.param(["2041-05-07T17:30:00+08:00"], id="array"),
    pytest.param("", id="empty"),
    pytest.param("2041-05-07", id="date-only"),
    pytest.param("abc", id="garbage"),
    pytest.param("now", id="pg-special-literal"),
    pytest.param("20410507T173000+0800", id="basic-iso"),
    pytest.param(" 2041-05-07T17:30:00+08:00 ", id="wrapped-in-whitespace"),
    pytest.param("2041-05-07 17:30:00+08:00", id="space-separator"),
    pytest.param("2041-05-07T17:30:00.0000001+08:00", id="submicrosecond-after-cutoff"),
    pytest.param("2041-05-07T09:30:00z", id="lowercase-z"),
    pytest.param("2041-05-07T17:30:00+07:60", id="out-of-range-offset-minute"),
    pytest.param("2041-05-07T17:30:00+08:00:00.0000001", id="submicrosecond-offset"),
    pytest.param("2041-02-29T17:30:00+08:00", id="invalid-calendar-day"),
    pytest.param("2041-05-07T24:00:00+08:00", id="invalid-hour"),
    pytest.param("0001-01-01T00:00:00+08:00", id="utc-underflow"),
    pytest.param("9999-12-31T23:59:59-08:00", id="utc-overflow"),
    pytest.param("10000-01-01T17:30:00+08:00", id="five-digit-year"),
]


@pytest.mark.parametrize("fetched_at", MALFORMED_TIMES)
def test_routine_malformed_fetched_at_returns_silently(
    world: World, stream: Stream, caplog: pytest.LogCaptureFixture, fetched_at: object,
) -> None:
    publish_close(world, stream, routine_batch(world, fetched_at=fetched_at))
    assert_no_publication(stream)
    assert "daily_bars_close_read_failed" not in caplog.text


@pytest.mark.parametrize("fetched_at", [
    "2041-05-07T09:30Z",
    "2041-05-07T09:30:00.000000+00:00",
    "2041-05-07T05:30:00-04:00",
    "2041-05-07T04:30:00-05:00",
])
def test_routine_accepts_cutoff_with_another_offset(
    world: World, stream: Stream, fetched_at: str,
) -> None:
    publish_close(world, stream, routine_batch(world, fetched_at=fetched_at))
    assert stream.frames == [close_frame("fresh", NOW.isoformat())]
    stream.client.set.assert_called_once_with(
        f"p2n06:sse:{world.owner}:daily-close-fresh:{DAY}", "1", nx=True, ex=86400,
    )


def test_routine_beijing_conversion_overflow_is_ineligible(
    world: World, stream: Stream, caplog: pytest.LogCaptureFixture,
) -> None:
    world.now = dt.datetime.max.replace(tzinfo=dt.UTC)
    publish_close(world, stream, routine_batch(world, fetched_at="9999-12-31T20:00:00Z"))
    assert_no_publication(stream)
    assert "daily_bars_close_read_failed" not in caplog.text


@pytest.mark.parametrize(("fetched_at", "expected"), [
    pytest.param("2041-05-07T15:59:59.999999Z", "2041-05-07T23:59:59.999999+08:00", id="close-z"),
    pytest.param("2041-05-07T15:59:59.999999+00:00",
                 "2041-05-07T23:59:59.999999+08:00", id="close-utc"),
    pytest.param("2041-05-07T23:59:59.999999+08:00",
                 "2041-05-07T23:59:59.999999+08:00", id="close-beijing"),
    pytest.param("2041-05-06T18:04:05.123456Z", None, id="before-close-z"),
    pytest.param("2041-05-06T18:04:05.123456+00:00", None, id="before-close-utc"),
    pytest.param("2041-05-07T02:04:05.123456+08:00", None, id="before-close-beijing"),
    pytest.param("2041-05-08T07:00:00.000001Z", None, id="after-close-on-wrong-trade-date"),
])
def test_routine_offsets_use_beijing_trade_date_and_output(
    world: World, stream: Stream, fetched_at: str, expected: str | None,
) -> None:
    world.now = at(NEXT, "17:10").astimezone(dt.UTC)
    publish_close(world, stream, routine_batch(world, fetched_at=fetched_at))
    if expected is None:
        assert_no_publication(stream)
    else:
        assert stream.frames == [close_frame("fresh", expected)]


@pytest.mark.parametrize(("advance", "expected"), [
    pytest.param(dt.timedelta(), "partial", id="first-batch-still-future"),
    pytest.param(2 * MICROSECOND, "fresh", id="first-batch-now-visible"),
])
def test_routine_out_of_order_batch_uses_visible_completion_evidence(
    world: World, stream: Stream, advance: dt.timedelta, expected: str,
) -> None:
    first = routine_batch(world, fetched_at=(NOW + MICROSECOND).isoformat())
    publish_close(world, stream, first)
    assert_no_publication(stream)

    world.now += advance
    second_fetched_at = at(DAY, "17:29:59").isoformat()
    second = routine_batch(world, sequence=1, fetched_at=second_fetched_at)
    publish_close(world, stream, second)
    assert stream.frames == [close_frame(expected, second_fetched_at)]
    if expected == "partial":
        stream.client.set.assert_not_called()
    else:
        stream.client.set.assert_called_once_with(
            f"p2n06:sse:{world.owner}:daily-close-fresh:{DAY}", "1", nx=True, ex=86400,
        )
        publish_close(world, stream, second)
        assert stream.frames == [close_frame("fresh", second_fetched_at)]


def test_routine_partial_replay_leaves_fresh_claim_for_visible_sibling(
    world: World, stream: Stream,
) -> None:
    later = NOW + MICROSECOND
    first = routine_batch(world, fetched_at=later.isoformat())
    second = routine_batch(world, sequence=1, fetched_at=NOW.isoformat())
    publish_close(world, stream, second)
    assert stream.frames == [close_frame("partial", NOW.isoformat())]
    stream.client.set.assert_not_called()

    world.now = later
    publish_close(world, stream, second)
    assert stream.frames == [close_frame("partial", NOW.isoformat())]
    publish_close(world, stream, first)
    publish_close(world, stream, first)
    assert stream.frames == [close_frame("partial", NOW.isoformat()),
                             close_frame("fresh", later.isoformat())]


def test_routine_fresh_claim_and_daily_close_lua_replay(
    world: World, redis_url: str,
) -> None:
    later = NOW + MICROSECOND
    future = routine_batch(world, fetched_at=later.isoformat())
    visible = routine_batch(world, sequence=1, fetched_at=NOW.isoformat())
    prefix = f"p2n06:sse:{world.owner}"
    fresh_key = f"{prefix}:daily-close-fresh:{DAY}"
    seq_key = f"{prefix}:seq"
    order_key = f"{prefix}:order"
    body_key = f"{prefix}:body"
    future_dedup = f"{prefix}:dedup:daily-close:{future['id']}"
    visible_dedup = f"{prefix}:dedup:daily-close:{visible['id']}"
    engine = cast(Engine, FixtureEngine(world.conn))

    with redis.Redis.from_url(redis_url, socket_timeout=3, socket_connect_timeout=3) as client:
        assert client.ping()
        try:
            consumer._publish_routine_close(engine, client, future, world.now)
            assert client.zcard(order_key) == 0
            assert client.exists(fresh_key, future_dedup, seq_key) == 0

            consumer._publish_routine_close(engine, client, visible, world.now)
            assert client.get(seq_key) == b"1"
            assert client.get(visible_dedup) == b"1"
            assert client.exists(fresh_key) == 0

            world.now = later
            consumer._publish_routine_close(engine, client, visible, world.now)
            assert client.get(seq_key) == b"1"
            assert client.exists(fresh_key) == 0

            consumer._publish_routine_close(engine, client, future, world.now)
            consumer._publish_routine_close(engine, client, future, world.now)
            assert client.get(fresh_key) == b"1"
            assert client.get(future_dedup) == b"1"
            assert client.get(seq_key) == b"2"
            assert transport.replay(client, world.owner, "0", world.now, require_anchor=False) == [
                {"id": "1", **close_frame("partial", NOW.isoformat())},
                {"id": "2", **close_frame("fresh", later.isoformat())},
            ]
        finally:
            client.delete(fresh_key, seq_key, future_dedup, visible_dedup, order_key, body_key)


@pytest.mark.parametrize("first_stats", [
    pytest.param({}, id="inserted-without-time"),
    pytest.param({"inserted": 0, "replaced": 1}, id="replaced-without-time"),
    pytest.param({"inserted": False}, id="invalid-zero-count"),
    pytest.param({"inserted": 0, "status": "partial", "issues": ["daily_bars_quota_deferred"]},
                 id="no-write-without-settled-plan"),
    pytest.param({"fetched_at": "2041-05-07T17:29:59"}, id="naive"),
    pytest.param({"fetched_at": "abc"}, id="garbage"),
    pytest.param({"fetched_at": 20410507}, id="non-string"),
    pytest.param({"fetched_at": "2041-05-07T09:30:00.0000001Z"}, id="seven-fractional-digits"),
    pytest.param({"fetched_at": "0001-01-01T00:00:00+08:00"}, id="utc-underflow"),
    pytest.param({"fetched_at": "9999-12-31T23:59:59-08:00"}, id="utc-overflow"),
])
def test_routine_batch_with_invalid_evidence_prevents_fresh(
    world: World, stream: Stream, first_stats: dict[str, object],
) -> None:
    routine_batch(world, **first_stats)
    second = routine_batch(world, sequence=1, fetched_at=NOW.isoformat())
    publish_close(world, stream, second)

    assert stream.frames == [close_frame("partial", NOW.isoformat())]
    stream.client.set.assert_not_called()


def test_routine_already_covered_batch_allows_fresh(world: World, stream: Stream) -> None:
    code = CODES[0]
    world.daily(code, DAY, NOW - MICROSECOND, 21)
    world.conn.execute(insert(watchlist_items).values(user_id=world.owner, security_code=code))
    grant = consumer.fetcher.DailyBarsGrant(
        world.owner, world.licence, uuid.uuid4(), NOW, NOW + dt.timedelta(hours=1), "synthetic",
    )
    record = Mock()
    send = Mock(side_effect=AssertionError("covered page requested"))
    written = consumer.fetcher.fetch_mairui_daily_bars(
        world.conn, trade_date=DAY, user_id=world.owner, clock=lambda: NOW,
        grant_reader=lambda: grant, transport=send, run_recorder=record,
        code_ready=lambda candidate: consumer.ready_for_window(
            world.conn, candidate, world.licence, (DAY,), now=NOW, user_id=world.owner,
        ),
    )
    send.assert_not_called()
    record.assert_called_once()
    result = record.call_args.kwargs
    stats = result["stats"]
    assert result["status"] == "ok"
    assert written == 0
    assert stats["codes"] == 1
    assert stats["inserted"] == 0
    assert "replaced" not in stats
    assert "fetched_at" not in stats
    covered = routine_batch(world, status=result["status"], **stats)
    publish_close(world, stream, covered)
    assert_no_publication(stream)

    second = routine_batch(world, sequence=1, fetched_at=NOW.isoformat())
    publish_close(world, stream, second)
    assert stream.frames == [close_frame("fresh", NOW.isoformat())]
    stream.client.set.assert_called_once_with(
        f"p2n06:sse:{world.owner}:daily-close-fresh:{DAY}", "1", nx=True, ex=86400,
    )


@pytest.mark.parametrize("fetched_at", [
    "2041-05-07T09:29:59Z", "2041-05-07T09:30:00+00:00", "2041-05-07T17:30:00+08:00",
    "2041-05-08T00:30:00+15:00",
])
def test_routine_visible_batches_complete_day(
    world: World, stream: Stream, fetched_at: str,
) -> None:
    routine_batch(world, fetched_at=fetched_at)
    second = routine_batch(world, sequence=1, fetched_at=NOW.isoformat())
    publish_close(world, stream, second)

    assert stream.frames == [close_frame("fresh", NOW.isoformat())]
    stream.client.set.assert_called_once_with(
        f"p2n06:sse:{world.owner}:daily-close-fresh:{DAY}", "1", nx=True, ex=86400,
    )


@pytest.mark.parametrize(("partial_offset", "coverage_offset", "expected"), [
    pytest.param(-MICROSECOND, -MICROSECOND, "fresh", id="independently-covered"),
    pytest.param(MICROSECOND, -MICROSECOND, "partial", id="future-quota-batch"),
    pytest.param(-MICROSECOND, MICROSECOND, "partial", id="future-coverage"),
])
def test_routine_quota_continuation_requires_visible_batches_and_coverage(
    world: World, stream: Stream, partial_offset: dt.timedelta, coverage_offset: dt.timedelta,
    expected: str,
) -> None:
    plan = [[code, DAY.isoformat(), DAY.isoformat()] for code in CODES[:3]]
    routine_batch(
        world, status="partial", fetched_at=(NOW + partial_offset).isoformat(),
        issues=["daily_bars_quota_deferred"], plan=plan, reserved=1, settled=1,
    )
    # The successor handles the last page and skips the independently stored middle page.
    world.daily(CODES[1], DAY, NOW + coverage_offset, 21)
    successor = routine_batch(
        world, sequence=1, fetched_at=NOW.isoformat(), remaining=plan[1:], plan=plan[2:],
    )
    publish_close(world, stream, successor)

    assert stream.frames == [close_frame(expected, NOW.isoformat())]
    assert stream.client.set.call_count == int(expected == "fresh")


def test_routine_future_batch_leaves_claim_for_concurrent_visible_batches(
    world: World, stream: Stream,
) -> None:
    world.now = NOW - dt.timedelta(seconds=1)
    publish_close(world, stream, routine_batch(world, fetched_at=NOW.isoformat()))
    assert_no_publication(stream)

    world.now = NOW
    eligible = [routine_batch(world, fetched_at=NOW.isoformat(), sequence=i) for i in (1, 2)]
    fixture_engine = FixtureEngine(world.conn)
    connection_lock = Lock()
    barrier = Barrier(len(eligible))

    @contextmanager
    def connect() -> Iterator[Connection]:
        # Serialize the shared rollback connection, then let both callers race for the key.
        with connection_lock, fixture_engine.connect() as conn:
            yield conn
        barrier.wait(timeout=5)

    engine = cast(Engine, SimpleNamespace(connect=connect))

    def publish_concurrently(item: RowMapping) -> None:
        consumer._publish_routine_close(
            engine, cast(redis.Redis, stream.client), item, world.now,
        )

    with ThreadPoolExecutor(max_workers=len(eligible)) as pool:
        list(pool.map(publish_concurrently, eligible))
    for item in eligible:
        publish_close(world, stream, item)

    assert stream.frames == [close_frame("fresh", NOW.isoformat())]
    assert stream.client.set.call_count == 4
    (call,) = stream.client.eval.call_args_list
    assert call.args[-1] in {f"daily-close:{item['id']}" for item in eligible}


def test_routine_partial_replay_is_deduplicated_by_batch(world: World, stream: Stream) -> None:
    item = routine_batch(world, fetched_at=NOW.isoformat(), status="partial")
    publish_close(world, stream, item)
    publish_close(world, stream, item)

    assert stream.frames == [close_frame("partial", NOW.isoformat())]
    stream.client.set.assert_not_called()
    assert [call.args[-1] for call in stream.client.eval.call_args_list] == [
        f"daily-close:{item['id']}",
        f"daily-close:{item['id']}",
    ]


def test_routine_failed_transport_releases_fresh_claim(
    world: World, stream: Stream, caplog: pytest.LogCaptureFixture,
) -> None:
    item = routine_batch(world, fetched_at=NOW.isoformat())
    evaluate = stream.client.eval.side_effect
    stream.client.eval.side_effect = redis.ConnectionError
    publish_close(world, stream, item)
    assert stream.frames == []
    stream.client.delete.assert_called_once_with(f"p2n06:sse:{world.owner}:daily-close-fresh:{DAY}")
    assert "daily_bars_close_publish_failed: ConnectionError" in caplog.text

    stream.client.eval.side_effect = evaluate
    publish_close(world, stream, item)
    assert stream.frames == [close_frame("fresh", NOW.isoformat())]


def test_quote_projection_filters_future_and_numeric_items_from_valid_mix(stream: Stream) -> None:
    at_cutoff = "2041-05-07T09:30:00Z"
    oldest = "2041-05-07T17:29:59+08:00"
    items = [
        SimpleNamespace(security_code=code, t=stamp, price=21)
        for code, stamp in zip(CODES[:4], (
            at_cutoff, (NOW + MICROSECOND).isoformat(), 20410507, oldest,
        ), strict=True)
    ]
    response = SimpleNamespace(items=items)
    expected_items = [(CODES[0], at_cutoff), (CODES[3], oldest)]
    data = realtime_publish.build_quote_data(response, as_of=NOW)
    assert data is not None
    assert [(item["security_code"], item["t"]) for item in data["items"]] == expected_items
    assert data["data_as_of"] == oldest
    assert realtime_publish.publish_quote(
        cast(redis.Redis, stream.client), uuid.uuid4(), response, NOW,
    )
    assert stream.frames == [{"event": "quote", "data": data}]


@pytest.mark.parametrize("bad_time", [
    *MALFORMED_TIMES,
    pytest.param(dt.datetime.fromisoformat("0001-01-01T00:00:00+08:00"), id="native-underflow"),
    pytest.param(dt.datetime.fromisoformat("9999-12-31T23:59:59-08:00"), id="native-overflow"),
    pytest.param(dt.datetime.max.replace(tzinfo=dt.UTC), id="native-beijing-overflow"),
])
def test_bad_timestamp_is_dropped_from_mixed_quote_frame(stream: Stream, bad_time: object) -> None:
    latest = "2041-05-07T09:30Z"
    oldest = "2041-05-07T17:29:59.999999+08:00"
    bad, later, earlier = [
        SimpleNamespace(security_code=code, t=stamp, price=21)
        for code, stamp in zip(CODES[:3], (bad_time, latest, oldest), strict=True)
    ]
    client = cast(redis.Redis, stream.client)
    owner = uuid.uuid4()
    assert not realtime_publish.publish_quote(client, owner, SimpleNamespace(items=[bad]), NOW)
    assert_no_publication(stream)

    response = SimpleNamespace(items=[bad, later, earlier])
    assert realtime_publish.publish_quote(client, owner, response, NOW)
    (frame,) = stream.frames
    assert frame["event"] == "quote"
    assert frame["data"]["data_as_of"] == oldest
    assert [(item["security_code"], item["t"]) for item in frame["data"]["items"]] == [
        (later.security_code, latest), (earlier.security_code, oldest),
    ]


def test_realtime_batch_excludes_future_fetch_and_market_times(
    world: World, stream: Stream,
) -> None:
    batch = uuid.uuid4()
    market_time = at(DAY, "15:00")
    world.snapshot(CODES[0], market_time, NOW + MICROSECOND, 90, batch=batch)
    world.snapshot(CODES[1], NOW + MICROSECOND, NOW, 91, batch=batch)

    def publish_batch(*, closing_observation: bool = False) -> None:
        realtime_publish.publish_committed_batch(
            cast(Engine, FixtureEngine(world.conn)), world.settings,
            owner=world.owner, batch_id=batch, codes=CODES, clock=lambda: world.now,
            closing_observation=closing_observation,
        )

    publish_batch(closing_observation=True)
    assert_no_publication(stream)
    world.snapshot(CODES[2], market_time, NOW, 21, batch=batch)
    publish_batch()
    (frame,) = stream.frames
    assert frame["event"] == "quote"
    assert frame["data"]["data_as_of"] == market_time.isoformat()
    (item,) = frame["data"]["items"]
    assert (item["security_code"], Decimal(item["price"]), item["t"]) == (
        CODES[2], Decimal(21), market_time.isoformat(),
    )


@pytest.mark.parametrize("path", ["/quotes", "/terminal", "/today"])
def test_http_future_fetch_falls_back_to_visible_quote_or_empty(world: World, path: str) -> None:
    old_daily, old_realtime, empty_realtime, visible_daily, empty_daily = CODES
    world.now = NOW + dt.timedelta(seconds=1)
    future = world.now + MICROSECOND
    world.daily(old_daily, PREVIOUS, at(PREVIOUS, "17:10"), 11)
    world.daily(old_daily, DAY, future, 91)
    old_tick = at(DAY, "14:59:55")
    world.snapshot(old_realtime, old_tick, old_tick, 12)
    world.snapshot(old_realtime, old_tick, future, 92, revision=1)
    world.snapshot(empty_realtime, old_tick, future, 93)
    world.daily(visible_daily, DAY, world.now, 14)
    world.daily(empty_daily, DAY, future, 95)
    if path == "/quotes":
        rows = world.get(path, codes=",".join(CODES))["items"]
    else:
        world.conn.execute(insert(watchlist_items), [
            {"user_id": world.owner, "security_code": code} for code in CODES
        ])
        if path == "/terminal":
            rows = world.get(path, scope="watchlist")["rows"]
        else:
            world.conn.execute(insert(user_realtime_prefs).values(
                user_id=world.owner, focus_codes=list(CODES),
            ))
            rows = world.get(path)["focus"]["items"]

    assert len(rows) == len(CODES)
    actual = {}
    for row in rows:
        quote = row if path == "/quotes" else row["quote"]
        price = Decimal(quote["price"]) if quote and quote["price"] is not None else None
        stamp = dt.datetime.fromisoformat(quote["t"]) if quote and quote["t"] else None
        as_of = dt.datetime.fromisoformat(row["data_as_of"]) if row["data_as_of"] else None
        assert as_of == stamp
        actual[row["security_code"]] = (price, stamp, row["data_status"])
        if row["security_code"] in {empty_realtime, empty_daily}:
            if path == "/quotes":
                assert [gap["reason"] for gap in row["gaps"]] == ["no_source"]
            else:
                assert quote is None
    assert actual == {
        old_daily: (Decimal(11), at(PREVIOUS, "15:00"), "stale"),
        old_realtime: (Decimal(12), old_tick, "stale"),
        empty_realtime: (None, None, "unavailable"),
        visible_daily: (Decimal(14), at(DAY, "15:00"), "fresh"),
        empty_daily: (None, None, "unavailable"),
    }
