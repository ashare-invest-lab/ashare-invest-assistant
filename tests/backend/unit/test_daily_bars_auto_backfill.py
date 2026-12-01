"""隔离 PG、虚构证券与假 HTTP；所有 HALT 都在 pytest 临时目录。"""

import datetime as dt
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.cli.daily_bars_halt_clear import main as clear
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.egress import mairui_get
from app.ingest.state import Priority
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.exc import IntegrityError
from tests.backend.unit.test_daily_bars_consumer_c2 import (
    CODES, DAY, GRANT, NOW, facts, install_halt_clear, process, queue, world,  # noqa: F401
)


def dispatch_core():
    core = Mock()
    core.cfg = SimpleNamespace(
        shared_per_minute=5000, history_per_minute=3000, history_full_per_minute=60,
    )
    core.licences = {GRANT.licence_id: SimpleNamespace(bucket=SimpleNamespace(per_minute=5000))}
    core.next_call.side_effect = lambda _: SimpleNamespace(
        licence_id=GRANT.licence_id, item=core.submit.call_args.args[-1])
    return core


def _create_pacing_table(engine):
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        mairui_egress_limits.create(conn, checkfirst=True)


def paced_batch(url, root, origin, paths, cross_gate=False):
    engine = create_engine(url)
    _create_pacing_table(engine)
    elapsed, starts = [origin], []
    def sleep(seconds):
        elapsed[0] += seconds
        if cross_gate:
            (root / "STOP").touch()
    core = dispatch_core()
    with pytest.MonkeyPatch.context() as patch, egress.single_egress(engine) as lease:
        patch.setattr(egress, "time", SimpleNamespace(monotonic=lambda: elapsed[0], sleep=sleep))
        patch.setattr(egress, "_admit", lambda **_: (None, None, None))
        patch.setattr(egress.pacing, "_clock", lambda _: NOW + dt.timedelta(seconds=elapsed[0]))
        for path in paths:
            try:
                mairui_get(engine=engine, lease=lease, core=core, licence_id=GRANT.licence_id,
                           user_id=GRANT.user_id, priority=Priority.P1, secret="", clock=lambda: NOW,
                           path=path, stop=root / "STOP", halt=root / "HALTED",
                           transport=lambda *_: (starts.append(elapsed[0]) or 200, []))
            except egress.EgressDenied as exc:
                assert cross_gate and exc.code == "halt_present"
    engine.dispose()
    return starts


def test_adapter_shared_interval_survives_restart(world):
    args = world.engine.url, world.root
    assert paced_batch(*args, 100, ["/history", "/list"]) == pytest.approx([100, 100.012])
    from tests.backend.unit.test_daily_bars_auto_backfill import paced_batch as after_restart
    with ProcessPoolExecutor(1, mp_context=get_context("spawn")) as pool:
        sends = pool.submit(after_restart, *args, 100.012, ["/realtime", "/history"]).result()
        assert sends == pytest.approx([100.024, 100.036])
        assert pool.submit(after_restart, *args, 100.036, ["/list"], True).result() == []


@pytest.mark.parametrize(("status", "body", "category", "code"), [
    (103, None, "ip_limited", None), (429, "103: 单IP限额", "ip_limited", "103"),
    (200, {"msg": "第103条"}, "suspected_limit", None),
    (200, {"error": "row 429 missing"}, "suspected_limit", None),
    (503, {"error": "请求过于频繁"}, "rate_limited", None),
    (503, "redis history miss", "data_missing", None), (503, None, "unknown_response", None),
    (503, "单IP多线程限制未触发", "unknown_response", None),
    (503, "并未触发单IP多线程（429）", "unknown_response", None),
    (503, "单IP多线程限制已触发，请稍后再试", "rate_limited", None),
    (502, "Bad Gateway", "server_error", None), (500, None, "server_error", None),
    (101, None, "quota", None), (102, None, "invalid", None),
])
def test_response_stops_once_and_preserves_evidence(world, status, body, category, code):
    hard = category in {"unknown_response", "invalid", "server_error"}
    result = process(world, queue(world), lambda *a: (world.calls.append(a) or status, body))
    assert result == ("halted" if hard else "failed")
    (item,), (run,), count = facts(world)
    assert item.status == result and count == 0 and len(world.calls) == 1
    assert run.stats["response"] == dict(http_status=status, business_code=code,
                                         classification=category, recognized_at=NOW.isoformat())
    assert run.stats["reserved"] == 1 and run.stats["plan"][1][0] == CODES[1]
    assert (world.root / "mairui-daily-bars-routine.HALTED").exists() == hard
    if hard:
        assert item.error_code != consumer.RESUME_PENDING and "retry_at" not in run.stats


@pytest.mark.parametrize(("file_gate", "db_gate", "attempt"), [
    (True, True, None), (True, False, None), (True, False, NOW), (False, True, NOW), (False, True, None)])
def test_routine_passes_listed_double_gate(world, monkeypatch, file_gate, db_gate, attempt):
    prior = DAY - dt.timedelta(days=1)
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=prior, is_open=True))
        def listed(seq):
            enqueue(conn, trade_date=prior, user_id=GRANT.user_id, batch_kind="backfill", batch_seq=seq,
                    universe="listed_sh_sz", window_trading_days=1, now=NOW, grant_reader=lambda _: GRANT)
        if db_gate:
            listed(0)
            conn.execute(update(outbox).values(status="halted", attempted_at=NOW))
        listed(1)
        conn.execute(update(outbox).where(outbox.c.batch_seq == 1).values(attempted_at=attempt))
    halt = world.root / "HALTED"
    stop = world.root / "STOP"
    args = dict(transport=world.transport, clock=lambda: NOW, grant_reader=lambda _: GRANT,
                stop=stop, halt=halt)
    stop.touch()
    before = facts(world)
    assert consumer.tick(world.engine, **args) == 0
    assert facts(world) == before and not world.calls and not halt.exists()
    stop.unlink()
    if file_gate:
        halt.touch()
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: pytest.fail("listed sent"))
    routine_id = queue(world, seq=2)
    assert consumer.tick(world.engine, **args) == 1 and world.calls == CODES
    assert process(world, routine_id) == "noop"
    assert consumer.tick(world.engine, **args) == 0
    pending = next(i for i in facts(world)[0] if i.batch_seq == 1)
    assert (pending.status, pending.attempted_at) == ("pending", attempt)
    (world.root / "mairui-daily-bars-routine.HALTED").touch()
    assert process(world, queue(world, seq=3)) == "halted" and world.calls == CODES


@pytest.mark.parametrize(("field", "proof", "with_proof"), [
    (None, {}, False), ("remaining", {}, False), ("plan", {}, False),
    ("plan", {"reserved": 0, "settled": 0}, False), ("plan", {"reserved": 3, "settled": 3}, False),
    ("plan", {"reserved": 1}, False), ("plan", {"reserved": 1, "settled": 0}, False),
    ("plan", {"reserved": 1, "settled": True}, False), ("plan", {"reserved": 1, "settled": 1}, True)])
def test_nov18_clear_then_new_listed_intent_only_for_proven_unsent(world, monkeypatch, field, proof, with_proof):
    install_halt_clear(world.engine)
    day = dt.date(2026, 11, 18)
    created = dt.datetime.combine(day, dt.time(19), BEIJING)
    tomorrow = created + dt.timedelta(days=1)
    grant = replace(GRANT, start=created, end=tomorrow + dt.timedelta(days=2))
    halt, stop = world.root / "HALTED", world.root / "STOP"
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [{"date": d, "is_open": True} for d in
                                                (day, tomorrow.date())])
        intent = dict(user_id=grant.user_id, trade_date=day, batch_kind="backfill", universe="listed_sh_sz",
                      window_trading_days=1, now=created, grant_reader=lambda _: grant)
        enqueue(conn, **intent)
        conn.execute(update(outbox).values(status="halted", attempted_at=created, finished_at=created))
        plan = [[c, str(day), str(day)] for c in CODES]
        evidence = dict(proof)
        if field:
            evidence[field] = plan[:1] if field == "remaining" else plan
        conn.execute(update(pipeline_runs).values(stats=pipeline_runs.c.stats.concat(evidence)))
    old = facts(world)[0][0]
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: CODES)
    args = dict(stop=stop, halt=halt, grant_reader=lambda _: grant)
    def scan(stamp):
        return consumer.enqueue_listed_gaps(world.engine, clock=lambda: stamp, **args)
    assert scan(tomorrow) == 0 and facts(world)[0][0] == old
    def cli(*argv):
        return clear(list(argv), engine=world.engine, stop=stop, halt=halt)
    ids = ("--approval", "test-card", "--id", str(old.id))
    apply = ("--apply", "--expect-frozen", "0")
    before = facts(world)
    assert cli(*apply, "--id", str(old.id)) == 4 and facts(world) == before
    assert cli() == 4 and cli(*ids) == 0 and facts(world)[0][0] == old
    stop.touch()
    assert cli(*ids, *apply) == 2
    stop.unlink()
    halt.touch()
    assert cli(*ids, *apply) == 3
    halt.unlink()
    assert cli(*ids, *apply, "--id", str(GRANT.receipt_id)) == 6 and facts(world)[0][0] == old
    with world.engine.begin() as conn:
        conn.exec_driver_sql("""
            ALTER TABLE app.daily_bars_halt_clear_audit ADD CONSTRAINT synthetic_audit_failure
              CHECK (approval IS DISTINCT FROM 'test-card') NOT VALID
        """)
    try:
        with pytest.raises(IntegrityError, match="synthetic_audit_failure"):
            cli(*ids, *apply)
    finally:
        with world.engine.begin() as conn:
            conn.exec_driver_sql(
                "ALTER TABLE app.daily_bars_halt_clear_audit DROP CONSTRAINT synthetic_audit_failure"
            )
    assert facts(world) == before
    with world.engine.connect() as conn:
        audit_count = conn.exec_driver_sql(
            "SELECT count(*) FROM app.daily_bars_halt_clear_audit"
        ).scalar_one()
        assert audit_count == 0
    assert cli(*ids, *apply) == cli(*ids, *apply) == 0
    cleared = facts(world)[0][0]
    assert dict(cleared._mapping) == {**old._mapping, "status": "failed", "error_code": "daily_bars_halt_cleared"}
    with world.engine.connect() as conn:
        audit = conn.exec_driver_sql("""
            SELECT approval, outbox_id, reason, old_status, old_error_code
            FROM app.daily_bars_halt_clear_audit
        """).one()
        assert audit == ("test-card", old.id, "daily_bars_halt_cleared", old.status, old.error_code)
    assert cli("--approval", "unused-card") == 5
    if field == "remaining":  # A newer verified plan cannot repair an older ambiguous subset.
        with world.engine.begin() as conn:
            enqueue(conn, **intent, batch_seq=1)
            run_id = conn.scalar(update(outbox).where(outbox.c.batch_seq == 1).returning(outbox.c.pipeline_run_id)
                                 .values(status="failed", error_code="daily_bars_batch_expired", attempted_at=created))
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
                stats=pipeline_runs.c.stats.concat({"plan": plan, "reserved": 1, "settled": 1})))
    for h, m in [(17, 15), (18, 59), (22, 45), (0, 0)]:
        assert scan(tomorrow.replace(hour=h, minute=m)) == 0
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(scan, (tomorrow, tomorrow))) == int(with_proof)
    items, runs, _ = facts(world)
    assert len(items) == 1 + int(field == "remaining") + int(with_proof)
    if with_proof:
        new = next(i for i in items if i.id != old.id)
        assert (new.status, new.batch_seq, new.batch_kind, new.window_trading_days,
                new.trade_date) == ("pending", 0, "backfill", 1, day)
        stats = next(r.stats for r in runs if r.id == new.pipeline_run_id)
        assert stats["remaining"] == [[CODES[1], str(day), str(day)]]
        assert stats["universe"] == "listed_sh_sz" and new.created_at == tomorrow


@pytest.mark.parametrize("stop_signal", [101, 429, 200, "legacy_stalled", None, "frequency", "suspected"])
def test_next_open_day_concurrent_ticks_skip_sent_and_ready(world, monkeypatch, stop_signal):
    day = DAY
    now = dt.datetime.combine(day, dt.time(22, 44), BEIJING)
    short = {"frequency": (503, "请求过于频繁"), "suspected": (200, {"msg": "第103条"})}
    if stop_signal in short:
        now = now.replace(hour=20)
    next_day = now + dt.timedelta(days=1)
    grant = replace(GRANT, end=next_day + dt.timedelta(days=2))
    stalled = stop_signal in (200, "legacy_stalled")
    codes = [*CODES, "999993.SH"]
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: codes)
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 1 if stalled else 2000)
    # Seed one visible row through the public writer using the synthetic routine fixture.
    monkeypatch.setattr(bars, "daily_universe", lambda *_: codes[-1:])
    assert process(world, queue(world), world.transport) == "done"
    world.calls.clear()
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=next_day.date(), is_open=False))
        enqueue(conn, user_id=grant.user_id, trade_date=day, batch_kind="backfill",
                universe="listed_sh_sz", window_trading_days=1, now=now, grant_reader=lambda _: grant)
    def first_send(code, *_):
        world.calls.append(code)
        return short.get(stop_signal, (200 if stalled else stop_signal, None))
    args = dict(grant_reader=lambda _: grant, stop=world.root / "STOP", halt=world.root / "HALTED")
    def tick(stamp, sender=world.transport):
        def clock():
            return recognized if sender is first_send and world.calls else stamp
        return consumer.tick(world.engine, clock=clock, transport=sender, **args)
    recognized = now + dt.timedelta(seconds=5) if stop_signal in short else now
    first_tick = now if stop_signal is not None else now + dt.timedelta(minutes=1)
    assert tick(first_tick, first_send) == 1
    assert world.calls == (codes[:1] if stop_signal is not None else [])
    prior = next(i for i in facts(world)[0] if i.batch_kind == "backfill")
    assert prior.attempted_at == (now if stop_signal is not None else None)
    if stop_signal in short:
        assert prior.status == "failed"
        assert tick(recognized + dt.timedelta(seconds=1)) == tick(recognized + dt.timedelta(seconds=59)) == 0
        assert len(facts(world)[0]) == 2 and world.calls == codes[:1]
        assert tick(recognized + dt.timedelta(seconds=60)) == 1 and world.calls == codes[:2]
        return
    if stalled:
        assert prior.status == "done" and "daily_bars_resume_stalled" in facts(world)[1][-1].stats["issues"]
    else:
        assert prior.error_code == "daily_bars_batch_expired"
    assert tick(now + dt.timedelta(seconds=60)) == 0
    assert tick(next_day.replace(hour=19, minute=0)) == 0
    with world.engine.begin() as conn:
        conn.execute(update(trading_calendar).where(trading_calendar.c.date == next_day.date())
                     .values(is_open=True))
        if stop_signal == "legacy_stalled":  # Synthetic legacy run without segment evidence.
            conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == prior.pipeline_run_id)
                         .values(stats=pipeline_runs.c.stats.op("-")("plan")))
    assert tick(next_day.replace(hour=17, minute=15)) == 0
    if stop_signal in (None, "legacy_stalled"):
        assert tick(next_day) == 0 and len(facts(world)[0]) == 2
        return
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(tick, [next_day.replace(hour=19, minute=0)] * 2)) == 1
    assert world.calls == codes[:2]
    items, _, count = facts(world)
    assert count == 2 and len(items) == 3 and prior in items


@pytest.mark.parametrize(("kind", "minute", "hour"), [("backfill", 44, 22), ("daily", 59, 23)])
@pytest.mark.parametrize("boundary", ["pacing", "adapter_commit", "direct_commit"])
def test_pacing_across_cutoff_sends_nothing(world, monkeypatch, kind, minute, hour, boundary):
    stamp = dt.datetime.combine(DAY, dt.time(hour, minute, 59), BEIJING)
    elapsed = [0]
    _create_pacing_table(world.engine)
    if boundary == "pacing":
        stamp += dt.timedelta(milliseconds=994)
        with world.engine.begin() as conn:
            conn.execute(insert(mairui_egress_limits).values(scope="provider", finished_at=stamp))
    def clock():
        if boundary != "pacing":
            with world.engine.connect() as conn:
                committed = conn.scalar(select(outbox.c.attempted_at).where(outbox.c.id == item))
            return stamp + dt.timedelta(seconds=int(committed is not None))
        return stamp + dt.timedelta(seconds=elapsed[0])
    def sleep(seconds):
        elapsed[0] += seconds
    grant = replace(GRANT, end=stamp + dt.timedelta(hours=1))
    item = queue(world, kind=kind)
    monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=lambda: elapsed[0], sleep=sleep))
    monkeypatch.setattr(egress.pacing, "_clock", lambda _: clock())
    from functools import partial
    from app.ingest import runtime
    monkeypatch.setattr(runtime, "get_ingest_core", dispatch_core)
    monkeypatch.setattr(egress, "_admit", lambda **_: (None, None, None))
    monkeypatch.setattr(egress, "mairui_get", partial(mairui_get, transport=lambda *_a, **_kw:
                                                     pytest.fail("cutoff crossed before HTTP")))
    monkeypatch.setattr(bars, "history_path", lambda _: "/history/")
    source = bars.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    sender = world.transport if boundary == "direct_commit" else source
    assert consumer.process(world.engine, item, transport=sender, grant_reader=lambda _: grant,
                            clock=clock, stop=world.root/"STOP", halt=world.root/"HALT") == "failed"
    (row,), _, _ = facts(world)
    assert row.error_code == "daily_bars_batch_expired" and not world.calls
    assert row.attempted_at == (None if boundary == "pacing" else stamp)
    assert elapsed == pytest.approx([0.012 if boundary == "pacing" else 0])


def test_presend_network_pause_keeps_original_unattempted_intent(world, monkeypatch):
    from app.ingest.upstream import Signal
    item = queue(world)
    times = []
    def adapter(**kwargs):
        times.append(kwargs["clock"]())
        if len(times) == 1:
            return egress.EgressResult(0, None, Signal.NETWORK, [])
        kwargs["before_send"]()
        return egress.EgressResult(200, [], Signal.OK, [])
    monkeypatch.setattr(egress, "mairui_get", adapter)
    monkeypatch.setattr(bars, "history_path", lambda _: "/history/")
    source = bars.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    def run(seconds):
        return consumer.process(world.engine, item, transport=source, grant_reader=lambda _: GRANT,
                                clock=lambda: NOW + dt.timedelta(seconds=seconds),
                                stop=world.root / "STOP", halt=world.root / "HALTED")
    assert run(0) == run(59) == "delayed" and times == [NOW]
    assert facts(world)[0][0].attempted_at is None and facts(world)[0][0].status == "pending"
    assert run(60) == "done" and len(times) == 3
    (row,), (record,), _ = facts(world)
    assert row.id == item and record.stats["prior_stops"][0]["classification"] == "network"
    assert "response" not in record.stats and record.stats["settled"] == 2
