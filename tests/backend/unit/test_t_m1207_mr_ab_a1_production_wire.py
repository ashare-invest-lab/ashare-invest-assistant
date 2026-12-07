"""A1 acceptance against disposable PostgreSQL and namespaced Redis, with fictional bars."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import socket
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from app import bj_offline_volume
from app.cli import __main__ as cli
from app.cli import daily_bars_gaps as gaps_cli
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_bars_gapfill as gapfill
from app.ingest import daily_lists, egress
from app.marketdata import daily_bars_gaps as gaps_report
from app.marketdata import daily_bars_outbox as intents
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.workers import ingest, jobs
from sqlalchemy import delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError

from tests.backend.unit.test_daily_bars_gapfill import (
    CODES,
    DAY,
    LICENCE,
    NOW,
    OWNER,
    counts,
    polling,
    scan_result,
    seed_pending,
    sources,
    world,  # noqa: F401
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

QUOTA_WARNING = "daily_bars.gapfill.quota_unverified"


@pytest.fixture(autouse=True)
def offline_guard(monkeypatch, redis_url):
    redis_address = urlsplit(redis_url)
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    rejected = []

    def guard_socket(call):
        def checked(sock, address):
            if (
                isinstance(address, tuple)
                and address[0] in {"127.0.0.1", "::1", "localhost"}
                and address[1] == (redis_address.port or 6379)
            ):
                return call(sock, address)
            rejected.append(sock.family)
            raise AssertionError("unexpected network connection")

        return checked

    def no_external_call():
        return Mock(side_effect=AssertionError("unexpected HTTP or external process"))

    http_request = no_external_call()
    subprocess_start = no_external_call()
    shell = no_external_call()
    monkeypatch.setattr(socket.socket, "connect", guard_socket(connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard_socket(connect_ex))
    monkeypatch.setattr(http.client.HTTPConnection, "request", http_request)
    monkeypatch.setattr(subprocess, "Popen", subprocess_start)
    monkeypatch.setattr(os, "system", shell)
    yield subprocess_start, shell
    assert rejected == []
    http_request.assert_not_called()
    subprocess_start.assert_not_called()
    shell.assert_not_called()


@pytest.fixture
def local_world(world, redis_url, monkeypatch):  # noqa: F811
    w = world
    w.stop, w.halt = w.root / "STOP", w.root / "listed-halt"
    monkeypatch.setattr(fetcher, "HALT", w.halt)
    monkeypatch.setattr(fetcher, "ROUTINE_HALT", w.root / fetcher.ROUTINE_HALT.name)
    monkeypatch.setattr(daily_lists, "STOP", w.stop)
    monkeypatch.setattr(
        fetcher,
        "read_daily_bars_grant",
        lambda *, now, user_id: w.grant if user_id == OWNER else None,
    )
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "")
    days = [NOW.date() - dt.timedelta(days=offset) for offset in range(31)]
    stamp = dt.datetime.combine(days[-1], dt.time(), NOW.tzinfo)
    w.grant = replace(w.grant, start=stamp)
    with w.engine.begin() as conn:
        conn.execute(update(users).values(created_at=stamp))
        conn.execute(
            update(user_data_licences).values(created_at=stamp, status_changed_at=stamp)
        )
        conn.execute(update(watchlist_items).values(added_at=stamp))
        conn.execute(update(securities).values(list_date=stamp.date()))
        conn.execute(
            pg_insert(trading_calendar).on_conflict_do_nothing(),
            [{"date": day, "is_open": day.weekday() < 5} for day in days],
        )
    settings = Settings(
        _env_file=None,
        app_env="test",
        redis_url=redis_url,
        daily_bars_source="mairui",
        ingest_paused_key=w.key,
        ingest_heartbeat_key=f"{w.key}:heartbeat",
    )
    w.default_settings = settings
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: w.client)
    yield w
    w.client.delete(settings.ingest_heartbeat_key)


@pytest.fixture
def worker(local_world, monkeypatch):
    w = local_world
    for path in (
        "app.ingest.daily_lists.tick",
        "app.ingest.verify_licence.tick",
        "app.ingest.personal_minute_close.tick",
        "app.ingest.bj_market_close.advance",
        "app.ingest.sector_close.tick",
        "app.ingest.benchmark_close.tick",
        "app.ingest.daily_market_close.advance",
        "app.ingest.daily_history_continuation.advance",
    ):
        monkeypatch.setattr(path, Mock())
    monkeypatch.setattr(
        ingest,
        "dt",
        SimpleNamespace(
            UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: w.stamp.astimezone(tz))
        ),
    )

    def clock():
        return w.stamp

    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return w.stamp.astimezone(tz)

    monkeypatch.setattr(
        jobs,
        "dt",
        SimpleNamespace(
            UTC=dt.UTC,
            datetime=FrozenDateTime,
            timedelta=dt.timedelta,
            time=dt.time,
        ),
    )
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: w.stamp.timestamp()))
    monkeypatch.setattr(jobs, "_engine", lambda _: w.engine)
    monkeypatch.setattr(intents, "utcnow", clock)
    queue_key, delayed_key = f"{w.key}:queue", f"{w.key}:delayed"
    slot_prefix, lock_prefix = f"{w.key}:slot:", f"{w.key}:lock:"
    for attr, value in (
        ("QUEUE_KEY", queue_key),
        ("DELAYED_KEY", delayed_key),
        ("SLOT_PREFIX", slot_prefix),
        ("LOCK_PREFIX", lock_prefix),
    ):
        monkeypatch.setattr(jobs, attr, value)
    w.queue_key, w.delayed_key = queue_key, delayed_key
    zadd = w.client.zadd
    monkeypatch.setattr(
        w.client,
        "zadd",
        lambda name, *a, **kw: zadd(
            delayed_key if name == "jobs:delayed" else name, *a, **kw
        ),
    )

    tick = consumer.tick
    w.tick_results = []

    def observed_tick(engine, **kwargs):
        result = tick(
            engine, **{"clock": clock, "stop": w.stop, "halt": w.halt, **kwargs}
        )
        w.tick_results.append(result)
        return result

    monkeypatch.setattr(consumer, "tick", observed_tick)
    w.seam = Mock(wraps=daily_lists.daily_bars_seam)
    monkeypatch.setattr(daily_lists, "daily_bars_seam", w.seam)
    wake = consumer.wake_delayed
    monkeypatch.setattr(
        consumer,
        "wake_delayed",
        lambda engine, client, **kwargs: wake(
            engine, client, **{"clock": clock, "stop": w.stop, "halt": w.halt, **kwargs}
        ),
    )
    with w.engine.begin() as conn:
        conn.execute(
            delete(watchlist_items).where(watchlist_items.c.security_code != CODES[0])
        )
    yield w
    keys = list(w.client.scan_iter(match=f"{w.key}:*"))
    if keys:
        w.client.delete(*keys)


def configured(w, *, enabled, source="mairui"):
    # Pass the intended setting at the worker boundary even before Settings declares it.
    return w.default_settings.model_copy(
        update={
            "daily_bars_gapfill_enabled": enabled,
            "daily_bars_source": source,
        }
    )


def beat_routine(w, settings):
    assert jobs.beat_slots(settings, w.client, w.stamp) == [jobs.DAILY_BARS_FETCH]
    assert jobs.beat_slots(settings, w.client, w.stamp) == []
    (payload,) = map(json.loads, w.client.lrange(w.queue_key, 0, -1))
    assert payload == {
        "task": jobs.DAILY_BARS_FETCH,
        "args": {"trade_date": str(w.stamp.date())},
        "enqueued_at": int(w.stamp.timestamp()),
    }
    assert jobs.worker_tick(settings, w.client) == [(jobs.DAILY_BARS_FETCH, "ok")]
    assert jobs.worker_tick(settings, w.client) == []


def assert_routine_only(w):
    with w.engine.connect() as conn:
        rows = conn.execute(select(outbox.c.batch_kind, outbox.c.status)).all()
    assert rows == [("daily", "done")]
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[0])]
    assert w.client.llen(w.queue_key) == w.client.zcard(w.delayed_key) == 0


@pytest.mark.parametrize("explicit_off", [False, True], ids=["default", "disabled"])
def test_disabled_beat_worker_and_heartbeat_preserve_routine(
    worker, monkeypatch, explicit_off
):
    w = worker
    settings = configured(w, enabled=False) if explicit_off else w.default_settings
    assert getattr(settings, "daily_bars_gapfill_enabled", False) is False
    scan = Mock(wraps=gaps_report.scan)
    classify = Mock()
    register = Mock()
    monkeypatch.setattr(gaps_report, "scan", scan)
    monkeypatch.setattr(gapfill.GapfillInputs, "classify", classify)
    monkeypatch.setattr(consumer, "enqueue_gaps", register)
    monkeypatch.setattr(gapfill, "enqueue_gaps", register)

    w.stamp = NOW.replace(hour=17, minute=15)
    beat_routine(w, settings)
    assert counts(w) == [1, 0] and w.calls == []
    w.stamp = NOW
    ingest.write_heartbeat(settings)
    ingest.write_heartbeat(settings, maintenance=False)
    assert w.tick_results == [1, 0]
    for call in w.seam.call_args_list:
        assert call.args == (consumer.tick, w.engine)
        assert set(call.kwargs) == {
            "sender",
            "sse_client",
            "paused_check",
            "yield_history",
            "allow_history",
        }
        assert isinstance(call.kwargs["sender"], fetcher.MairuiDailyBarsSource)
        assert call.kwargs["yield_history"] is call.kwargs["allow_history"] is True
        assert call.kwargs["paused_check"]() is False
    assert_routine_only(w)
    assert json.loads(w.client.get(settings.ingest_heartbeat_key))["leader"] is True
    scan.assert_not_called()
    classify.assert_not_called()
    register.assert_not_called()


def test_closed_slot_and_duplicate_wake_never_deliver_expired_list(worker):
    w = worker
    settings = w.default_settings
    closed_day = NOW.date() + dt.timedelta(days=1)
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=closed_day, is_open=False))
    slot = NOW.replace(hour=17, minute=15)
    w.stamp = slot + dt.timedelta(days=1)
    assert jobs.beat_slots(settings, w.client, w.stamp) == []
    assert jobs.worker_tick(settings, w.client) == []
    assert counts(w) == [0, 0]

    w.stamp = slot
    with w.engine.begin() as conn:
        assert (
            intents.enqueue(
                conn,
                trade_date=DAY,
                user_id=OWNER,
                batch_kind="backfill",
                window_trading_days=1,
                universe="listed_sh_sz",
                now=w.stamp,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )
    for _ in range(2):
        consumer.wake_delayed(w.engine, w.client)
    assert w.client.zcard(w.delayed_key) == 1
    w.stamp = NOW.replace(hour=19, minute=15) + dt.timedelta(days=1)
    assert jobs.beat_slots(settings, w.client, w.stamp) == [jobs.DAILY_BARS_FETCH]
    assert jobs.beat_slots(settings, w.client, w.stamp) == []
    assert jobs.worker_tick(settings, w.client) == [(jobs.DAILY_BARS_FETCH, "expired")]
    assert counts(w) == [1, 0] and w.calls == []


def test_enabled_with_other_source_does_not_wire_gapfill(worker):
    ingest.write_heartbeat(configured(worker, enabled=True, source="off"))
    worker.seam.assert_not_called()
    assert worker.calls == [] and counts(worker) == [0, 0]


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
@pytest.mark.parametrize("maintenance", [True, False], ids=["maintenance", "poll"])
def test_enabled_worker_passes_four_dependencies_in_both_rounds(worker, maintenance):
    w = worker
    settings = configured(w, enabled=True)
    ingest.write_heartbeat(settings, maintenance=maintenance)
    (call,) = w.seam.call_args_list
    inputs = call.kwargs.get("gapfill")
    assert isinstance(inputs, gapfill.GapfillInputs), (
        "worker must pass GapfillInputs to the seam"
    )
    assert all(
        callable(fn)
        for fn in (inputs.scan, inputs.requested, inputs.paused, inputs.quota)
    )
    with w.engine.connect() as conn:
        assert inputs.requested(conn, OWNER, DAY) is None
        assert (
            inputs.quota(conn, gapfill.DailyGap(OWNER, DAY, CODES[0], LICENCE), NOW)
            is None
        )
    assert inputs.paused() is False
    w.client.set(w.key, "1")
    assert inputs.paused() is True


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
def test_enabled_maintenance_reports_missing_quota_and_continues_routine(
    worker, caplog, monkeypatch, offline_guard
):
    w = worker
    settings = configured(w, enabled=True)
    w.stamp = NOW.replace(hour=17, minute=15)
    beat_routine(w, settings)
    scan_modes = []
    classify = gapfill.GapfillInputs.classify

    def observe(self, conn, now, only=None):
        if only is None:
            scan_modes.append(
                conn.exec_driver_sql("SHOW transaction_read_only").scalar_one()
            )
        return classify(self, conn, now, only)

    monkeypatch.setattr(gapfill.GapfillInputs, "classify", observe)
    w.stamp = NOW
    with caplog.at_level("INFO"):
        ingest.write_heartbeat(settings, maintenance=False)
        assert scan_modes == []
        assert QUOTA_WARNING not in caplog.text
        assert_routine_only(w)
        ingest.write_heartbeat(settings)
    assert_routine_only(w)
    assert [guard.call_count for guard in offline_guard] == [0, 0]  # rollq/bgrollq
    assert QUOTA_WARNING in caplog.text, (
        "missing N0 proof must stop and report automatic gaps"
    )
    assert scan_modes == ["on"]


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
def test_scan_failure_does_not_cancel_routine_or_heartbeat(worker, monkeypatch, caplog):
    w = worker
    settings = configured(w, enabled=True)
    w.stamp = NOW.replace(hour=17, minute=15)
    beat_routine(w, settings)
    w.stamp = NOW
    failed_scan = Mock(side_effect=OSError("synthetic scan failure"))
    monkeypatch.setattr(gapfill.GapfillInputs, "classify", failed_scan)
    ingest.write_heartbeat(settings)
    assert_routine_only(w)
    assert w.client.get(settings.ingest_heartbeat_key)
    failed_scan.assert_called_once()
    assert "scan_failed" in caplog.text


def test_disabled_pending_auto_intent_has_no_redis_or_wire_activity(
    worker, offline_guard
):
    w = worker
    seed_pending(w)
    for _ in range(2):
        ingest.write_heartbeat(w.default_settings)
    with w.engine.connect() as conn:
        assert conn.execute(select(outbox.c.status, outbox.c.attempted_at)).one() == (
            "pending",
            None,
        )
    assert w.tick_results == [0, 0] and w.calls == []
    assert w.client.llen(w.queue_key) == w.client.zcard(w.delayed_key) == 0
    assert [guard.call_count for guard in offline_guard] == [0, 0]


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
def test_enqueue_scans_in_readonly_snapshot_and_registers_once(local_world):
    w = local_world
    seen = []
    inputs = sources(w)

    def scan(conn, now):
        mode = conn.exec_driver_sql("SHOW transaction_read_only").scalar_one()
        isolation = conn.exec_driver_sql("SHOW transaction_isolation").scalar_one()
        state = None
        try:
            with conn.begin_nested() as savepoint:
                conn.execute(
                    update(trading_calendar)
                    .where(trading_calendar.c.date == DAY)
                    .values(is_open=False)
                )
                savepoint.rollback()
        except DBAPIError as exc:
            state = exc.orig.sqlstate
        seen.append((mode, isolation, state))
        w.observations = [(OWNER, DAY, CODES[0])] * 2
        return inputs.scan(conn, now)

    wired = replace(inputs, scan=scan)
    for _ in range(2):
        gapfill.enqueue_gaps(
            w.engine,
            wired,
            grant_reader=lambda _: w.grant,
            clock=lambda: w.stamp,
            stop=w.stop,
            halt=w.halt,
        )
    assert w.calls == []
    assert seen == [("on", "repeatable read", "25006")] * 2
    assert counts(w) == [1, 0]


def seed_bar(w, code, *, day=DAY, hour=18, minute=0, licence=LICENCE, suspended=False):
    price = Decimal(8)
    bar = DailyBar(
        code,
        day,
        "none",
        price,
        price,
        price,
        price,
        price,
        Decimal(0 if suspended else 100),
        Decimal(0 if suspended else 800),
        suspended,
    )
    with w.engine.begin() as conn:
        result = upsert_daily_bars(
            conn,
            DailyBarsResult(bars=[bar]),
            source="mairui",
            licence_id=licence,
            fetched_at=dt.datetime.combine(day, dt.time(hour, minute), NOW.tzinfo),
        )
        assert result.inserted == 1


@pytest.mark.parametrize(
    "blocker",
    [
        "other_owner",
        "other_licence",
        "early",
        "ready",
        "unreadable",
        "suspension_pending",
        "bj",
        "quota_unknown",
    ],
)
def test_enqueue_excludes_ineligible_cells(local_world, blocker, monkeypatch):
    w = local_world
    code = CODES[0]
    owner = OWNER
    states = {
        "ready": ("readable", "daily_bar_readable"),
        "unreadable": ("undetermined", "daily_row_unreadable"),
        "suspension_pending": ("undetermined", "suspension_unverified"),
    }
    if blocker == "other_owner":
        owner = uuid.UUID(int=9001)
    if blocker == "other_licence":
        w.licence = uuid.UUID(int=9002)
    if blocker == "early":
        seed_bar(w, code, hour=15)
    if blocker == "ready":
        seed_bar(w, code)
    if blocker == "bj":
        code = "999995.BJ"
        monkeypatch.setattr(
            bj_offline_volume,
            "_SH",
            tuple(prefix for prefix in bj_offline_volume._SH if prefix != "999995"),
        )
        monkeypatch.setattr(
            bj_offline_volume, "_BJ", bj_offline_volume._BJ + ("999995",)
        )
        assert bj_offline_volume.market_of(code[:6]) == "BJ"
    if blocker == "quota_unknown":
        w.quota = None
    w.observations = [(owner, DAY, code)]
    if blocker in states:
        w.states[w.observations[0]] = states[blocker]
    before = counts(w)
    results = [scan_result(w), scan_result(w)]
    assert all(result.enqueued == 0 for result in results)
    assert results[0].quota_unknown == int(
        blocker in {"other_owner", "other_licence", "quota_unknown"}
    )
    assert results[0].early_not_final == int(blocker == "early")
    assert counts(w) == before and w.calls == []


def test_enqueue_preserves_original_scope_across_workers_and_execution_days(local_world):
    w = local_world
    reserved, eligible, late = CODES[:3]
    w.grant = replace(w.grant, end=NOW + dt.timedelta(days=2))
    w.requested = gapfill.OriginalRequests(
        recovery_codes=lambda owner: {reserved} if owner == OWNER else None,
        se1_day=DAY,
        se1_target=(OWNER, reserved),
        se1_ledger=w.root / "fictional-se1-sent",
        se1_receipts=w.root,
    )
    w.observations = [(OWNER, DAY, code) for code in (reserved, eligible, late)]
    ready = Barrier(2, timeout=5)

    def scan_in_worker():
        ready.wait()
        return scan_result(w).enqueued

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(scan_in_worker)
        second = workers.submit(scan_in_worker)
        assert sorted([first.result(), second.result()]) == [0, 2]
    assert scan_result(w).enqueued == 0
    assert counts(w) == [2, 0] and w.calls == []

    seed_bar(w, late)
    w.empty_response = True
    assert [polling(w), polling(w), polling(w)] == [1, 1, 0]
    assert [path for path, _ in w.calls] == [fetcher.history_path(eligible)]
    assert counts(w) == [2, 1]

    w.stamp = NOW + dt.timedelta(days=1)
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=w.stamp.date(), is_open=True))
    assert scan_result(w).enqueued == polling(w) == 0
    assert [path for path, _ in w.calls] == [fetcher.history_path(eligible)]
    assert counts(w) == [2, 1]


def assert_no_auto_work(w, inputs):
    with w.engine.connect() as conn:
        assert (
            consumer.next_daily_work(
                conn,
                mairui=True,
                clock=lambda: w.stamp,
                stop=w.stop,
                halt=w.halt,
                gapfill=inputs,
            )
            is None
        )


@pytest.mark.parametrize("clock", [dt.time(18, 59, 59), dt.time(22, 45), dt.time(23)])
def test_pending_auto_item_outside_window_stays_unsent(local_world, clock):
    w = local_world
    seed_pending(w)
    w.stamp = dt.datetime.combine(NOW.date(), clock, NOW.tzinfo)
    assert_no_auto_work(w, sources(w))
    assert polling(w) == 0
    assert w.calls == [] and counts(w) == [1, 0]


def test_pending_auto_item_with_ready_bar_uses_zero_wire(local_world):
    w = local_world
    code = CODES[0]
    seed_pending(w)
    seed_bar(w, code)
    w.observations = [(OWNER, DAY, code)]
    w.states[w.observations[0]] = ("readable", "daily_bar_readable")
    assert polling(w) == 1
    assert_no_auto_work(w, sources(w))
    assert counts(w) == [1, 1] and w.calls == []


@pytest.mark.parametrize("gate", ["HALT", "PAUSE", "STOP"])
@pytest.mark.parametrize("phase", ["plan", "reserve", "wire"])
def test_auto_gate_at_each_boundary_prevents_wire(
    local_world, monkeypatch, gate, phase
):
    w = local_world
    w.observations = [(OWNER, DAY, CODES[0])]
    seed_pending(w)
    hits = []

    def trip():
        hits.append(gate)
        if gate == "PAUSE":
            w.client.set(w.key, "1")
        else:
            (w.halt if gate == "HALT" else w.stop).touch()

    if phase == "plan":
        trip()
        assert scan_result(w).enqueued == 0
        assert_no_auto_work(w, sources(w))
    else:
        get = egress.mairui_get

        def at_boundary(*, before_send, on_transport, **kwargs):
            def reserve():
                if phase == "reserve":
                    trip()
                before_send()

            def observe(event, data):
                on_transport(event, data)
                if phase == "wire" and event == "wire":
                    trip()

            return get(before_send=reserve, on_transport=observe, **kwargs)

        monkeypatch.setattr(egress, "mairui_get", at_boundary)
    polling(w)
    assert hits == [gate]
    assert w.calls == [] and counts(w) == [1, 0]


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
def test_auto_page_crossing_cutoff_after_reservation_never_hits_wire(
    local_world, monkeypatch
):
    w = local_world
    w.observations = [(OWNER, DAY, CODES[0])]
    seed_pending(w)
    w.stamp = NOW.replace(hour=22, minute=44, second=59)
    get = egress.mairui_get
    reached = []

    def cross_after_reservation(*, on_transport, **kwargs):
        def observe(event, data):
            on_transport(event, data)
            if event == "wire":
                with w.engine.connect() as conn:
                    reached.append(conn.scalar(select(outbox.c.attempted_at)))
                w.stamp += dt.timedelta(seconds=1)

        return get(on_transport=observe, **kwargs)

    monkeypatch.setattr(egress, "mairui_get", cross_after_reservation)
    polling(w)
    assert reached == [NOW.replace(hour=22, minute=44, second=59)]
    assert w.stamp.time() == dt.time(22, 45)
    assert w.calls == [], (
        "a reserved automatic page must recheck the deadline at actual wire"
    )
    assert counts(w) == [1, 0]


@pytest.mark.parametrize("status", [103, 429, 503])
def test_trigger_page_stops_and_is_never_replayed(local_world, monkeypatch, status):
    w = local_world
    monkeypatch.setattr(egress.pacing, "_clock", lambda _: w.stamp)
    codes = CODES[:1] if status == 503 else CODES[:2]
    w.observations = [(OWNER, DAY, code) for code in codes]
    w.response_status = status
    assert scan_result(w).enqueued == len(codes)
    polling(w)
    ((first, _),) = w.calls
    pages = {fetcher.history_path(code): code for code in codes}
    assert first in pages
    triggered = pages[first]
    with w.engine.connect() as conn:
        status_before, attempted_at, stats = conn.execute(
            select(outbox.c.status, outbox.c.attempted_at, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs)
            .where(pipeline_runs.c.stats["codes_filter"][0].astext == triggered)
        ).one()
        assert status_before in {"failed", "halted"} and attempted_at == NOW
        assert stats["reserved"] == 1
        assert stats["response"]["http_status"] == status
    # With another eligible page already queued, the same-time poll must stop at the gate.
    polling(w)
    assert [path for path, _ in w.calls] == [first]
    w.stamp += dt.timedelta(minutes=10)
    w.response_status = 200
    polling(w)
    assert [path for path, _ in w.calls].count(first) == 1
    with w.engine.connect() as conn:
        assert (
            conn.scalar(
                select(outbox.c.attempted_at)
                .join_from(outbox, pipeline_runs)
                .where(pipeline_runs.c.stats["codes_filter"][0].astext == triggered)
            )
            == NOW
        )


def test_unsettled_attempt_survives_next_poll_without_replay(local_world):
    w = local_world
    seed_pending(w)
    with w.engine.begin() as conn:
        conn.execute(update(outbox).values(status="running", attempted_at=NOW))
    w.stamp += dt.timedelta(minutes=1)
    polling(w)
    with w.engine.connect() as conn:
        assert conn.execute(select(outbox.c.status, outbox.c.error_code)).one() == (
            "halted",
            "daily_bars_uncertain_attempt_no_retry",
        )
    assert w.calls == [] and counts(w) == [1, 0]


def test_restart_processes_proven_unsent_page_once(local_world):
    w = local_world
    code = CODES[0]
    w.observations = [(OWNER, DAY, code)]
    seed_pending(w)
    with w.engine.begin() as conn:
        stats = conn.scalar(select(pipeline_runs.c.stats))
        stats.update(plan=[[code, DAY.isoformat(), DAY.isoformat()]], reserved=0, settled=0)
        conn.execute(update(pipeline_runs).values(stats=stats))
        conn.execute(update(outbox).values(status="running"))
    w.engine.dispose()
    w.stamp += dt.timedelta(minutes=1)
    polling(w)
    assert polling(w) == 0
    with w.engine.connect() as conn:
        status, error = conn.execute(select(outbox.c.status, outbox.c.error_code)).one()
        stats = conn.scalar(select(pipeline_runs.c.stats))
    assert (status, error) == ("done", None)
    assert stats["reserved"] == stats["settled"] == 1
    assert [path for path, _ in w.calls] == [fetcher.history_path(code)]
    assert counts(w) == [1, 1]


@pytest.fixture
def current_cells(local_world):
    w = local_world
    other_licence = uuid.UUID(int=9003)
    # Empty ciphertext in the isolated database represents a fictional second binding.
    with w.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=uuid.UUID(int=9004),
                username="fictional_other_scope",
                role="user",
                status="approved",
                password_hash="unused",
                created_at=NOW - dt.timedelta(days=30),
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=other_licence,
                user_id=uuid.UUID(int=9004),
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=other_licence.bytes,
            )
        )
    day = NOW.date()
    seed_bar(w, CODES[1], day=day, hour=15, minute=5)
    seed_bar(w, CODES[2], day=day, hour=17, minute=10)
    seed_bar(w, CODES[3], day=day, licence=other_licence)
    seed_bar(w, CODES[4], day=day, suspended=True)
    return w


@pytest.mark.parametrize("format", ["json", "md"])
def test_cli_current_report_keeps_existing_readonly_contract(
    current_cells, monkeypatch, capsys, format
):
    w = current_cells
    scan = gaps_cli.scan
    transactions = []

    def observed_scan(conn, *args, **kwargs):
        transactions.append(
            (
                conn.exec_driver_sql("SHOW transaction_read_only").scalar_one(),
                conn.exec_driver_sql("SHOW transaction_isolation").scalar_one(),
            )
        )
        return scan(conn, *args, **kwargs)

    monkeypatch.setenv("DATABASE_URL", "isolated-test-engine")
    monkeypatch.setattr(gaps_cli, "engine_for", lambda _: w.engine)
    monkeypatch.setattr(gaps_cli, "scan", observed_scan)
    monkeypatch.setattr(
        gaps_cli,
        "dt",
        SimpleNamespace(
            UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: NOW.astimezone(tz))
        ),
    )
    assert cli.main(["daily-bars-gaps", "--days", "1", "--format", format]) == 0
    output = capsys.readouterr().out
    assert transactions == [("on", "repeatable read")]
    if format == "json":
        report = json.loads(output)
        assert (
            report["requested_calls"] == report["batch_counts"]["deduped_enqueued"] == 0
        )
        current = report["current"]
        assert set(current["gap_intervals"]["daily"]) == {CODES[0], CODES[3]}
        assert [item["code"] for item in current[gaps_report.EARLY_FINAL]] == [CODES[1]]
        daily = current["totals"]["daily"]
        assert daily["terminal_readable"]["bars"] == 1
        assert daily["issues"]["suspension_unverified"] == 1
    else:
        assert "缺口" in output and "待核与例外" in output
        assert "enqueue_eligible=false" in output
        assert all(code in output for code in (CODES[0], CODES[1], CODES[3]))
    assert counts(w) == [0, 4] and w.calls == []


@pytest.mark.xfail(strict=True, reason="T-M1207-MR-AB-A1")
def test_shared_current_daily_projection_keeps_only_eligible_owned_gap(current_cells):
    w = current_cells
    project = getattr(gaps_report, "scan_current_daily_cells", None)
    assert callable(project), (
        "current CLI scan needs the shared per-cell projection from §2"
    )
    inputs = replace(sources(w), scan=project)
    with w.engine.connect().execution_options(
        isolation_level="REPEATABLE READ", postgresql_readonly=True
    ) as conn:
        missing, early = inputs.classify(conn, NOW)
    assert {cell for cell in missing if cell.day == NOW.date()} == {
        gapfill.DailyGap(OWNER, NOW.date(), CODES[0], LICENCE)
    }
    assert early == {gapfill.DailyGap(OWNER, NOW.date(), CODES[1], LICENCE)}
    assert counts(w) == [0, 4] and w.calls == []
