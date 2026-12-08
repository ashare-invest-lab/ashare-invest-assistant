"""ADJ-04：隔离临时 PG、虚构行情、假 Redis，记录现有日线通知与 REST 读链。"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from dataclasses import replace
from decimal import Decimal
from inspect import unwrap
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import psycopg
import pytest
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, quotes_snapshot, securities
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.marketdata import daily_bars_outbox
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.marketdata.quotes_read import read_quotes
from app.workers import jobs
from redis import Redis
from sqlalchemy import Engine, insert, select, update
from sqlalchemy.engine import RowMapping, make_url
from sqlalchemy.exc import ArgumentError

from tests.backend.unit import test_daily_bars_consumer_c2 as c2

world = c2.world
close_sse_client = c2.close_sse_client
DAY, OWNER, LICENCE = c2.DAY, c2.OWNER, c2.LID
FIRST, SECOND = c2.CODES
THIRD = "999993.SH"
BEIJING = ZoneInfo("Asia/Shanghai")


def at(time: str, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.fromisoformat(time), BEIJING)


EARLY, FINAL = at("17:09:59"), at("17:10:00")
GRANT = replace(c2.GRANT, start=at("14:59:59"))


@pytest.fixture(scope="module")
def pg_url() -> str:
    """覆盖 C2 的共享夹具入口，缺库时不回退到测试容器。"""
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    if not raw:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PG 用例")
    try:
        url = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    assert url.get_backend_name() in {"postgres", "postgresql"}
    assert url.host in {"127.0.0.1", "localhost", "::1"}, "ADJ-04 需要回环测试库"
    assert not url.query, "测试库 DSN 不允许查询参数"
    assert url.database, "测试库 DSN 必须指定库名"
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        with psycopg.connect(dsn, connect_timeout=3):
            pass
    except psycopg.OperationalError:
        message = "无法连接 AIA_TEST_DATABASE_URL 指定的回环测试库"
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(message, pytrace=False)
        pytest.skip(message)
    return dsn


@pytest.mark.parametrize(
    ("github_actions", "outcome"),
    [("true", pytest.fail.Exception), ("false", pytest.skip.Exception)],
    ids=["ci-fails", "local-skips"],
)
def test_rt03_adj04_pg_connection_refused(
    monkeypatch: pytest.MonkeyPatch,
    github_actions: str,
    outcome: type[BaseException],
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", github_actions)
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://localhost/fixture")
    connect = Mock(side_effect=psycopg.OperationalError("connection refused"))
    monkeypatch.setattr(psycopg, "connect", connect)

    with pytest.raises(outcome, match="无法连接 AIA_TEST_DATABASE_URL"):
        unwrap(pg_url)()
    connect.assert_called_once_with("postgresql://localhost/fixture", connect_timeout=3)


@pytest.fixture
def sse(close_sse_client: SimpleNamespace) -> Mock:
    # 保留真实发布器的事件序列化，在 Redis 命令边界截获帧。
    client = Mock(spec=Redis)
    client.set.side_effect = close_sse_client.set
    client.delete.side_effect = close_sse_client.delete
    client.eval.return_value = b"1"
    return client


def frames(sse: Mock) -> list[object]:
    return [json.loads(call.args[7]) for call in sse.eval.call_args_list]


def status_frame(status: str, received: dt.datetime) -> dict[str, object]:
    return {
        "event": "data_status",
        "data": {
            "dataset": "daily_bars",
            "data_status": status,
            "data_as_of": received.isoformat(),
        },
    }


def enqueue_at(engine: Engine, stamp: dt.datetime, *, seq: int = 0) -> uuid.UUID:
    with engine.begin() as conn:
        assert (
            daily_bars_outbox.enqueue(
                conn,
                trade_date=DAY,
                user_id=OWNER,
                batch_seq=seq,
                grant_reader=lambda _: GRANT,
                now=stamp,
            )
            == 1
        )
        return cast(
            uuid.UUID,
            conn.execute(
                select(outbox.c.id).where(outbox.c.batch_seq == seq),
            ).scalar_one(),
        )


def consume(
    world: SimpleNamespace,
    sse: Mock,
    stamp: dt.datetime,
    codes: tuple[str, ...] = (FIRST, SECOND),
) -> None:
    assert (
        consumer.tick(
            world.engine,
            sse_client=cast(Redis, sse),
            transport=world.transport,
            grant_reader=lambda _: GRANT,
            clock=lambda: stamp,
            stop=world.root / "STOP",
            halt=world.root / "HALTED",
        )
        == 1
    )
    assert tuple(world.calls) == codes
    with world.engine.connect() as conn:
        assert conn.execute(select(outbox.c.status)).scalar_one() == "done"
        rows = conn.execute(select(daily_bars.c.code, daily_bars.c.fetched_at)).all()
        assert set(rows) == {(code, stamp) for code in codes}


@pytest.mark.parametrize(
    ("time", "is_open", "expected"),
    [
        ("15:00:00", True, False),
        ("17:09:59", True, False),
        ("17:10:00", True, False),
        ("17:14:59", True, False),
        ("17:15:00", True, True),
        ("17:29:59", True, True),
        ("17:30:00", True, False),
        ("17:15:00", False, False),
    ],
)
def test_rt03_daily_bars_schedule_window(
    monkeypatch: pytest.MonkeyPatch,
    time: str,
    is_open: bool,
    expected: bool,
) -> None:
    engine = MagicMock(spec=Engine)
    conn = engine.connect.return_value.__enter__.return_value
    conn.execute.return_value.scalar_one_or_none.return_value = is_open
    monkeypatch.setattr(jobs, "_engine", lambda _: engine)
    settings = Settings.model_construct(daily_bars_source="mairui")
    found = [
        job
        for job in jobs.slot_jobs(settings, at(time))
        if job[0] == "daily_bars_fetch"
    ]
    assert found == (
        [("daily_bars_fetch", f"{DAY:%Y%m%d}:1715", {"trade_date": DAY.isoformat()})]
        if expected
        else []
    )


def test_rt03_daily_bars_scheduled_task_enqueues_then_ingest_publishes(
    world: SimpleNamespace,
    sse: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamp = at("17:15:00")
    settings = Settings.model_construct(daily_bars_source="mairui")
    monkeypatch.setattr(jobs, "_engine", lambda _: world.engine)
    monkeypatch.setattr(daily_bars_outbox, "utcnow", lambda: stamp)
    grant_reader = Mock(return_value=GRANT)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", grant_reader)
    (task,) = [
        job for job in jobs.slot_jobs(settings, stamp) if job[0] == "daily_bars_fetch"
    ]
    assert jobs.TASKS[task[0]](settings, **task[2]) == 0
    grant_reader.assert_called_once_with(now=stamp, user_id=OWNER)
    with world.engine.connect() as conn:
        assert conn.execute(select(outbox.c.status)).scalar_one() == "pending"
        assert conn.execute(select(daily_bars.c.code)).all() == []
    assert world.calls == []
    assert frames(sse) == []

    consume(world, sse, stamp)
    assert frames(sse) == [status_frame("fresh", stamp)]


@pytest.mark.parametrize(
    ("time", "expected"),
    [
        ("15:00:00", []), ("15:00:01", ["partial"]), ("17:09:59", ["partial"]),
        ("17:10:00", ["fresh"]),
    ],
)
def test_rt03_daily_bars_status_before_final_cutoff(
    world: SimpleNamespace,
    sse: Mock,
    time: str,
    expected: list[str],
) -> None:
    stamp = at(time)
    enqueue_at(world.engine, stamp)
    consume(world, sse, stamp)
    assert frames(sse) == [status_frame(status, stamp) for status in expected]


def write_close(engine: Engine, code: str, stamp: dt.datetime, price: int) -> None:
    value = Decimal(price)
    bar = DailyBar(
        code, DAY, "none", value, value, value, value, value, value, value, False
    )
    with engine.begin() as conn:
        result = upsert_daily_bars(
            conn,
            DailyBarsResult(bars=[bar]),
            source="mairui",
            licence_id=LICENCE,
            fetched_at=stamp,
        )
        assert result.inserted == 1


def test_rt03_daily_bars_early_status_rest_reread(
    world: SimpleNamespace,
    sse: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codes = (FIRST, SECOND, THIRD)
    realtime = at("14:55:00")
    engine: Engine = world.engine
    with engine.begin() as conn:
        securities.create(conn)
        quotes_snapshot.create(conn)
        conn.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "name": f"虚构 {code}",
                    "type": "stock",
                    "exchange": "SH",
                }
                for code in codes
            ],
        )
        conn.execute(
            insert(quotes_snapshot),
            [
                {
                    "code": code,
                    "ts": realtime,
                    "fetched_at": realtime,
                    "price": 14,
                    "source": "mairui",
                    "source_licence_id": LICENCE,
                    "batch_id": uuid.uuid4(),
                }
                for code in codes
            ],
        )
    monkeypatch.setattr(fetcher, "daily_universe", lambda *_: [FIRST])
    enqueue_at(engine, EARLY)
    consume(world, sse, EARLY, (FIRST,))
    assert frames(sse) == [status_frame("partial", EARLY)]

    def view(
        now: dt.datetime,
    ) -> list[tuple[Decimal | None, str | None, dt.datetime | None, str]]:
        with engine.connect() as conn:
            rows = read_quotes(conn, OWNER, codes, as_of=now).items
        assert tuple(row.security_code for row in rows) == codes
        return [
            (
                Decimal(row.price) if row.price is not None else None,
                row.t,
                row.formal_close_at,
                row.data_status,
            )
            for row in rows
        ]

    intraday = (Decimal(14), realtime.isoformat(), None, "stale")
    assert view(EARLY) == [intraday, intraday, intraday]

    # 补入同许可的门槛行及未来行，以下三个读取时点使用同一组缓存。
    write_close(engine, SECOND, FINAL, 21)
    future = FINAL + dt.timedelta(seconds=1)
    write_close(engine, THIRD, future, 22)
    closed_at = at("15:00:00")
    formal = (Decimal(21), closed_at.isoformat(), closed_at, "fresh")
    next_formal = (Decimal(22), closed_at.isoformat(), closed_at, "fresh")
    assert view(EARLY) == [intraday, intraday, intraday]
    assert view(FINAL) == [intraday, formal, intraday]
    assert view(future) == [intraday, formal, next_formal]
    # 自动 quote 零帧的独立断言见 test_rt03_stream_1710。


def record_settlement(
    engine: Engine,
    bid: uuid.UUID,
    *,
    status: str,
    stats: dict[str, object],
    settled_at: dt.datetime = FINAL,
) -> RowMapping:
    """只在隔离测试库中注入虚构结算元数据。"""
    with engine.begin() as conn:
        run_id = conn.execute(
            update(outbox)
            .where(outbox.c.id == bid)
            .values(status="done", finished_at=settled_at)
            .returning(outbox.c.pipeline_run_id),
        ).scalar_one()
        conn.execute(
            update(pipeline_runs)
            .where(pipeline_runs.c.id == run_id)
            .values(
                status=status,
                finished_at=settled_at,
                stats=stats,
            )
        )
        return conn.execute(consumer.ITEMS.where(outbox.c.id == bid)).mappings().one()


@pytest.mark.parametrize(
    ("stamp", "written", "published_at", "expected"),
    [
        pytest.param(None, 1, FINAL, None, id="missing"),
        pytest.param("invalid", 1, FINAL, None, id="malformed"),
        pytest.param(FINAL.isoformat(), 0, FINAL, None, id="zero-written"),
        pytest.param(
            (FINAL - dt.timedelta(days=1)).isoformat(), 1, FINAL, None, id="cross-day"
        ),
        pytest.param(f"{DAY}T09:10:00Z", 1, FINAL, FINAL, id="utc-z"),
        pytest.param(FINAL.isoformat(), 1, FINAL, FINAL, id="beijing"),
        # 同一交易日内，采集时间晚于发布时点的结算元数据也不具备 fresh 资格。
        pytest.param(
            FINAL.isoformat(),
            1,
            EARLY,
            None,
            id="future-sent",
        ),
    ],
)
def test_rt03_daily_bars_injected_metadata(
    world: SimpleNamespace,
    sse: Mock,
    stamp: str | None,
    written: int,
    published_at: dt.datetime,
    expected: dt.datetime | None,
) -> None:
    engine: Engine = world.engine
    stats: dict[str, object] = {"inserted": written}
    if stamp is not None:
        stats["fetched_at"] = stamp
    item = record_settlement(
        engine,
        enqueue_at(engine, published_at),
        status="ok",
        stats=stats,
        settled_at=published_at,
    )
    consumer._publish_routine_close(engine, cast(Redis, sse), item, published_at)
    assert frames(sse) == (
        [] if expected is None else [status_frame("fresh", expected)]
    )


@pytest.mark.parametrize(
    ("zero_write_metadata", "expected"),
    [
        pytest.param({}, "fresh", id="omitted"),
        pytest.param(
            {"fetched_at": at("17:10:01").isoformat()}, "partial", id="future"
        ),
        pytest.param({"fetched_at": "invalid"}, "partial", id="malformed"),
        pytest.param({"fetched_at": None}, "partial", id="explicit-null"),
    ],
)
def test_rt03_daily_bars_zero_write_metadata_controls_fresh(
    world: SimpleNamespace,
    sse: Mock,
    zero_write_metadata: dict[str, object],
    expected: str,
) -> None:
    engine: Engine = world.engine
    for seq in (0, 1):
        bid = enqueue_at(engine, FINAL, seq=seq)
        assert (
            consumer.process(
                engine,
                bid,
                transport=world.transport,
                grant_reader=lambda _: GRANT,
                clock=lambda: FINAL,
                stop=world.root / "STOP",
                halt=world.root / "HALTED",
            )
            == "done"
        )

    with engine.connect() as conn:
        written, covered = (
            conn.execute(consumer.ITEMS.order_by(outbox.c.batch_seq)).mappings().all()
        )
    assert world.calls == [FIRST, SECOND]
    assert written["stats"]["inserted"] == 2
    assert written["stats"]["fetched_at"] == FINAL.isoformat()
    assert covered["stats"]["inserted"] == 0
    assert "fetched_at" not in covered["stats"]
    if zero_write_metadata:
        record_settlement(
            engine,
            covered["id"],
            status="ok",
            stats=covered["stats"] | zero_write_metadata,
        )

    # 发布写入批时，让两批都已结算，覆盖整日完成检查而非当前批的零写入短路。
    consumer._publish_routine_close(engine, cast(Redis, sse), written, FINAL)
    assert frames(sse) == [status_frame(expected, FINAL)]
    if expected == "partial":
        sse.set.assert_not_called()
    else:
        sse.set.assert_called_once()


@pytest.mark.parametrize(
    "missing_tail", [True, False], ids=["missing-row", "ready-row"]
)
def test_rt03_daily_bars_quota_tail_requires_visible_rows(
    world: SimpleNamespace,
    sse: Mock,
    missing_tail: bool,
) -> None:
    engine: Engine = world.engine
    day = DAY.isoformat()
    plan = [[code, day, day] for code in (FIRST, SECOND, THIRD)]
    record_settlement(
        engine,
        enqueue_at(engine, FINAL),
        status="partial",
        stats={
            "inserted": 1,
            "fetched_at": FINAL.isoformat(),
            "plan": plan,
            "reserved": 1,
            "settled": 1,
            "issues": ["daily_bars_quota_deferred"],
        },
    )
    successor = record_settlement(
        engine,
        enqueue_at(engine, FINAL, seq=1),
        status="ok",
        stats={
            "inserted": 1,
            "fetched_at": FINAL.isoformat(),
            "remaining": plan[1:],
            "plan": plan[1:2],
        },
    )
    write_close(engine, FIRST, FINAL, 11)
    write_close(engine, SECOND, FINAL, 12)
    if not missing_tail:
        write_close(engine, THIRD, FINAL, 13)

    consumer._publish_routine_close(engine, cast(Redis, sse), successor, FINAL)
    assert frames(sse) == [status_frame("partial" if missing_tail else "fresh", FINAL)]
    if missing_tail:
        sse.set.assert_not_called()
