"""一次性隔离 PostgreSQL 中的虚构行情和证书状态，外部 I/O 使用替身。"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from app.cli import __main__ as cli
from app.config import Settings
from app.db.tables.accounts import accounts
from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import egress
from app.ingest.daily_bars_plan import backfill_start_blocked
from app.ingest.daily_bars_schedule import delayed_until
from app.marketdata import close_recon
from app.marketdata.close_recon import BEIJING, run_close_recon
from app.marketdata.close_recon_alert import close_recon_alerts
from app.workers import jobs
from sqlalchemy import Connection, Row, delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit import test_daily_bars_recover_plan as recovery_plan
from tests.backend.unit.test_daily_bars_source_impl_a_t_t72 import _MemRedis

c2_world = c2.world
DAY, OWNER, LICENCE = c2.DAY, c2.OWNER, c2.LID
CODES = [f"60000{i}.SH" for i in range(1, 9)]
STEP = "daily_bars.close_recon"


def at(hour: int, minute: int = 0, second: int = 0, day: dt.date = DAY) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute, second), BEIJING)


def add_codes(
    world: SimpleNamespace, codes: list[str], owner: uuid.UUID = OWNER
) -> None:
    with world.engine.begin() as conn:
        for code in codes:
            if (
                conn.scalar(select(securities.c.code).where(securities.c.code == code))
                is None
            ):
                conn.execute(
                    insert(securities).values(
                        code=code,
                        exchange=code[-2:],
                        type="stock",
                        name="虚构",
                        listing_status="listed",
                    )
                )
        conn.execute(
            insert(watchlist_items),
            [{"user_id": owner, "security_code": code} for code in codes],
        )


def add_bars(
    world: SimpleNamespace,
    codes: list[str],
    fetched_at: dt.datetime,
    **overrides: object,
) -> None:
    # 仅给隔离库造虚构夹具，含正常写入口会拦截的行。
    row = {
        "trade_date": DAY,
        "adj_type": "none",
        "open": 10,
        "high": 12,
        "low": 9,
        "close": 11,
        "is_suspended": False,
        "source": "mairui",
        "source_licence_id": LICENCE,
        "fetched_at": fetched_at,
        **overrides,
    }
    with world.engine.begin() as conn:
        conn.execute(insert(daily_bars), [dict(row, code=code) for code in codes])


def _halt_state(paths: tuple[Path, ...]) -> list[tuple[bytes, int, int]]:
    return [
        (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_ino)
        for path in paths
    ]


@pytest.fixture
def world(
    c2_world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SimpleNamespace]:
    state = c2_world
    with state.engine.begin() as conn:
        for table in (accounts, watchlist_items, securities):
            table.create(conn)
    state.settings = Settings.model_construct(app_env="test")
    state.redis = _MemRedis()
    monkeypatch.setattr(jobs, "_engine", lambda _: state.engine)
    monkeypatch.setattr(jobs, "_redis", lambda _: state.redis)

    blocked = Mock(side_effect=AssertionError("对账发起了 HTTP 请求"))
    monkeypatch.setattr(egress, "mairui_get", blocked)
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    push = Mock(wraps=state.redis.lpush)
    delayed = Mock(side_effect=AssertionError("对账写入了延迟队列"))
    stream = Mock(side_effect=AssertionError("对账写入了 Redis 流"))
    monkeypatch.setattr(state.redis, "lpush", push)
    monkeypatch.setattr(state.redis, "zadd", delayed, raising=False)
    monkeypatch.setattr(state.redis, "xadd", stream, raising=False)

    halt_paths = tuple(
        state.root / getattr(fetcher, key).name for key in ("HALT", "ROUTINE_HALT")
    )
    for attr, path in zip(("HALT", "ROUTINE_HALT"), halt_paths, strict=True):
        path.write_bytes(b"synthetic halt")
        monkeypatch.setattr(fetcher, attr, path)
    before_halt = _halt_state(halt_paths)
    pause_key = state.settings.ingest_paused_key
    state.redis.set(pause_key, "synthetic pause")
    yield state
    assert _halt_state(halt_paths) == before_halt
    assert state.redis.get(pause_key) == b"synthetic pause"
    assert all(
        key == jobs.QUEUE_KEY and json.loads(body)["task"] == STEP
        for key, body in (call.args for call in push.call_args_list)
    )
    delayed.assert_not_called()
    stream.assert_not_called()
    blocked.assert_not_called()


@contextmanager
def unchanged_market(world: SimpleNamespace) -> Iterator[None]:
    def snapshot() -> tuple[list[Row[Any]], list[Row[Any]]]:
        with world.engine.connect() as conn:
            bars = conn.execute(
                select(daily_bars).order_by(
                    daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.adj_type
                )
            ).all()
            return list(bars), list(conn.execute(select(outbox).order_by(outbox.c.id)))

    before = snapshot()
    try:
        yield
    finally:
        assert snapshot() == before


def run(
    world: SimpleNamespace, slot: str = "17:40", now: dt.datetime | None = None
) -> int:
    with unchanged_market(world):
        return run_close_recon(world.engine, DAY, slot, now or at(17, 40))


def runs(world: SimpleNamespace) -> list[Row[Any]]:
    with world.engine.connect() as conn:
        return list(
            conn.execute(
                select(pipeline_runs)
                .where(pipeline_runs.c.step == STEP)
                .order_by(
                    pipeline_runs.c.stats["slot"].astext,
                    pipeline_runs.c.stats["user_id"].astext,
                )
            )
        )


def test_first_check_and_recheck(
    world: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    add_codes(world, CODES)
    add_bars(world, CODES[:6], at(17, 30))
    with caplog.at_level(logging.WARNING):
        assert run(world) == 1
    gap = CODES[6:]
    (first,) = runs(world)
    assert (first.kind, first.step, first.run_date) == ("daily_batch", STEP, DAY)
    assert (first.status, first.error, first.finished_at) == (
        "partial",
        None,
        at(17, 40).astimezone(dt.UTC),
    )
    assert first.stats == {
        "user_id": str(OWNER),
        "slot": "17:40",
        "checked_at": at(17, 40).isoformat(),
        "expected": 8,
        "present": 6,
        "missing": gap,
        "suspended": [],
        "bj_gate": [],
        "unavailable": None,
        "first_missing": None,
        "filled": [],
        "still_missing": [],
    }
    # CI 装有日志脱敏过滤器，纯数字的用户前缀会被替换为 ***（app.common.logging）。
    (gap_log,) = caplog.messages
    user = re.escape(str(OWNER)[:8])
    assert re.fullmatch(
        rf"daily_bars_close_recon_gap trade_date={DAY} slot=17:40 user=(?:{user}|\*\*\*) "
        "expected=8 present=6 missing=2",
        gap_log,
    )

    add_bars(world, gap, at(17, 50))
    assert run(world, "19:00", at(19)) == 1
    first_after, second = runs(world)
    assert first_after == first
    assert second.status == "ok"
    assert second.error is None
    assert second.stats == {
        **first.stats,
        "slot": "19:00",
        "checked_at": at(19).isoformat(),
        "present": 8,
        "missing": [],
        "first_missing": gap,
        "filled": gap,
    }


def test_same_user_day_slot_is_idempotent(world: SimpleNamespace) -> None:
    add_codes(world, CODES[:1])
    assert run(world) == 1
    first = runs(world)
    assert run(world, now=at(17, 41)) == 0
    assert len(first) == 1
    assert runs(world) == first


def test_close_cutoff_is_strict_and_check_time_is_inclusive(
    world: SimpleNamespace,
) -> None:
    add_codes(world, CODES[:5])
    times = (at(14, 59, 59), at(15), at(15, 0, 1), at(17, 40), at(17, 40, 1))
    for code, stamp in zip(CODES[:5], times, strict=True):
        add_bars(world, [code], stamp)
    assert run(world) == 1
    (first,) = runs(world)
    assert first.stats["missing"] == [*CODES[:3], CODES[4]]
    assert first.stats["early_not_final"] == list(CODES[1:3])
    assert first.stats["present"] == 1


def test_other_trade_dates_do_not_count(world: SimpleNamespace) -> None:
    add_codes(world, CODES[:2])
    for code, offset in zip(CODES[:2], (-1, 1), strict=True):
        add_bars(world, [code], at(17), trade_date=DAY + dt.timedelta(days=offset))
    assert run(world) == 1
    (row,) = runs(world)
    assert row.stats["missing"] == CODES[:2]
    assert row.stats["present"] == 0


def test_mairui_close_is_visible_to_its_licence_owner(world: SimpleNamespace) -> None:
    other_owner, other_licence = uuid.UUID(int=821), uuid.UUID(int=822)
    with world.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=other_owner,
                username="synthetic_other",
                password_hash="unusable",
                status="approved",
                role="user",
            )
        )
        conn.execute(
            text(
                "INSERT INTO app.user_data_licence_status(id,user_id,status) "
                "VALUES (:id,:owner,'active')"
            ),
            {"id": other_licence, "owner": other_owner},
        )
    add_codes(world, CODES[:1])
    add_codes(world, CODES[:1], other_owner)
    add_bars(world, CODES[:1], at(17, 20), source_licence_id=other_licence)
    assert run(world) == 2
    first, other = runs(world)
    assert (first.stats["user_id"], first.status, first.stats["missing"]) == (
        str(OWNER),
        "partial",
        CODES[:1],
    )
    assert (other.stats["user_id"], other.status, other.stats["present"]) == (
        str(other_owner),
        "ok",
        1,
    )


def test_suspension_and_bj_gate_are_not_gaps(world: SimpleNamespace) -> None:
    bj = "830991.BJ"
    add_codes(world, [*CODES[:2], bj])
    add_bars(world, CODES[:1], at(14), is_suspended=True, close=None)
    add_bars(world, CODES[1:2], at(18), is_suspended=True, close=None)
    assert run(world) == 1
    (row,) = runs(world)
    assert row.stats["suspended"] == CODES[:1]
    assert row.stats["bj_gate"] == [bj]
    assert row.stats["missing"] == CODES[1:2]
    assert row.stats["expected"] == 3
    assert row.stats["present"] == 0


def test_recheck_keeps_unfilled_invalid_bars_as_gaps(world: SimpleNamespace) -> None:
    add_codes(world, CODES[:3])
    assert run(world) == 1
    for code, overrides in zip(
        CODES[:3],
        ({"open": None}, {"adj_type": "qfq"}, {"source": "tdx_local"}),
        strict=True,
    ):
        add_bars(world, [code], at(17, 50), **overrides)
    assert run(world, "19:00", at(19)) == 1
    _, second = runs(world)
    assert second.status == "partial"
    assert second.stats["present"] == 0
    assert second.stats["first_missing"] == second.stats["still_missing"] == CODES[:3]
    assert second.stats["filled"] == []


def test_unavailable_licence_skips_with_universe_count(world: SimpleNamespace) -> None:
    add_codes(world, CODES[:1])
    add_bars(world, CODES[:1], at(17, 30))
    with world.engine.begin() as conn:
        conn.execute(
            text("UPDATE app.user_data_licence_status SET paused_until = :until"),
            {"until": at(20)},
        )
    assert run(world, "19:00", at(19)) == 1
    (row,) = runs(world)
    assert row.status == "skipped"
    assert row.error == row.stats["unavailable"] == "licence_unavailable"
    assert row.stats["expected"] == 1
    assert row.stats["present"] == 0
    assert row.stats["missing"] == []
    assert row.stats["first_missing"] is None


def test_closed_day_is_not_queued_or_recorded(world: SimpleNamespace) -> None:
    with world.engine.begin() as conn:
        conn.execute(update(trading_calendar).values(is_open=False))
    with unchanged_market(world):
        assert jobs.slot_jobs(world.settings, at(17, 40)) == []
        assert jobs.slot_jobs(world.settings, at(19)) == []
    assert run(world) == 0
    assert runs(world) == []


def test_beat_and_worker_run_without_opening_management_page(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_codes(world, CODES[:1])
    add_bars(world, CODES[:1], at(17, 30))
    # 模拟此交易日 17:30 已排过分析，保留与 17:40 重叠的既有窗口。
    world.redis.set(f"{jobs.SLOT_PREFIX}{jobs.ANALYZE}:{DAY:%Y%m%d}:1730", 1)
    with unchanged_market(world):
        assert [
            task for task, _, _ in jobs.slot_jobs(world.settings, at(17, 39, 59))
        ] == [
            jobs.ANALYZE,
            jobs.REPORT,
        ]
        assert jobs.slot_jobs(world.settings, at(17, 45)) == []
        assert jobs.beat_slots(world.settings, client=world.redis, now=at(17, 46)) == []
        assert jobs.slot_jobs(world.settings, at(19, 5)) == []
        for stamp, slot in ((at(17, 40, 30), "17:40"), (at(19, 1), "19:00")):
            monkeypatch.setattr(
                jobs, "_now", lambda stamp=stamp: stamp.astimezone(dt.UTC)
            )
            assert jobs.beat_slots(world.settings, client=world.redis, now=stamp) == [
                STEP
            ]
            assert jobs.beat_slots(world.settings, client=world.redis, now=stamp) == []
            (queued,) = world.redis.lrange(jobs.QUEUE_KEY, 0, -1)
            body = json.loads(queued)
            assert (body["task"], body["args"]) == (
                STEP,
                {"trade_date": DAY.isoformat(), "slot": slot},
            )
            assert jobs.worker_tick(world.settings, client=world.redis) == [
                (STEP, "ok")
            ]
            row = runs(world)[-1]
            assert row.stats["slot"] == slot
            assert row.stats["checked_at"] == stamp.isoformat()
            assert row.finished_at == stamp.astimezone(dt.UTC)
            assert row.status == "ok"
        assert len(runs(world)) == 2


def test_unknown_calendar_is_queued_and_recorded(world: SimpleNamespace) -> None:
    add_codes(world, CODES[:1])
    with world.engine.begin() as conn:
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == DAY))
    with unchanged_market(world):
        assert jobs.beat_slots(world.settings, client=world.redis, now=at(17, 40)) == [
            STEP
        ]
    assert run(world) == 1
    (row,) = runs(world)
    assert row.status == "skipped"
    assert row.error == row.stats["unavailable"] == "calendar_unknown"
    assert row.stats["expected"] == row.stats["present"] == 0
    assert row.stats["missing"] == []


def test_invalid_slot_is_rejected(world: SimpleNamespace) -> None:
    with pytest.raises(ValueError, match="invalid close recon slot"):
        run(world, "17:30")
    assert runs(world) == []


@pytest.mark.parametrize(
    ("hour", "minute", "offset"), [(17, 40, 0), (17, 40, 299), (19, 0, 0), (19, 0, 299)]
)
def test_close_recon_beat_window_boundaries_without_http(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    hour: int,
    minute: int,
    offset: int,
) -> None:
    start = at(hour, minute)
    now = start + dt.timedelta(seconds=offset)
    last = start + dt.timedelta(seconds=299)
    slot = start.strftime("%H:%M")
    monkeypatch.setattr(jobs, "_now", lambda: now.astimezone(dt.UTC))
    add_codes(world, c2.CODES)
    # 17:30 的分析已排过，避免和首检窗口重叠时再次入队。
    world.redis.set(f"{jobs.SLOT_PREFIX}{jobs.ANALYZE}:{DAY:%Y%m%d}:1730", 1)
    with unchanged_market(world):
        for outside in (
            start - dt.timedelta(seconds=1),
            start + dt.timedelta(minutes=5),
        ):
            assert (
                jobs.beat_slots(world.settings, client=world.redis, now=outside) == []
            )
        assert jobs.beat_slots(world.settings, client=world.redis, now=now) == [STEP]
        assert jobs.beat_slots(world.settings, client=world.redis, now=last) == []
        (queued,) = world.redis.lrange(jobs.QUEUE_KEY, 0, -1)
        assert json.loads(queued)["args"] == {"trade_date": str(DAY), "slot": slot}
        assert jobs.worker_tick(world.settings, client=world.redis) == [(STEP, "ok")]
    (row,) = runs(world)
    assert (row.run_date, row.stats["slot"], row.finished_at) == (DAY, slot, now)
    assert (row.stats["user_id"], row.status, row.stats["missing"]) == (
        str(OWNER),
        "partial",
        c2.CODES,
    )


def _database_rows(world: SimpleNamespace) -> dict[tuple[str, str], list[str]]:
    with world.engine.connect() as conn:
        # 扩展的后台任务可能独立于对账更新系统表。
        tables = conn.execute(
            text("""
                SELECT ns.nspname, tbl.relname
                FROM pg_catalog.pg_class AS tbl
                JOIN pg_catalog.pg_namespace AS ns ON ns.oid = tbl.relnamespace
                WHERE tbl.relkind IN ('r', 'p')
                  AND left(ns.nspname, 3) <> 'pg_'
                  AND ns.nspname <> 'information_schema'
                  AND NOT EXISTS (
                      SELECT 1 FROM pg_catalog.pg_depend AS dep
                      WHERE dep.classid = 'pg_catalog.pg_class'::regclass
                        AND dep.objid = tbl.oid
                        AND dep.refclassid = 'pg_catalog.pg_extension'::regclass
                        AND dep.deptype = 'e'
                  )
            """)
        ).all()
        quote = conn.dialect.identifier_preparer.quote_identifier
        return {
            (schema, table): list(
                conn.scalars(
                    text(
                        f"SELECT to_jsonb(t)::text FROM {quote(schema)}.{quote(table)} "
                        "AS t ORDER BY 1"
                    )
                )
            )
            for schema, table in tables
        }


def test_first_recon_never_fetches_or_writes_ingest_state(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = c2.CODES
    add_codes(world, codes)
    add_bars(world, codes[:1], at(17, 30))
    # 独立的 17:30 分析和报告意图已由当班调度持久化。
    for task in (jobs.ANALYZE, jobs.REPORT):
        jobs.record_intent(world.settings, task, str(DAY))
    world.redis.set(f"{jobs.SLOT_PREFIX}{jobs.ANALYZE}:{DAY:%Y%m%d}:1730", 1)
    assert fetcher.HALT.is_file() and fetcher.ROUTINE_HALT.is_file()
    assert world.redis.get(world.settings.ingest_paused_key) == b"synthetic pause"
    before = _database_rows(world)

    monkeypatch.setattr(jobs, "_now", lambda: at(17, 40).astimezone(dt.UTC))
    assert jobs.beat_slots(world.settings, client=world.redis, now=at(17, 40)) == [STEP]
    assert jobs.worker_tick(world.settings, client=world.redis) == [(STEP, "ok")]
    assert world.redis.lrange(jobs.QUEUE_KEY, 0, -1) == []
    # world 还逐次核对入队类型，并断言延迟队列、流和 HTTP 从未被写入或调用。
    (row,) = runs(world)
    assert (row.run_date, row.status, row.stats["missing"]) == (
        DAY,
        "partial",
        codes[1:],
    )
    assert (row.stats["user_id"], row.stats["slot"]) == (str(OWNER), "17:40")
    after = _database_rows(world)
    pipeline = after["app", "pipeline_runs"]
    (added,) = (value for value in pipeline if json.loads(value)["id"] == str(row.id))
    pipeline.remove(added)
    assert after == before


def test_program_window_does_not_block_read_only_recon(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    # 午后回填保护截至 14:57，傍晚为 [17:00, 17:45)；
    # 22:45 起由最晚启动守卫拦截，延迟函数本身不处理这一边界。
    with world.engine.connect() as conn:
        for now, until, blocked in (
            (at(14, 56, 59), at(14, 57), False),
            (at(14, 57), None, False),
            (at(14, 59, 59), None, False),
            (at(15), None, False),
            (at(16, 59, 59), None, False),
            (at(17), at(17, 45), False),
            (at(17, 44, 59), at(17, 45), False),
            (at(17, 45), None, False),
            (at(22, 44, 59), None, False),
            (at(22, 45), None, True),
        ):
            assert delayed_until(conn, now, "backfill", None) == until, now
            assert backfill_start_blocked(now) == blocked, now
        assert delayed_until(conn, at(17, 40), "backfill", None) == at(17, 45)

    day = recovery_plan.DAY
    now = at(17, 40, day=day)
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=day, is_open=True))
    add_codes(world, c2.CODES)
    recovery_plan._enqueue(
        world,
        replace(
            world.grant, start=recovery_plan.CREATED, end=now + dt.timedelta(hours=1)
        ),
    )

    def dry_run() -> str:
        before = c2.facts(world)
        assert (
            cli.COMMANDS["daily-bars-recover"](
                ["--trade-date", str(day)], now=now, settings=world.settings
            )
            == 0
        )
        assert c2.facts(world) == before
        assert world.redis.lrange(jobs.QUEUE_KEY, 0, -1) == []
        return capsys.readouterr().out

    report = dry_run()
    assert {
        "dry-run",
        "requested_calls=2",
        "window_issue=open-day 17:00-17:45 Beijing lock window",
    } <= set(report.splitlines())
    with unchanged_market(world):
        assert run_close_recon(world.engine, day, "17:40", now) == 1
    (row,) = runs(world)
    assert (row.status, row.stats["checked_at"], row.stats["missing"]) == (
        "partial",
        now.isoformat(),
        c2.CODES,
    )
    assert dry_run() == report


def test_close_recon_replayed_message_has_one_alert(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = c2.CODES
    add_codes(world, codes)
    world.redis.set(f"{jobs.SLOT_PREFIX}{jobs.ANALYZE}:{DAY:%Y%m%d}:1730", 1)
    for now, slot, detail in (
        (at(17, 40), "17:40", "收盘对账（1 人）：缺 2"),
        (at(19), "19:00", "收盘复检（1 人）：仍缺 1；17:40 缺 2，已补齐 1"),
    ):
        monkeypatch.setattr(jobs, "_now", lambda now=now: now.astimezone(dt.UTC))
        with unchanged_market(world):
            assert jobs.beat_slots(world.settings, client=world.redis, now=now) == [
                STEP
            ]
            (body,) = world.redis.lrange(jobs.QUEUE_KEY, 0, -1)
            assert jobs.worker_tick(world.settings, client=world.redis) == [
                (STEP, "ok")
            ]
            original = runs(world)
            for _ in range(2):
                world.redis.lpush(jobs.QUEUE_KEY, body)
                assert jobs.worker_tick(world.settings, client=world.redis) == [
                    (STEP, "ok")
                ]
                assert runs(world) == original
        (row,) = [row for row in original if row.stats["slot"] == slot]
        assert (row.stats["user_id"], row.run_date) == (str(OWNER), DAY)
        with world.engine.connect() as conn:
            (alert,) = [
                item for item in close_recon_alerts(conn, now) if item["key"] == STEP
            ]
        assert alert["level"] == "warning"
        assert alert["message"] == f"{DAY} {slot} {detail}"
        for private in (*codes, "synthetic_consumer", str(OWNER), str(OWNER)[:8]):
            assert private not in alert["message"]
        if slot == "17:40":
            add_bars(world, codes[:1], at(18))


def test_close_recon_calendar_aug06_to_aug08_and_weekend(
    world: SimpleNamespace,
) -> None:
    codes = [*c2.CODES, "999993.SH"]
    add_codes(world, codes)
    aug06, aug07, aug08 = (dt.date(2026, 8, day) for day in (6, 7, 8))
    friday, saturday, sunday, monday = (dt.date(2026, 8, day) for day in range(14, 18))
    open_days = (aug06, aug08, friday, monday)
    closed_days = (aug07, saturday, sunday)
    with world.engine.begin() as conn:
        conn.execute(
            insert(trading_calendar),
            [{"date": day, "is_open": True} for day in open_days]
            + [{"date": day, "is_open": False} for day in closed_days],
        )
    with unchanged_market(world):
        for day in (*open_days, *closed_days):
            for hour, minute in ((17, 40), (19, 0)):
                now = at(hour, minute, day=day)
                slot = now.strftime("%H:%M")
                recon = [
                    args
                    for task, _, args in jobs.slot_jobs(world.settings, now)
                    if task == STEP
                ]
                if day in closed_days:
                    assert recon == []
                    assert run_close_recon(world.engine, day, slot, now) == 0
                else:
                    assert recon == [{"trade_date": str(day), "slot": slot}]
        assert runs(world) == []

    for day, present in ((aug06, codes[:1]), (aug08, codes[1:2]), (friday, codes)):
        add_bars(world, present, at(17, 30, day=day), trade_date=day)
    with unchanged_market(world):
        for day in open_days:
            assert run_close_recon(world.engine, day, "17:40", at(17, 40, day=day)) == 1
    by_day = {row.run_date: row for row in runs(world)}
    assert by_day.keys() == set(open_days)
    for day, status, present, missing in (
        (aug06, "partial", 1, codes[1:]),
        (aug08, "partial", 1, [codes[0], codes[2]]),
        (friday, "ok", len(codes), []),
        (monday, "partial", 0, codes),
    ):
        row = by_day[day]
        assert (row.status, row.stats["present"], row.stats["missing"]) == (
            status,
            present,
            missing,
        )


class UnknownUniverseError(RuntimeError):
    pass


@pytest.mark.parametrize(
    "error", [UnknownUniverseError, DBAPIError], ids=["unknown_universe", "pg_query"]
)
def test_close_recon_fails_closed_when_inputs_are_unavailable(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    codes = c2.CODES
    add_codes(world, codes)
    unknown_day = DAY - dt.timedelta(days=2)
    paused_day = DAY - dt.timedelta(days=1)
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=paused_day, is_open=True))
        conn.execute(
            text("UPDATE app.user_data_licence_status SET paused_until = :until"),
            {"until": at(20, day=paused_day)},
        )

    with unchanged_market(world):
        for day in (unknown_day, paused_day):
            assert run_close_recon(world.engine, day, "17:40", at(17, 40, day=day)) == 1
        assert run_close_recon(world.engine, DAY, "17:40", at(17, 40)) == 1
    before = runs(world)
    by_day = {row.run_date: row for row in before}
    for day, reason, expected in (
        (unknown_day, "calendar_unknown", 0),
        (paused_day, "licence_unavailable", len(codes)),
    ):
        row = by_day[day]
        assert row.status == "skipped"
        assert row.error == row.stats["unavailable"] == reason
        assert row.stats["expected"] == expected
        assert row.stats["present"] == 0
        assert row.stats["missing"] == []
    first = by_day[DAY]
    assert first.status == "partial"
    assert first.stats["expected"] == len(codes)
    assert first.stats["present"] == 0
    assert first.stats["missing"] == codes
    assert all(row.stats["filled"] == [] for row in before)

    # 已有全量虚构行情，复检读取失败时仍不能写出补齐结论。
    add_bars(world, codes, at(18))
    execute = Connection.execute

    def fail_coverage(
        conn: Connection, statement: Any, *args: Any, **kwargs: Any
    ) -> Any:
        if statement.is_select and any(
            table.is_derived_from(daily_bars) for table in statement.get_final_froms()
        ):
            return execute(conn, text("SELECT 1 / 0"))
        return execute(conn, statement, *args, **kwargs)

    with unchanged_market(world), monkeypatch.context() as patch:
        if error is UnknownUniverseError:
            patch.setattr(
                close_recon, "daily_universe", Mock(side_effect=UnknownUniverseError)
            )
        else:
            patch.setattr(Connection, "execute", fail_coverage)
        with pytest.raises(error) as failure:
            run_close_recon(world.engine, DAY, "19:00", at(19))
    if isinstance(failure.value, DBAPIError):
        assert failure.value.orig.sqlstate == "22012"
    assert runs(world) == before
    with world.engine.connect() as conn:
        (alert,) = close_recon_alerts(conn, at(19, 5))
    assert alert["message"] == f"{DAY} 19:00 收盘复检漏检：后台未按时运行"


def test_recheck_skipped_after_first_gap_is_not_filled(world: SimpleNamespace) -> None:
    codes = c2.CODES
    add_codes(world, codes)
    assert run(world) == 1
    (first,) = runs(world)
    assert (first.status, first.stats["missing"]) == ("partial", codes)

    add_bars(world, codes, at(18))
    with world.engine.begin() as conn:
        conn.execute(
            text("UPDATE app.user_data_licence_status SET paused_until = :until"),
            {"until": at(20)},
        )
    assert run(world, "19:00", at(19)) == 1
    first_after, second = runs(world)
    assert first_after == first
    assert (second.run_date, second.stats["user_id"], second.stats["slot"]) == (
        DAY,
        str(OWNER),
        "19:00",
    )
    assert (second.status, second.error) == ("skipped", "licence_unavailable")
    assert second.stats["first_missing"] == codes
    assert second.stats["filled"] == []
