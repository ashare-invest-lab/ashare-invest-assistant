"""#850 ADJ-04 独立复验。只在自建的隔离 PG 上写虚构夹具，Redis 命令由本地替身接收。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection as PGConnection
from redis import Redis
from sqlalchemy import Connection, event, insert, select, text, update
from sqlalchemy.engine import RowMapping

from app.api.v1 import quotes
from app.auth import deps
from app.config import Settings, get_settings
from app.config_files import BusinessConfig
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.ingest import daily_bars_consumer as consumer
from app.marketdata import daily_bars_outbox
from app.marketdata.quotes_read import QuotesResponse, read_quotes
from tests.backend.unit import test_rt03_adj01_quotes_pg as adj01
from tests.backend.unit import test_rt03_adj04_daily_status_pg as adj04
from tests.backend.unit.test_rt03_adj04_daily_status_pg import (
    DAY,
    EARLY,
    FINAL,
    FIRST,
    LICENCE,
    OWNER,
    at,
    enqueue_at,
    frames,
    record_settlement,
    status_frame,
    write_close,
)

business_config = adj01.business_config
world = adj04.world
close_sse_client = adj04.close_sse_client
pg_url = adj04.pg_url
sse = adj04.sse


def settled(
    world: SimpleNamespace, stamp: str | None, *, settled_at: dt.datetime = FINAL,
    written: int = 1, seq: int = 0,
) -> RowMapping:
    stats: dict[str, object] = {"inserted": written}
    if stamp is not None:
        stats["fetched_at"] = stamp
    return record_settlement(
        world.engine, enqueue_at(world.engine, settled_at, seq=seq),
        status="ok", stats=stats, settled_at=settled_at,
    )


@pytest.mark.parametrize("received", ["09:10:00Z", "17:10:00+08:00", "17:15:00+08:00"])
def test_final_visible_session_emits_one_normalized_frame(
    world: SimpleNamespace, sse: Mock, received: str,
) -> None:
    value = f"{DAY}T{received}"
    stamp = dt.datetime.fromisoformat(value)
    write_close(world.engine, FIRST, stamp, 21)
    item = settled(world, value, settled_at=stamp)
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, stamp)
    assert frames(sse) == [status_frame("fresh", stamp.astimezone(FINAL.tzinfo))]
    sse.set.assert_called_once()


@pytest.mark.parametrize(
    ("published_at", "received", "written"),
    [
        ("15:00:00", "15:00:00+08:00", 1),
        ("17:15:00", None, 1),
        ("17:15:00", "", 1),
        ("17:15:00", "invalid", 1),
        ("17:15:00", "17:10:00+08:00", 0),
    ],
    ids=["exact-close", "missing", "empty", "malformed", "zero-written"],
)
def test_invalid_settlement_does_not_emit_or_claim(
    world: SimpleNamespace, sse: Mock, published_at: str, received: str | None, written: int,
) -> None:
    now = at(published_at)
    value = received if not received or received == "invalid" else f"{DAY}T{received}"
    item = settled(world, value, settled_at=now, written=written)
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, now)
    assert frames(sse) == []
    sse.set.assert_not_called()
    with world.engine.connect() as conn:
        assert conn.execute(select(daily_bars.c.code)).all() == []


def test_preopen_enqueue_is_rejected_and_injected_stamp_does_not_publish(
    world: SimpleNamespace, sse: Mock,
) -> None:
    now = at("09:25:00")
    with world.engine.begin() as conn:
        assert daily_bars_outbox.enqueue(
            conn, trade_date=DAY, user_id=OWNER, grant_reader=lambda _: adj04.GRANT, now=now,
        ) == 0
        assert conn.execute(select(outbox.c.id)).all() == []

    item = settled(world, at("09:24:59").isoformat())
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, now)
    assert frames(sse) == []
    sse.set.assert_not_called()


def test_uncommitted_batch_cannot_emit_or_claim(world: SimpleNamespace, sse: Mock) -> None:
    bid = enqueue_at(world.engine, FINAL)
    with world.engine.connect() as conn:
        item = conn.execute(consumer.ITEMS.where(outbox.c.id == bid)).mappings().one()
        assert item["status"] == "pending"
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, FINAL)
    assert frames(sse) == []
    sse.set.assert_not_called()


def test_other_trade_date_cannot_claim_today(world: SimpleNamespace, sse: Mock) -> None:
    other = FINAL - dt.timedelta(days=1)
    item = settled(world, other.isoformat())
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, FINAL)
    assert frames(sse) == []
    sse.set.assert_not_called()


@pytest.mark.parametrize("offset", ["+08:00", ""])
def test_unproven_fetched_at_does_not_emit_fresh(
    world: SimpleNamespace, sse: Mock, offset: str,
) -> None:
    # 固定会话时区，证明无偏移文本即使被 PG 解释成同一瞬时也缺来源偏移。
    def set_session_timezone(conn: PGConnection, _record: object) -> None:
        conn.execute("SET TIME ZONE 'Asia/Shanghai'")
        conn.commit()

    engine = world.engine
    engine.dispose()
    event.listen(engine, "connect", set_session_timezone)
    try:
        published_at = EARLY if offset else FINAL
        item = settled(world, f"{DAY}T17:10:00{offset}", settled_at=published_at)
        with engine.connect() as conn:
            assert conn.scalar(text("SHOW TimeZone")) == "Asia/Shanghai"
        consumer._publish_routine_close(engine, cast(Redis, sse), item, published_at)
        assert frames(sse) == []
        sse.set.assert_not_called()
    finally:
        event.remove(engine, "connect", set_session_timezone)


def test_closed_session_direct_settlement_cannot_emit_fresh(
    world: SimpleNamespace, sse: Mock,
) -> None:
    now = at("17:15:00")
    item = settled(world, now.isoformat(), settled_at=now)
    with world.engine.begin() as conn:
        assert conn.execute(
            update(trading_calendar).where(trading_calendar.c.date == DAY).values(is_open=False)
        ).rowcount == 1
    consumer._publish_routine_close(world.engine, cast(Redis, sse), item, now)
    assert frames(sse) == [status_frame("partial", now)]
    sse.set.assert_not_called()


def test_early_notification_reread_stays_intraday_then_final(
    world: SimpleNamespace, sse: Mock, business_config: BusinessConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tick = at("14:59:45")
    engine = world.engine
    with engine.begin() as conn:
        securities.create(conn)
        quotes_snapshot.create(conn)
        conn.execute(insert(securities).values(
            code=FIRST, name="虚构证券", type="stock", exchange="SH",
        ))
        conn.execute(insert(quotes_snapshot).values(
            code=FIRST, ts=tick, fetched_at=tick, price=14, source="mairui",
            source_licence_id=LICENCE, batch_id=uuid.uuid4(),
        ))

    early = settled(world, EARLY.isoformat(), settled_at=EARLY)
    consumer._publish_routine_close(engine, cast(Redis, sse), early, EARLY)
    assert frames(sse) == [status_frame("partial", EARLY)]
    sse.set.assert_not_called()
    write_close(engine, FIRST, FINAL, 21)
    app = FastAPI()
    app.include_router(quotes.router)
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    app.dependency_overrides[get_settings] = lambda: Settings.model_construct(
        business=business_config,
    )
    now = EARLY

    def read_at_query(
        conn: Connection, owner: uuid.UUID, codes: tuple[str, ...], *, stale_threshold_s: int,
    ) -> QuotesResponse:
        return read_quotes(conn, owner, codes, as_of=now, stale_threshold_s=stale_threshold_s)

    monkeypatch.setattr(quotes, "read_quotes", read_at_query)
    with TestClient(app) as client:
        before = client.get("/quotes", params={"codes": FIRST})
        now = FINAL
        after = client.get("/quotes", params={"codes": FIRST})

    assert before.status_code == after.status_code == 200
    (first,) = before.json()["items"]
    (later,) = after.json()["items"]
    assert (Decimal(first["price"]), first["t"], first["data_status"]) == (
        14, tick.isoformat(), "fresh",
    )
    assert (Decimal(later["price"]), later["t"], later["data_status"]) == (
        21, at("15:00:00").isoformat(), "fresh",
    )


def test_early_claim_does_not_consume_final_notification(
    world: SimpleNamespace, sse: Mock,
) -> None:
    early = settled(world, EARLY.isoformat(), settled_at=EARLY)
    consumer._publish_routine_close(world.engine, cast(Redis, sse), early, EARLY)
    write_close(world.engine, FIRST, FINAL, 21)
    final = settled(world, FINAL.isoformat(), seq=1)
    consumer._publish_routine_close(world.engine, cast(Redis, sse), final, FINAL)
    assert frames(sse)[-1:] == [status_frame("fresh", FINAL)]


def test_older_batch_arriving_after_new_commit_cannot_win_final_claim(
    world: SimpleNamespace, sse: Mock,
) -> None:
    early = settled(world, EARLY.isoformat(), settled_at=EARLY)
    write_close(world.engine, FIRST, FINAL, 21)
    final = settled(world, FINAL.isoformat(), seq=1)
    # The newer batch is already committed, but its publisher runs second.
    consumer._publish_routine_close(world.engine, cast(Redis, sse), early, FINAL)
    consumer._publish_routine_close(world.engine, cast(Redis, sse), final, FINAL)
    assert frames(sse)[-1:] == [status_frame("fresh", FINAL)]


def test_repeated_and_concurrent_final_publish_claim_once(
    world: SimpleNamespace, sse: Mock,
) -> None:
    write_close(world.engine, FIRST, FINAL, 21)
    first = settled(world, FINAL.isoformat())
    second = settled(world, FINAL.isoformat(), seq=1)
    claim = sse.set.side_effect
    lock = Lock()
    both_at_claim = Barrier(2)

    def atomic_claim(key: str, value: str, *, nx: bool, ex: int) -> bool | None:
        both_at_claim.wait(timeout=5)
        with lock:
            return claim(key, value, nx=nx, ex=ex)

    sse.set.side_effect = atomic_claim
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [
            pool.submit(
                consumer._publish_routine_close, world.engine, cast(Redis, sse), item, FINAL,
            )
            for item in (first, second)
        ]
        for request in requests:
            request.result()
    sse.set.side_effect = claim
    consumer._publish_routine_close(world.engine, cast(Redis, sse), first, FINAL)
    assert frames(sse) == [status_frame("fresh", FINAL)]
    assert sse.set.call_count == 3
