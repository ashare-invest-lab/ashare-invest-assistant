"""首批限额使用隔离 PG、虚构证券、假 Redis 和逐笔记录的假传输。"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.aggregates import market_overview
from app.cli import daily_bars_backfill as cli
from app.cli.daily_bars_halt_clear import main as halt_clear
from app.db.tables.accounts import accounts, holdings, import_batches
from app.db.tables.daily_bars import halt_clear_audit, halt_clear_freeze, outbox
from app.db.tables.market import (
    daily_bars,
    master_snapshots,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress
from app.marketdata import daily_bars_outbox as intents
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import (
    DailyBar,
    DailyBarsResult,
    daily_universe,
    upsert_daily_bars,
)
from app.workers import jobs
from sqlalchemy import insert, select, update

from tests.backend.unit.test_daily_bars_consumer_c2 import (
    GRANT,
    facts,
    install_halt_clear,
)
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_daily_bars_time_gate_c2 import Redis

DAY = dt.date(2026, 12, 1)
NOW = dt.datetime(2026, 12, 1, 11, tzinfo=dt.UTC)
CODES = ["999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH"]
HALT_DAY = dt.date(2026, 11, 18)


@pytest.fixture
def first_batch(c2_world, monkeypatch):  # noqa: F811 - pytest injects the imported fixture.
    world = c2_world
    world.grant = replace(GRANT, start=NOW - dt.timedelta(days=2), end=NOW + dt.timedelta(hours=3))
    world.settings = SimpleNamespace(daily_bars_source="mairui")
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        for table in (
            accounts, import_batches, holdings, watchlist_items, securities, master_snapshots,
            security_listing_status_history,
        ):
            table.create(conn)
        assert conn.exec_driver_sql("SELECT to_regclass('app.import_batches')").scalar_one()
        conn.execute(insert(securities), [
            {"code": code, "type": "stock", "name": "synthetic", "exchange": "SH",
             "listing_status": "listed"}
            for code in CODES
        ])

    # Use the real personal scope; only the routine test will create a watchlist item.
    monkeypatch.setattr(bars, "daily_universe", daily_universe)
    # Only fixture codes need an identity seam. The listing-pool SQL stays real.
    market_of = bars.market_of
    fictional_codes = {code[:6] for code in CODES}
    monkeypatch.setattr(
        bars, "market_of", lambda code: "SH" if code in fictional_codes else market_of(code)
    )
    monkeypatch.setattr(bars, "read_daily_bars_grant", lambda **_: world.grant)
    monkeypatch.setattr(jobs, "_engine", lambda _: world.engine)
    monkeypatch.setattr(intents, "utcnow", lambda: NOW)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: NOW.timestamp()))
    monkeypatch.setattr(
        jobs, "dt", SimpleNamespace(
            UTC=dt.UTC, datetime=SimpleNamespace(now=lambda _: NOW, fromtimestamp=dt.datetime.fromtimestamp),
        ),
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


def _cli_args(world, codes, limit, *, listed_pool=False):
    filename = world.root / "codes.txt"
    filename.write_text("\n".join(codes) + "\n", encoding="utf-8")
    args = ["--start", str(DAY), "--end", str(DAY), "--codes-file", str(filename),
            "--max-calls", str(limit)]
    if listed_pool:
        args += ["--universe", "listed-sh-sz", "--tag", "FM1201-B1"]
    return args


def _cli_queue(world, capsys, codes, limit, *, listed_pool=False):
    args = _cli_args(world, codes, limit, listed_pool=listed_pool)
    redis = Redis()
    redis.rpop = lambda _: redis.queued.pop() if redis.queued else None
    locks = {}
    redis.set = lambda key, token, **_: locks.setdefault(key, token.encode()) is not None
    redis.get = locks.get
    redis.delete = locks.pop

    def invoke(flags):
        assert cli.main(flags, now=NOW, settings=world.settings, redis_client=redis) == 0
        return dict(
            line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line
        )

    before = _rows(world)
    dry_run = invoke(args)
    assert dry_run["securities"] == dry_run["estimated_calls"] == str(len(codes))
    assert dry_run["max_calls"] == str(limit)
    assert dry_run["capped_calls"] == str(min(len(codes), limit))
    assert not redis.queued and _rows(world) == before
    applied = invoke([*args, "--apply"])
    assert jobs.worker_tick(world.settings, client=redis) == [("daily_bars_fetch", "ok")]
    return {"tag": applied["call_cap_tag"], "max_calls": limit}


def _market_observed(world):
    with world.engine.connect() as conn:
        stocks = market_overview._stock_rows(conn, DAY)
        codes = tuple(str(market_overview._row_value(row, "code")) for row in stocks)
        return len(market_overview._daily_rows(
            conn, codes, world.grant.licence_id, DAY, NOW, exact_day=True,
        ))


def test_listed_first_batch_fetches_unwatched_code_and_increases_market_coverage(
    first_batch, capsys,
):
    world = first_batch
    code = CODES[0]
    with world.engine.connect() as conn:
        assert conn.scalar(select(watchlist_items.c.security_code)) is None
        assert conn.scalar(select(holdings.c.security_code)) is None
        assert daily_universe(conn, world.grant.user_id, DAY) == []
        assert code in bars.listed_sh_sz_history_codes(conn, DAY)
        assert conn.scalar(select(daily_bars.c.code)) is None
    observed_before = _market_observed(world)

    cap = _cli_queue(world, capsys, [code], 10, listed_pool=True)
    assert cap == {"tag": "FM1201-B1", "max_calls": 10}
    row, = _rows(world)
    assert row.stats["universe"] == "listed_sh_sz" and row.stats["codes_filter"] == [code]
    assert _tick(world) == 1
    _sent(world, [code])
    row, = _rows(world)
    assert row.status == "done" and row.stats["inserted"] == 1
    observed_after = _market_observed(world)
    assert (observed_before, observed_after) == (0, 1)
    print("isolated approved list: sends=1, inserted=1, market_observed=0->1")


def test_listed_first_batch_never_fetches_eligible_codes_outside_file(first_batch, capsys):
    world = first_batch
    with world.engine.connect() as conn:
        assert CODES[1] in bars.listed_sh_sz_history_codes(conn, DAY)
    _cli_queue(world, capsys, [CODES[0]], 10, listed_pool=True)
    assert _tick(world) == 1
    assert _tick(world) == 0
    _sent(world, [CODES[0]])
    with world.engine.connect() as conn:
        assert conn.scalars(select(daily_bars.c.code)).all() == [CODES[0]]
    print("isolated listed code outside the file: sends=0, inserted=0")


def test_ordinary_routine_still_uses_personal_scope(first_batch):
    world = first_batch
    owner = world.grant.user_id
    routine_at = NOW.replace(hour=9, minute=30)
    with world.engine.begin() as conn:
        conn.execute(insert(watchlist_items).values(user_id=owner, security_code=CODES[1]))
        assert daily_universe(conn, owner, DAY) == [CODES[1]]
        assert CODES[0] in bars.listed_sh_sz_history_codes(conn, DAY)
        assert intents.enqueue(
            conn, trade_date=DAY, now=routine_at, grant_reader=lambda _: world.grant,
        ) == 1
    assert consumer.tick(world.engine, **{**_args(world), "clock": lambda: routine_at}) == 1
    row, = _rows(world)
    assert "call_cap" not in row.stats and row.batch_kind == "daily" and row.stats["inserted"] == 1
    _sent(world, [CODES[1]])
    print("isolated routine: only the personal code was sent; unowned listed code sends=0")


def test_capped_listed_file_rejects_codes_outside_pool(first_batch, capsys):
    world = first_batch
    with world.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODES[1])
                     .values(listing_status="delisted"))
    redis = Redis()
    args = _cli_args(world, CODES[:2], 10, listed_pool=True)
    assert cli.main([*args, "--apply"], now=NOW, settings=world.settings, redis_client=redis) == 1
    assert "outside_listed_pool=1\n" in capsys.readouterr().out
    assert not redis.queued and not _rows(world) and not world.calls


def test_capped_consumer_rechecks_the_listed_pool_before_send(first_batch, capsys):
    world = first_batch
    _cli_queue(world, capsys, [CODES[0]], 10, listed_pool=True)
    with world.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == CODES[0])
                     .values(listing_status="delisted"))
    assert _tick(world) == 1
    assert not world.calls
    with world.engine.connect() as conn:
        assert conn.scalar(select(daily_bars.c.code)) is None


def test_capped_listed_idempotency_retains_codes_pool_and_tag(first_batch, capsys):
    world = first_batch
    _cli_queue(world, capsys, [CODES[0]], 10, listed_pool=True)
    _cli_queue(world, capsys, [CODES[1]], 10, listed_pool=True)
    _cli_queue(world, capsys, [CODES[0]], 10, listed_pool=True)
    rows = _rows(world)
    assert len(rows) == 2 and len({row.idempotency_key for row in rows}) == 2
    for row in rows:
        assert ":codes=" in row.idempotency_key
        assert ":universe=listed_sh_sz:" in row.idempotency_key
        assert row.idempotency_key.endswith(":call_cap=FM1201-B1")
    with world.engine.connect() as conn:
        assert consumer._listed_history(conn, world.grant.user_id, DAY) == []


def test_capped_dispatch_blocks_older_listed_resume_marker(first_batch, capsys, monkeypatch):
    world = first_batch
    old_stamp = NOW - dt.timedelta(minutes=5)
    old_day = DAY - dt.timedelta(days=1)
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=old_day, is_open=True))
        assert intents.enqueue(
            conn, trade_date=old_day, batch_kind="backfill", window_trading_days=1,
            universe="listed_sh_sz", now=old_stamp, grant_reader=lambda _: world.grant,
        ) == 1
        run_id = conn.scalar(update(outbox).values(
            status="done", attempted_at=old_stamp, finished_at=old_stamp,
            error_code=consumer.RESUME_PENDING,
        ).returning(outbox.c.pipeline_run_id))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
            stats=pipeline_runs.c.stats.concat({
                "plan": [[code, str(old_day), str(old_day)] for code in CODES[-2:]],
                "reserved": 1, "settled": 1,
            }),
        ))
    old, = _rows(world)
    cap = _cli_queue(world, capsys, [CODES[0]], 1, listed_pool=True)
    assert _tick(world) == 1 and _tick(world) == 0
    after = _rows(world)
    assert [row for row in after if row.stats.get("call_cap") != cap] == [old]
    assert len(after) == 2
    _sent(world, [CODES[0]])
    redis = Redis()
    monkeypatch.setattr(consumer, "delayed_until", lambda *_: NOW + dt.timedelta(minutes=1))
    consumer.wake_delayed(
        world.engine, redis, clock=lambda: NOW, stop=world.root / "STOP", halt=world.root / "HALTED",
    )
    assert redis.delayed == {}


def _seed_november_freeze(world):
    install_halt_clear(world.engine)
    with world.engine.begin() as conn:
        for seq, day in enumerate((16, 17, 18, 19, 20, 23, 24, 26, 27)):
            old = NOW.replace(month=11, day=day)
            old_grant = replace(
                world.grant, start=old - dt.timedelta(hours=1), end=old + dt.timedelta(hours=1),
            )
            intents.enqueue(
                conn, trade_date=old.date(), batch_kind="backfill", window_trading_days=1,
                batch_seq=seq, universe="listed_sh_sz", now=old,
                grant_reader=lambda _, grant=old_grant: grant,
            )
        stamp = dt.datetime.combine(HALT_DAY, NOW.time(), dt.UTC)
        grant = replace(world.grant, start=stamp - dt.timedelta(hours=1),
                        end=stamp + dt.timedelta(hours=1))
        intents.enqueue(
            conn, trade_date=HALT_DAY, batch_kind="backfill", window_trading_days=1,
            batch_seq=9, now=stamp, grant_reader=lambda _: grant,
        )
        target = conn.scalar(update(outbox).where(outbox.c.batch_seq == 9).values(
            status="halted", attempted_at=stamp, finished_at=stamp,
        ).returning(outbox.c.id))
    return target


def _maintain(world, target, *flags):
    return halt_clear(
        ["--approval", "fictional-first-batch", "--id", str(target), *flags],
        engine=world.engine, stop=world.root / "STOP", halt=world.root / "HALTED",
    )


@pytest.mark.parametrize("case", ["disjoint", "reserved", "incomplete", "missing_pool"])
def test_new_capped_list_after_clearing_an_uncertain_page(first_batch, capsys, case):
    world = first_batch
    install_halt_clear(world.engine)
    with world.engine.begin() as conn:
        intents.enqueue(
            conn, trade_date=DAY, batch_kind="backfill", window_trading_days=1,
            codes=CODES[:2], universe="listed_sh_sz", now=NOW,
            call_cap={"tag": "PRIOR", "max_calls": 2}, grant_reader=lambda _: world.grant,
        )

    def interrupted(code, start, end):
        world.calls.append((code, start, end))
        raise egress.WireNetworkError("uncertain_network_result")

    old, = _rows(world)
    args = {**_args(world), "transport": interrupted}
    assert consumer.process(world.engine, old.id, **args) == "halted"
    uncertain, = _rows(world)
    assert (uncertain.stats["reserved"], uncertain.stats["settled"]) == (1, 0)
    assert _tick(world) == 0
    (world.root / "HALTED").rename(world.root / "halt-backup")
    assert _maintain(world, old.id, "--apply", "--expect-frozen", "0") == 0
    if case in {"incomplete", "missing_pool"}:
        damaged = dict(uncertain.stats)
        if case == "incomplete":
            damaged["plan"] = damaged["plan"][1:]
        else:
            damaged.pop("universe")
        with world.engine.begin() as conn:
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == old.pipeline_run_id)
                         .values(stats=damaged))
    cleared, = _rows(world)
    selected = CODES[:2] if case in {"reserved", "missing_pool"} else [CODES[1]]
    cap = _cli_queue(world, capsys, selected, len(selected), listed_pool=True)
    assert _tick(world) == 1
    rows = _rows(world)
    assert next(row for row in rows if row.id == old.id) == cleared
    new = next(row for row in rows if row.stats["call_cap"] == cap)
    if case == "disjoint":
        assert new.status == "done"
        assert new.stats["reserved"] == new.stats["settled"] == new.stats["inserted"] == 1
        assert _market_observed(world) == 1
        _sent(world, CODES[:2])
    else:
        assert (new.status, new.error_code) == ("failed", "daily_bars_unverified_attempt")
        assert new.attempted_at is None and not new.stats.get("reserved")
        _sent(world, [CODES[0]])
    assert _tick(world) == 0


def test_cleared_continuation_proof_requires_intact_order_and_a_different_tag():
    owner, licence = uuid.uuid4(), uuid.uuid4()
    plan = [[code, str(DAY), str(DAY)] for code in CODES[1:3]]
    batch = {"trade_date": DAY, "user_id": owner, "source_licence_id": licence,
             "stats": {"call_cap": {"tag": "NEW", "max_calls": 1}}}
    stats = {"plan": plan, "remaining": plan, "reserved": 1, "settled": 0, "universe": "listed_sh_sz",
             "user_id": str(owner), "codes_filter": CODES[:3],
             "call_cap": {"tag": "PRIOR", "max_calls": 3}}
    scope = intents.codes_key(CODES[:3]) + ":universe=listed_sh_sz:d=20261201:call_cap=PRIOR"
    old = {"status": "failed", "error_code": consumer.HALT_CLEARED, "run_date": DAY,
           "batch_seq": 1, "idempotency_key": "1" + scope,
           "step": "daily_bars.fetch", "source_licence_id": licence, "stats": stats}
    full_plan = [[CODES[0], str(DAY), str(DAY)], *plan]
    parent = {**old, "batch_seq": 0, "idempotency_key": "0" + scope,
              "stats": {**stats, "plan": full_plan, "settled": 1}}
    assert consumer._unattempted([old], plan[1:]) == []
    assert consumer._unattempted([old, parent], plan[1:], listed_batch=batch) == plan[1:]
    for incomplete in [[old], [old, {**parent, "source_licence_id": uuid.uuid4()}]]:
        with pytest.raises(consumer.DailyBarsPlanError, match="daily_bars_unverified_attempt"):
            consumer._unattempted(incomplete, plan[1:], listed_batch=batch)
    for change in [
        {"user_id": str(uuid.uuid4())}, {"call_cap": None}, {"call_cap": batch["stats"]["call_cap"]},
        {"codes_filter": None}, {"settled": None}, {"reserved": True}, {"reserved": 3},
        {"remaining": plan[:1]}, {"plan": plan[::-1]}, {"plan": [plan[0], plan[0]]},
        {"plan": plan[1:], "remaining": plan[1:]}, {"codes_filter": CODES[1:3]},
        {"plan": [[CODES[1], "2026-01-01", str(DAY)], plan[1]]},
    ]:
        invalid = {**old, "stats": {**stats, **change}}
        with pytest.raises(consumer.DailyBarsPlanError, match="daily_bars_unverified_attempt"):
            consumer._unattempted([invalid, parent], plan[1:], listed_batch=batch)


def test_nine_frozen_backfills_are_invisible_to_consumer_and_reversible(first_batch):
    world = first_batch
    target = _seed_november_freeze(world)
    before = _rows(world)
    pending = [row for row in before if row.status == "pending"]
    assert len(pending) == 9
    assert _maintain(world, target, "--apply", "--expect-frozen", "8") == 7
    with world.engine.connect() as conn:
        assert conn.execute(select(halt_clear_audit)).all() == []
        assert conn.execute(select(halt_clear_freeze)).all() == []
    assert _rows(world) == before
    assert _maintain(world, target, "--apply", "--expect-frozen", "9") == 0

    cleared = _rows(world)
    cleared_facts = facts(world)
    assert next(row for row in cleared if row.id == target).error_code == "daily_bars_halt_cleared"
    frozen = [row for row in cleared if row.error_code == "daily_bars_halt_clear_frozen"]
    assert [row.id for row in frozen] == [row.id for row in pending]
    assert all(row.status == "failed" and row.attempted_at is None for row in frozen)
    args = _args(world)
    scan = {key: args[key] for key in ("clock", "stop", "halt")}
    client = Redis()
    consumer.wake_delayed(world.engine, client, **scan)
    assert not consumer._resume(world.engine, grant_reader=args["grant_reader"], **scan)
    for row in frozen:
        assert consumer.process(world.engine, row.id, **args) == "noop"
    assert consumer.tick(world.engine, redis_client=client, **args) == 0
    assert client.delayed == {} and world.calls == [] and facts(world) == cleared_facts
    with world.engine.connect() as conn:
        audit = conn.execute(select(halt_clear_audit)).one()
        assert (audit.outbox_id, audit.frozen_count) == (target, 9)
        assert set(audit.frozen_ids) == {row.id for row in pending}

    for row in pending:
        assert _maintain(world, row.id, "--unfreeze") == 0
    assert [row for row in _rows(world) if row.id != target] == pending
    with world.engine.connect() as conn:
        actions = conn.execute(select(halt_clear_freeze.c.outbox_id, halt_clear_freeze.c.action))
        assert set(actions) == {(row.id, action) for row in pending for action in ("frozen", "unfrozen")}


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


def test_first_batch_suppresses_proven_listed_tail_and_b6_frozen_rows(
    first_batch, monkeypatch, capsys,
):
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 1)
    # These fictional codes are deliberately outside the upstream code ranges.
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: CODES)
    target = _seed_november_freeze(first_batch)
    assert _maintain(first_batch, target, "--apply", "--expect-frozen", "9") == 0
    capsys.readouterr()
    old_day = DAY - dt.timedelta(days=1)
    with first_batch.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=old_day, is_open=True))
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
    cap = _cli_queue(first_batch, capsys, CODES[:4], 3)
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
    capped = [r for r in after if r.stats.get("call_cap") == cap]
    assert capped[-1].error_code == bars.CALL_CAP_REACHED
    assert sum(r.stats["reserved"] for r in capped) == 3
    assert all(r.status != "pending" and r.error_code != consumer.RESUME_PENDING for r in capped)

    # The first dispatch must also stay stopped on subsequent ordinary ticks.
    extra = consumer.tick(first_batch.engine, redis_client=client, **args)
    new_rows = [row for row in _rows(first_batch) if row.id not in {item.id for item in after}]
    assert (extra, first_batch.calls[3:], [row.trade_date for row in new_rows]) == (0, [], [])


@pytest.mark.parametrize(("body", "flags"), [
    ("invalid.BJ\n", []),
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


@pytest.mark.parametrize(("status", "body", "code"), [(429, None, None), (200, 103, "103")])
def test_ip_limit_stops_first_batch_without_a_hard_latch(first_batch, capsys, status, body, code):
    def limited_transport(symbol, start, end):
        first_batch.calls.append((symbol, start, end))
        return status, body

    first_batch.transport = limited_transport
    _cli_queue(first_batch, capsys, CODES[:2], 2)
    assert _tick(first_batch) == 1
    assert _tick(first_batch) == 0
    _sent(first_batch, CODES[:1])
    row, = _rows(first_batch)
    assert row.status == "failed"
    assert "daily_bars_ip_limited" in row.stats["issues"]
    response = row.stats["response"]
    assert {key: response[key] for key in ("classification", "http_status", "business_code")} == {
        "classification": "ip_limited", "http_status": status, "business_code": code,
    }
    with first_batch.engine.connect() as conn:
        assert conn.scalar(select(consumer.HALTED).select_from(outbox.join(pipeline_runs))
                           .where(outbox.c.id == row.id)) is False
    assert not (first_batch.root / "HALTED").exists()


def test_relatch_blocks_capped_first_batch_tick_and_process(first_batch, capsys):
    install_halt_clear(first_batch.engine)
    _cli_queue(first_batch, capsys, CODES[:1], 1)
    assert _tick(first_batch) == 1
    older, = _rows(first_batch)
    assert _maintain(first_batch, older.id, "--relatch", "--reason", "manual_stop") == 0
    assert capsys.readouterr().out.strip() == "relatched"
    cap = _cli_queue(first_batch, capsys, CODES[1:3], 2)
    before = _rows(first_batch)
    pending = next(r for r in before if r.stats["call_cap"] == cap)
    assert _tick(first_batch) == 0
    assert consumer.process(first_batch.engine, pending.id, **_args(first_batch)) == "halted"
    _sent(first_batch, CODES[:1])
    assert _rows(first_batch) == before
