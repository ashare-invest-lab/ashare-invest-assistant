"""G-DATA-D2-listed in a disposable PG database with fictional rows and fake transport."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from contextvars import ContextVar
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.aggregates.market_overview import _stock_rows
from app.cli import daily_bars_backfill as cli
from app.db.tables.market import (
    master_snapshots,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_bars_schedule as scheduling
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_outbox as intents
from app.workers import jobs
from sqlalchemy import Insert, event, insert, text

from tests.backend.unit.test_daily_bars_consumer_c2 import DAY, NOW, OWNER, facts, world  # noqa: F401
from tests.backend.unit.test_daily_bars_time_gate_c2 import Redis, at
from tests.backend.unit.test_gdata_d2_listed import worker_delivery  # noqa: F401

UNIVERSE = "listed_sh_sz"
OPTION = ["--universe", "listed-sh-sz"]
PREVIOUS = DAY - dt.timedelta(days=2)
CLOSED = DAY - dt.timedelta(days=1)
CODES = [f"30298{i}.SZ" for i in range(4)] + [f"68998{i}.SH" for i in range(4)]
PERSONAL = CODES[2:4]
INVALID = ["302999.SH", "invalid.SH"]
DELISTING = "689990.SH"
BJ = "920990.BJ"
OTHER_OWNER = uuid.UUID(int=891)


@pytest.fixture
def listed(world, monkeypatch):  # noqa: F811 - reuse the disposable consumer fixture
    with world.engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist"))
        tables = (securities, master_snapshots, security_listing_status_history, watchlist_items)
        for table in tables:
            table.create(conn)

        def stock(code, **fields):
            conn.execute(insert(securities).values(**{
                "code": code, "name": "Fictional security", "type": "stock",
                "exchange": code.rsplit(".", 1)[-1], "listing_status": "listed",
                **fields,
            }))

        for index, code in enumerate(CODES):
            stock(code, list_date=DAY if index < 2 else None,
                  listing_status="missing_from_list" if index == 4 else "listed")
        stock(DELISTING, delist_date=DAY)
        stock("689991.SH", list_date=DAY + dt.timedelta(days=1))
        stock("689992.SH", listing_status="delisted")
        stock("689993.SH", listing_status=None)
        stock("689994.SH", type="index")
        stock("689995.SH", type="etf")
        stock("689996.SH")
        stock(BJ)
        for code in INVALID:
            stock(code)
        conn.execute(insert(security_listing_status_history), [
            {"code": CODES[4], "listing_status": "listed", "valid_from": PREVIOUS,
             "valid_until": None, "reason": "exchange_list"},
            {"code": "689996.SH", "listing_status": "missing_from_list", "valid_from": PREVIOUS,
             "valid_until": None, "reason": "missing_from_list"},
            {"code": CODES[5], "listing_status": "missing_from_list", "valid_from": CLOSED,
             "valid_until": DAY, "reason": "missing_from_list"},
            {"code": CODES[6], "listing_status": "missing_from_list",
             "valid_from": DAY + dt.timedelta(days=1), "valid_until": None,
             "reason": "missing_from_list"},
        ])
        conn.execute(insert(trading_calendar), [
            {"date": PREVIOUS, "is_open": True}, {"date": CLOSED, "is_open": False},
        ])
        conn.execute(insert(watchlist_items), [
            {"user_id": OWNER, "security_code": code} for code in PERSONAL
        ])
        conn.execute(insert(users).values(
            id=OTHER_OWNER, username="listed_synthetic_other", role="user",
            status="approved", password_hash="unusable",
        ))

    monkeypatch.setattr(market, "select_account", lambda *_: None)
    monkeypatch.setattr(fetcher, "daily_universe", market.daily_universe)
    world.grant = replace(world.grant, start=at(16), end=NOW + dt.timedelta(days=2))
    return world


def test_listed_matches_overview_and_filters_unfetchable_codes(listed):
    with listed.engine.connect() as conn:
        for day, expected in ((DAY, CODES), (PREVIOUS, sorted(CODES[2:] + [DELISTING]))):
            overview = _stock_rows(conn, day)
            assert {row.code for row in overview if row.exchange == "BJ"} == {BJ}
            assert market.listed_sh_sz_codes(conn, day) == sorted(expected + INVALID)
            assert {row.code for row in overview if row.exchange != "BJ"} == set(expected + INVALID)
            assert fetcher.listed_sh_sz_history_codes(conn, day) == expected


def enqueue_listed(listed, *, now=NOW):
    with listed.engine.begin() as conn:
        return intents.enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1, batch_kind="backfill",
            now=now, grant_reader=lambda _: listed.grant, universe=UNIVERSE,
        )


def tick(listed, now=NOW):
    return consumer.tick(
        listed.engine, transport=listed.transport, grant_reader=lambda _: listed.grant,
        clock=lambda: now, stop=listed.root / "STOP", halt=listed.root / "HALTED",
    )


def forbid_personal_universe(monkeypatch):
    def unexpected(*_):
        pytest.fail("listed fetch consulted the owner's daily universe")

    monkeypatch.setattr(fetcher, "daily_universe", unexpected)


def test_listed_fetch_calls_the_whole_exchange_scope(listed, monkeypatch):
    with listed.engine.connect() as conn:
        assert market.daily_universe(conn, OWNER, DAY) == PERSONAL
    forbid_personal_universe(monkeypatch)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", len(CODES))
    send = listed.transport

    def checked_transport(code, start, end):
        fetcher.history_path(code)
        return send(code, start, end)

    listed.transport = checked_transport
    assert enqueue_listed(listed) == 1 and tick(listed) == 1
    assert listed.calls == CODES
    items, runs, count = facts(listed)
    assert len(items) == len(runs) == 1 and count == len(CODES)
    assert runs[0].status == "ok" and runs[0].stats["universe"] == UNIVERSE
    assert "codes_filter" not in runs[0].stats
    assert not (listed.root / "HALTED").exists()


def test_explicit_codes_still_intersect_personal_universe(listed):
    with listed.engine.begin() as conn:
        assert intents.enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1, batch_kind="backfill",
            now=NOW, grant_reader=lambda _: listed.grant, codes=[CODES[0], PERSONAL[0]],
        ) == 1
    assert tick(listed) == 1
    assert listed.calls == PERSONAL[:1]
    items, runs, count = facts(listed)
    assert count == 1 and items[0].idempotency_key.split(":")[-1].startswith("codes=")
    assert runs[0].stats["codes_filter"] == [CODES[0], PERSONAL[0]]
    assert "universe" not in runs[0].stats


def test_cli_counts_daily_scopes_and_worker_enqueues_only_valid_owners(listed, monkeypatch, capsys):
    monkeypatch.setattr(jobs, "_engine", lambda _: listed.engine)
    client = Redis()
    settings = SimpleNamespace(daily_bars_source="mairui")
    args = ["--start", PREVIOUS.isoformat(), "--end", DAY.isoformat()]
    expected = [f"start={PREVIOUS}", f"end={DAY}", "open_days=2"]
    options = {"now": NOW, "settings": settings, "redis_client": client}
    assert cli.main([*args, *OPTION], **options) == 0
    assert capsys.readouterr().out.splitlines() == [
        *expected, "securities=8", "estimated_calls=15", "approved_owners=2", "dry-run",
    ]
    assert cli.main([*args, "--codes", f"{PERSONAL[0]},{CODES[0]}"], **options) == 0
    assert capsys.readouterr().out.splitlines() == [
        *expected, "securities=1", "estimated_calls=2", "dry-run",
    ]
    assert not client.queued
    assert cli.main([*args, *OPTION, "--apply"], **options) == 0
    assert len(client.queued) == 2 and not facts(listed)[0]

    monkeypatch.setattr(intents, "utcnow", lambda: NOW)
    monkeypatch.setattr(
        fetcher, "read_daily_bars_grant",
        lambda *, now, user_id: listed.grant if user_id == OWNER else None,
    )
    for raw, date in zip(reversed(client.queued), (PREVIOUS, DAY), strict=True):
        job = json.loads(raw)
        assert job["task"] == market.DAILY_BARS_FETCH
        assert job["args"] == {
            "trade_date": date.isoformat(), "window_trading_days": 1, "batch_kind": "backfill",
            "universe": UNIVERSE,
        }
        assert market.daily_bars_fetch_task(settings, **job["args"]) == 0
    items, runs, count = facts(listed)
    assert count == 0 and len(items) == 2 and all(item.user_id == OWNER for item in items)
    assert [run.stats.get("universe") for run in runs if run.status == "running"] == [UNIVERSE] * 2
    assert [run.status for run in runs].count("skipped") == 2


def test_routine_run_fetch_still_uses_union(listed, monkeypatch):
    union = Mock(wraps=market._union_universe)
    monkeypatch.setattr(market, "_union_universe", union)
    source = market.FakeDailyBarsSource()
    with listed.engine.begin() as conn:
        assert market._run_fetch(conn, source, DAY, None, None, NOW) == len(PERSONAL)
        union.assert_called_once_with(conn, [OWNER, OTHER_OWNER], DAY)
    assert facts(listed)[2] == len(PERSONAL)


def test_delayed_wake_keeps_listed_scope(listed):
    client = Redis()
    assert enqueue_listed(listed, now=at(16, 59)) == 1
    consumer.wake_delayed(
        listed.engine, client, clock=lambda: at(17, 15),
        stop=listed.root / "STOP", halt=listed.root / "HALTED",
    )
    (raw,) = client.delayed
    assert json.loads(raw)["args"] == {
        "trade_date": DAY.isoformat(), "user_id": str(OWNER), "window_trading_days": 1,
        "batch_kind": "backfill", "batch_seq": 0, "universe": UNIVERSE,
    }


def test_listed_resumes_to_completion_without_repeating_requests(listed, monkeypatch):
    forbid_personal_universe(monkeypatch)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 3)
    assert enqueue_listed(listed) == 1 and enqueue_listed(listed) == 0
    for completed, calls in enumerate((3, 6, 8), start=1):
        assert tick(listed) == 1 and listed.calls == CODES[:calls]
        items, runs, count = facts(listed)
        assert count == calls
        assert [item.batch_seq for item in items] == list(range(min(completed + 1, 3)))
        assert [item.status for item in items] == ["done"] * completed + (
            ["pending"] if completed < 3 else []
        )
        for run in runs:
            assert run.stats["universe"] == UNIVERSE
            assert "codes_filter" not in run.stats
        runs_by_id = {run.id: run for run in runs}
        current = runs_by_id[items[completed - 1].pipeline_run_id]
        assert current.status == ("partial" if completed < 3 else "ok")
        assert current.stats["issues"].count("daily_bars_quota_deferred") == len(CODES) - calls
    assert tick(listed) == 0 and enqueue_listed(listed) == 0


@pytest.mark.parametrize("at_cutoff", [True, False], ids=["cutoff", "cross-day"])
def test_expired_listed_chain_restarts_next_beijing_day_at_sequence_zero(
    listed, monkeypatch, at_cutoff,
):
    forbid_personal_universe(monkeypatch)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 3)
    next_day = dt.datetime.combine(DAY, dt.time(16, 1), dt.UTC)
    assert next_day.date() == NOW.date()
    assert enqueue_listed(listed) == 1 and tick(listed) == 1
    assert tick(listed, at(22, 45) if at_cutoff else next_day) == 1
    items, runs, count = facts(listed)
    assert listed.calls == CODES[:3] and count == 3
    assert items[1].status == "failed" and items[1].error_code == "daily_bars_batch_expired"
    assert runs[1].status == "failed" and runs[1].stats["issues"] == ["daily_bars_batch_expired"]
    assert enqueue_listed(listed, now=next_day) == 1
    assert enqueue_listed(listed, now=next_day) == 0
    new_item = next(item for item in facts(listed)[0] if item.created_at == next_day)
    assert new_item.batch_seq == 0
    enqueue_day = DAY + dt.timedelta(days=1)
    assert new_item.idempotency_key.endswith(f":universe={UNIVERSE}:d={enqueue_day:%Y%m%d}")
    assert new_item.idempotency_key != items[0].idempotency_key
    assert tick(listed, next_day) == 1 and listed.calls == CODES[:6]
    assert tick(listed, next_day) == 1 and listed.calls == CODES
    assert tick(listed, next_day) == 0 and facts(listed)[2] == len(CODES)


@pytest.fixture
def listed_delivery(listed, worker_delivery, monkeypatch):  # noqa: F811
    worker_delivery.args["user_id"] = str(OWNER)
    monkeypatch.setattr(jobs, "_engine", lambda _: listed.engine)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: listed.grant)
    return worker_delivery


def test_same_day_listed_delivery_enqueues_dated_key(listed, listed_delivery):
    state = listed_delivery
    scheduling.delay(state.client, state.args, at(17, 45))
    assert state.now == at(17, 46)
    assert jobs.beat_slots(state.settings, client=state.client) == [jobs.DAILY_BARS_FETCH]
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, "ok")]
    items, runs, count = facts(listed)
    assert len(items) == len(runs) == 1 and count == 0 and listed.calls == []
    assert items[0].batch_seq == 0
    assert items[0].idempotency_key.endswith(f":universe={UNIVERSE}:d={DAY:%Y%m%d}")


def test_cross_day_listed_delivery_does_not_create_a_new_intent(listed, listed_delivery):
    state = listed_delivery
    assert enqueue_listed(listed, now=at(16, 59)) == 1
    consumer.wake_delayed(
        listed.engine, state.client, clock=lambda: at(17, 15),
        stop=listed.root / "STOP", halt=listed.root / "HALTED",
    )
    (raw,) = state.client.delayed
    assert json.loads(raw)["enqueued_at"] == int(at(17, 45).timestamp())
    before = facts(listed)
    state.now = at(0, 30) + dt.timedelta(days=1)
    assert jobs.beat_slots(state.settings, client=state.client) == [jobs.DAILY_BARS_FETCH]
    result = jobs.worker_tick(state.settings, client=state.client)
    assert facts(listed) == before
    assert result == [(jobs.DAILY_BARS_FETCH, "expired")]
    assert not state.client.delayed and not state.client.queued

    # A new explicit submission has a fresh queue timestamp and can create the next key.
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, state.args)
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, "ok")]
    items, runs, count = facts(listed)
    assert len(items) == len(runs) == 2 and count == 0 and listed.calls == []
    assert {item.batch_seq for item in items} == {0}
    assert {item.idempotency_key.rsplit(":", 1)[-1] for item in items} == {
        f"d={DAY:%Y%m%d}", f"d={state.now:%Y%m%d}",
    }


@pytest.fixture
def worker_wall_clock(listed_delivery):
    def set_clock(*instants):
        listed_delivery.readings = iter(instants)
    return set_clock


@pytest.mark.parametrize("path", [
    "outbox", "missing-grant", "running", "budget-unset", "no-owner", "source-off", "failed",
])
def test_listed_expires_when_sql_send_crosses_midnight(
    listed, listed_delivery, monkeypatch, path,
):
    state = listed_delivery
    last_second = at(23, 59, 59)
    midnight = last_second + dt.timedelta(seconds=1)
    state.now = last_second
    target = "daily_bars_outbox" if path == "outbox" else "pipeline_runs"
    if path == "missing-grant":
        monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: None)
    elif path == "budget-unset":
        monkeypatch.setattr(intents, "batch_budget", lambda _: SimpleNamespace(kind="unset"))
    elif path == "no-owner":
        del state.args["user_id"]
        monkeypatch.setattr(intents, "_approved_owners", lambda _: [])
    elif path == "source-off":
        state.settings.daily_bars_source = "off"
    elif path == "failed":
        monkeypatch.setattr(fetcher, "read_daily_bars_grant", Mock(side_effect=RuntimeError))
    fetch = Mock(side_effect=AssertionError("worker must not fetch"))
    monkeypatch.setattr(fetcher, "fetch_mairui_daily_bars", fetch)
    attempted = []
    sent = []

    @event.listens_for(listed.engine, "before_execute")
    def cross_midnight(conn, statement, *_):
        if isinstance(statement, Insert):
            attempted.append((statement.table.name, state.now))
            if statement.table.name == target and state.now == last_second:
                state.now = midnight

    @event.listens_for(listed.engine, "after_cursor_execute")
    def record_send(conn, cursor, statement, parameters, context, executemany):
        if context.isinsert:
            sent.append(context.compiled.statement.table.name)

    jobs._push(state.client, jobs.DAILY_BARS_FETCH, state.args)
    result = jobs.worker_tick(state.settings, client=state.client)
    earlier_writes = ["pipeline_runs"] if path == "outbox" else []
    assert result == [(jobs.DAILY_BARS_FETCH, "expired")]
    assert attempted == [(table, last_second) for table in [*earlier_writes, target]]
    assert state.now == midnight
    assert sent == earlier_writes
    assert facts(listed) == ([], [], 0)
    assert not state.client.queued and not state.client.delayed and not state.client.locks
    fetch.assert_not_called()
    assert listed.calls == []


@pytest.mark.parametrize(("same_day_reads", "writes"), [
    (2, []), (3, []), (4, ["pipeline_runs"]), (5, ["pipeline_runs", "daily_bars_outbox"]), (5, None),
], ids=["task-first-read", "cross-after-check", "between-inserts", "second-owner", "same-day"])
def test_listed_key_uses_the_checked_enqueue_time(
    listed, listed_delivery, worker_wall_clock, monkeypatch, same_day_reads, writes,
):
    state = listed_delivery
    last_second = at(23, 59, 59)
    midnight = last_second + dt.timedelta(seconds=1)
    # Push, guard, task, then the write checks all share this clock.
    worker_wall_clock(*([last_second] * same_day_reads), midnight)
    if same_day_reads == 5 and writes is not None:
        del state.args["user_id"]
        monkeypatch.setattr(fetcher, "read_daily_bars_grant",
                            lambda *, user_id, **_: replace(listed.grant, user_id=user_id))
    for module, name in ((intents, "enqueue"), (fetcher, "fetch_mairui_daily_bars"),
                         (jobs, "_after_failure"), (scheduling, "delay"),
                         (scheduling, "delayed_until")):
        monkeypatch.setattr(module, name, Mock(wraps=getattr(module, name)))

    inserts = []
    commits = []

    @event.listens_for(listed.engine, "after_cursor_execute")
    def record_insert(conn, cursor, statement, parameters, context, executemany):
        if context.isinsert:
            inserts.append((context.compiled.statement.table.name, state.now))

    @event.listens_for(listed.engine, "commit")
    def record_commit(conn):
        commits.append(state.now)

    before = facts(listed)
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, state.args)
    result = jobs.worker_tick(state.settings, client=state.client)
    assert market.DELIVERY_DAY.get() is None
    if writes is None:
        assert inserts == [("pipeline_runs", last_second), ("daily_bars_outbox", last_second)]
        assert commits == [last_second]
        assert result == [(jobs.DAILY_BARS_FETCH, "ok")] and state.now == midnight
        scheduling.delayed_until.assert_called_once()
        assert scheduling.delayed_until.call_args.args[1] == midnight
        items, runs, count = facts(listed)
        assert len(items) == len(runs) == 1 and count == 0
        assert items[0].batch_seq == 0 and items[0].created_at == last_second
        assert items[0].idempotency_key.endswith(f":universe={UNIVERSE}:d={DAY:%Y%m%d}")
        assert jobs.worker_tick(state.settings, client=state.client) == []
        assert facts(listed) == (items, runs, count)
    else:
        assert result == [(jobs.DAILY_BARS_FETCH, "expired")] and state.now == midnight
        assert not state.client.queued and not state.client.delayed and not state.client.locks
        assert intents.enqueue.call_count == int(same_day_reads >= 3)
        scheduling.delayed_until.assert_not_called()
        assert tick(listed, midnight) == 0
        assert facts(listed) == before == ([], [], 0)
        assert inserts == [(table, last_second) for table in writes]
    jobs._after_failure.assert_not_called()
    scheduling.delay.assert_not_called()
    fetcher.fetch_mairui_daily_bars.assert_not_called()
    assert listed.calls == []


@pytest.mark.parametrize("delivery_day", [None, DAY])
def test_routine_delivery_across_midnight_keeps_undated_key(
    listed, listed_delivery, worker_wall_clock, monkeypatch, delivery_day,
):
    state = listed_delivery
    monkeypatch.setattr(market, "DELIVERY_DAY", ContextVar("test_delivery_day", default=delivery_day))
    worker_wall_clock(at(23, 59, 59), at(0) + dt.timedelta(days=1))
    enqueue = Mock(wraps=intents.enqueue)
    monkeypatch.setattr(intents, "enqueue", enqueue)
    jobs._push(state.client, jobs.DAILY_BARS_FETCH, {"trade_date": str(DAY), "user_id": str(OWNER)})
    assert jobs.worker_tick(state.settings, client=state.client) == [(jobs.DAILY_BARS_FETCH, "ok")]
    assert market.DELIVERY_DAY.get() is delivery_day
    enqueue.assert_called_once()
    assert "now" not in enqueue.call_args.kwargs
    items, runs, count = facts(listed)
    assert len(items) == len(runs) == 1 and count == 0 and listed.calls == []
    assert items[0].created_at == at(0) + dt.timedelta(days=1)
    assert items[0].idempotency_key == f"{OWNER}:{DAY}:None:daily:0"
