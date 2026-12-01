"""首批限额使用隔离 PG、虚构证券、假 Redis 和逐笔记录的假传输。"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.cli import daily_bars_backfill as cli
from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress
from app.marketdata import daily_bars_outbox as intents
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.workers import jobs
from sqlalchemy import insert, select, update

from tests.backend.unit.test_daily_bars_consumer_c2 import GRANT, install_halt_clear
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_daily_bars_time_gate_c2 import Redis

DAY = dt.date(2026, 12, 1)
NOW = dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC)
CODES = ["999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH"]


@pytest.fixture
def first_batch(c2_world, monkeypatch):  # noqa: F811 - pytest injects the imported fixture.
    world = c2_world
    world.grant = replace(GRANT, start=NOW - dt.timedelta(days=2), end=NOW + dt.timedelta(hours=3))
    world.settings = SimpleNamespace(daily_bars_source="mairui")
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))

    monkeypatch.setattr(bars, "daily_universe", lambda *_: CODES)
    monkeypatch.setattr(cli, "daily_universe", lambda *_: CODES)
    monkeypatch.setattr(bars, "read_daily_bars_grant", lambda **_: world.grant)
    monkeypatch.setattr(jobs, "_engine", lambda _: world.engine)
    monkeypatch.setattr(intents, "utcnow", lambda: NOW)
    monkeypatch.setattr(
        jobs, "dt", SimpleNamespace(UTC=dt.UTC, datetime=SimpleNamespace(now=lambda _: NOW)),
    )

    def transport(code, start, end):
        world.calls.append((code, start, end))
        price = Decimal(1)
        return 200, DailyBar(
            code, end, "none", price, price, price, price, price, price, price, False,
        )

    world.transport = transport
    return world


def _args(world):
    return {
        "transport": world.transport,
        "grant_reader": lambda _: world.grant,
        "clock": lambda: NOW,
        "stop": world.root / "STOP",
        "halt": world.root / "HALTED",
    }


def _tick(world):
    return consumer.tick(world.engine, **_args(world))


def _rows(world):
    with world.engine.connect() as conn:
        return conn.execute(consumer.ITEMS.order_by(outbox.c.batch_seq)).mappings().all()


def _queue(world, codes, max_calls):
    cap = {"tag": str(uuid.uuid4()), "max_calls": max_calls}
    jobs.TASKS["daily_bars_fetch"](
        world.settings, DAY.isoformat(), window_trading_days=1, batch_kind="backfill",
        codes=codes, call_cap=cap,
    )
    return cap


def _sent(world, codes):
    assert world.calls == [(code, DAY, DAY) for code in codes]


@pytest.mark.parametrize(("size", "limit", "issue"), [
    (3, 2, bars.CALL_CAP_REACHED),
    (2, 5, None),
])
def test_single_batch_stops_at_limit_or_end(first_batch, size, limit, issue):
    cap = _queue(first_batch, CODES[:size], limit)
    assert _tick(first_batch) == 1
    assert _tick(first_batch) == 0
    _sent(first_batch, CODES[:min(size, limit)])
    row, = _rows(first_batch)
    assert (row.status, row.error_code) == ("failed" if issue else "done", issue)
    assert row.stats["call_cap"] == cap
    assert row.stats["reserved"] == row.stats["settled"] == min(size, limit)
    assert (bars.CALL_CAP_REACHED in row.stats["issues"]) == bool(issue)
    assert row.stats["inserted"] == min(size, limit)
    assert not (first_batch.root / "HALTED").exists()


@pytest.mark.parametrize(("batch_limit", "limit"), [(2, 3), (2, 4)])
def test_child_inherits_cap_and_never_starts_a_third_batch(first_batch, monkeypatch, batch_limit, limit):
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", batch_limit)
    cap = _queue(first_batch, CODES, limit)
    assert _tick(first_batch) == 1
    first, second = _rows(first_batch)
    assert (first.status, second.status, second.batch_seq) == ("done", "pending", 1)
    assert first.stats["call_cap"] == second.stats["call_cap"] == cap
    assert _tick(first_batch) == 1
    assert _tick(first_batch) == 0
    _sent(first_batch, CODES[:limit])
    first, second = _rows(first_batch)
    assert second.error_code == bars.CALL_CAP_REACHED
    assert first.stats["reserved"] + second.stats["reserved"] == limit


def test_exhausted_resume_marker_cannot_enqueue_child(first_batch, monkeypatch):
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 2)
    _queue(first_batch, CODES, 2)
    row, = _rows(first_batch)
    assert consumer.process(first_batch.engine, row.id, **_args(first_batch)) == "done"
    with first_batch.engine.begin() as conn:
        # Simulate a marker committed by a stopped worker before the resume check.
        conn.execute(update(outbox).values(error_code=consumer.RESUME_PENDING))
    assert _tick(first_batch) == 0
    row, = _rows(first_batch)
    assert row.error_code == bars.CALL_CAP_REACHED
    _sent(first_batch, CODES[:2])


def test_unsent_reservation_is_released(first_batch, monkeypatch):
    cap = _queue(first_batch, CODES[:2], 1)
    monkeypatch.setattr(egress, "lease_is_valid", lambda *_: False)
    assert _tick(first_batch) == 1
    _sent(first_batch, [])
    row, = _rows(first_batch)
    assert row.attempted_at is None and row.stats["reserved"] == row.stats["settled"] == 0
    with first_batch.engine.connect() as conn:
        assert recovery.cap_available(
            conn, cap["tag"], cap["max_calls"], additional=1, scope="call_cap",
        )


def test_first_batch_suppresses_proven_listed_tail_and_b6_frozen_rows(first_batch, monkeypatch):
    install_halt_clear(first_batch.engine)
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 1)
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: CODES)
    old_day = DAY - dt.timedelta(days=1)
    first_day = dt.date(2026, 11, 16)
    with first_batch.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=old_day, is_open=True))
        for seq, offset in enumerate((0, 1, 2, 3, 4, 5, 8, 10, 11)):
            old = dt.datetime.combine(first_day + dt.timedelta(days=offset), NOW.time(), dt.UTC)
            old_grant = replace(
                first_batch.grant, start=old - dt.timedelta(hours=1), end=old + dt.timedelta(hours=1),
            )
            # Give each old intent its own creation-time grant, without storing a credential.
            intents.enqueue(
                conn, trade_date=old.date(), batch_kind="backfill", window_trading_days=1,
                batch_seq=seq, universe="listed_sh_sz", now=old,
                grant_reader=lambda _, grant=old_grant: grant,
            )
        target_seq = 9
        intents.enqueue(
            conn, trade_date=old_day, batch_kind="backfill", window_trading_days=1,
            batch_seq=target_seq, now=NOW - dt.timedelta(days=1),
            grant_reader=lambda _: first_batch.grant,
        )
        target = conn.scalar(update(outbox).where(outbox.c.batch_seq == target_seq)
                             .values(status="halted").returning(outbox.c.id))
        assert conn.exec_driver_sql(
            "SELECT ops.daily_bars_halt_clear(%s, %s, 9)", ("fictional-first-batch", target),
        ).scalar_one() == "cleared"
        intents.enqueue(
            conn, trade_date=old_day, batch_kind="backfill", window_trading_days=1,
            batch_seq=10, universe="listed_sh_sz", now=NOW - dt.timedelta(days=1),
            grant_reader=lambda _: first_batch.grant,
        )
        prior_run = conn.scalar(update(outbox).where(outbox.c.batch_seq == 10).values(
            status="failed", attempted_at=NOW - dt.timedelta(days=1),
            error_code="daily_bars_batch_expired",
        ).returning(outbox.c.pipeline_run_id))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == prior_run).values(
            stats=pipeline_runs.c.stats.concat({
                "plan": [[code, str(old_day), str(old_day)] for code in CODES[-2:]],
                "reserved": 1, "settled": 1,
            }),
        ))

    old_rows = _rows(first_batch)
    assert len(old_rows) == 11
    assert sum(r.error_code == "daily_bars_halt_clear_frozen" for r in old_rows) == 9
    cap = _queue(first_batch, CODES[:4], 3)
    first = next(r for r in _rows(first_batch) if r.stats.get("call_cap") == cap)
    args = _args(first_batch)
    scan_args = {key: args[key] for key in ("grant_reader", "clock", "stop", "halt")}
    assert consumer.enqueue_listed_gaps(first_batch.engine, **scan_args) == 0
    assert consumer.process(first_batch.engine, first.id, continue_batches=True, **args) == "done"
    assert next(r for r in _rows(first_batch) if r.id == first.id).error_code == consumer.RESUME_PENDING
    assert consumer.enqueue_listed_gaps(first_batch.engine, **scan_args) == 0
    client = Redis()
    assert consumer.tick(first_batch.engine, redis_client=client, **args) == 1
    assert consumer.tick(first_batch.engine, redis_client=client, **args) == 1
    assert client.delayed == {}
    _sent(first_batch, CODES[:3])
    after = _rows(first_batch)
    assert [r for r in after if r.stats.get("call_cap") != cap] == old_rows
    assert len(after) == len(old_rows) + 3
    # Once the first batch ends, exactly the proven old listed tail is eligible again.
    assert consumer.enqueue_listed_gaps(first_batch.engine, **scan_args) == 1
    outstanding = [r for r in _rows(first_batch) if r.status == "pending"]
    assert len(outstanding) == 1 and outstanding[0].trade_date == old_day
    assert outstanding[0].stats["remaining"] == [[CODES[-1], str(old_day), str(old_day)]]


@pytest.mark.parametrize(("body", "flags"), [
    ("999991.BJ\n", []),
    ("invalid\n", []),
    ("# blank\n", []),
    ("999991.SH\n", ["--universe", "listed-sh-sz"]),
    ("999991.SH\n", ["--codes", "999992.SH"]),
])
def test_cli_rejects_invalid_or_conflicting_file(tmp_path, body, flags):
    codes_file = tmp_path / "codes.txt"
    codes_file.write_text(body, encoding="utf-8")
    assert cli.main([
        "--start", str(DAY), "--end", str(DAY), "--codes-file", str(codes_file), *flags,
    ], now=NOW) == 1


@pytest.mark.parametrize("flags", [
    ["--start", str(DAY), "--end", str(DAY), "--max-calls", "2"],
    ["--start", "2026-11-30", "--end", str(DAY), "--codes", CODES[0], "--max-calls", "2"],
    ["--years", "1", "--codes", CODES[0], "--max-calls", "2"],
    ["--start", str(DAY), "--end", str(DAY), "--codes", CODES[0], "--max-calls", "0"],
])
def test_cli_requires_positive_cap_explicit_list_and_single_day(flags):
    assert cli.main(flags, now=NOW) == 1


@pytest.mark.parametrize("cap", [
    None,
    {},
    {"tag": "invalid", "max_calls": 2},
    {"tag": str(uuid.UUID(int=1)), "max_calls": True},
    {"tag": str(uuid.UUID(int=1)), "max_calls": 0},
    {"tag": str(uuid.UUID(int=1)), "max_calls": "2"},
])
def test_worker_rejects_malformed_payload_before_accessing_db(monkeypatch, cap):
    monkeypatch.setattr(jobs, "_engine", lambda _: pytest.fail("invalid cap reached DB"))
    with pytest.raises(ValueError, match="call_cap"):
        jobs.TASKS["daily_bars_fetch"](
            SimpleNamespace(daily_bars_source="mairui"), str(DAY), window_trading_days=1,
            batch_kind="backfill", codes=CODES, call_cap=cap,
        )


def test_cli_file_dry_run_and_apply_through_worker(first_batch, capsys):
    filename = first_batch.root / "codes.txt"
    filename.write_text(f"# fictional only\n{CODES[2]} # note\n\n{CODES[0]}\n{CODES[2]}\n")
    args = ["--start", str(DAY), "--end", str(DAY), "--codes-file", str(filename), "--max-calls", "1"]
    redis = Redis()
    redis.rpop = lambda _: redis.queued.pop() if redis.queued else None
    locks = {}
    redis.set = lambda key, token, **_: locks.setdefault(key, token.encode()) is not None
    redis.get = locks.get
    redis.delete = locks.pop
    with first_batch.engine.connect() as conn:
        assert conn.scalar(select(outbox.c.id)) is None
    assert cli.main(args, now=NOW, settings=first_batch.settings, redis_client=redis) == 0
    printed = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line)
    assert printed["estimated_calls"] == "2" and printed["capped_calls"] == printed["max_calls"] == "1"
    assert uuid.UUID(printed["call_cap_tag"]).version == 4
    assert not redis.queued and not _rows(first_batch)

    assert cli.main([*args, "--apply"], now=NOW, settings=first_batch.settings, redis_client=redis) == 0
    output = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line)
    raw, = redis.queued
    payload = json.loads(raw)["args"]
    assert payload == {
        "trade_date": str(DAY), "window_trading_days": 1, "batch_kind": "backfill",
        "codes": [CODES[0], CODES[2]],
        "call_cap": {"max_calls": 1, "tag": output["call_cap_tag"]},
    }
    assert jobs.worker_tick(first_batch.settings, client=redis) == [("daily_bars_fetch", "ok")]
    row, = _rows(first_batch)
    assert row.stats["call_cap"] == payload["call_cap"]
    assert row.status == "pending" and _tick(first_batch) == 1
    _sent(first_batch, [CODES[0]])


def test_cli_dry_run_excludes_ready_bars_and_keeps_future_bars_in_estimate(first_batch, capsys):
    price = Decimal(1)
    with first_batch.engine.begin() as conn:
        for code, stamp in (
            (CODES[0], NOW - dt.timedelta(minutes=1)),
            (CODES[1], NOW + dt.timedelta(minutes=1)),
            (CODES[2], NOW - dt.timedelta(hours=4)),
        ):
            bar = DailyBar(
                code, DAY, "none", price, price, price, price, price, price, price, False,
            )
            written = upsert_daily_bars(
                conn, DailyBarsResult(bars=(bar,)), source="mairui",
                licence_id=first_batch.grant.licence_id, fetched_at=stamp,
            )
            assert written.inserted == 1
    assert cli.main([
        "--start", str(DAY), "--end", str(DAY), "--codes", ",".join(CODES[:3]),
        "--max-calls", "5",
    ], now=NOW, settings=first_batch.settings) == 0
    output = capsys.readouterr().out
    assert "securities=3\n" in output
    assert "estimated_calls=2\n" in output and "capped_calls=2\n" in output


def test_relatch_blocks_capped_first_batch_tick_and_process(first_batch):
    install_halt_clear(first_batch.engine)
    _queue(first_batch, CODES[:1], 1)
    older, = _rows(first_batch)
    with first_batch.engine.begin() as conn:
        conn.execute(update(outbox).where(outbox.c.id == older.id).values(status="done"))
        assert conn.exec_driver_sql(
            "SELECT ops.daily_bars_halt_relatch(%s, %s, %s)",
            ("fictional-relatch-before-first-batch", older.id, "manual_stop"),
        ).scalar_one() == "relatched"
    cap = _queue(first_batch, CODES[:2], 2)
    before = _rows(first_batch)
    pending = next(r for r in before if r.stats["call_cap"] == cap)
    assert _tick(first_batch) == 0
    assert consumer.process(first_batch.engine, pending.id, **_args(first_batch)) == "halted"
    assert first_batch.calls == [] and _rows(first_batch) == before
