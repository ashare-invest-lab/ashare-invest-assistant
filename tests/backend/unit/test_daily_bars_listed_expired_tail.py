"""Listed gap recovery on disposable PG with fictional codes and fake HTTP."""

import datetime as dt
from dataclasses import replace

import pytest
from sqlalchemy import insert, select, update

from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata.daily_bars_outbox import enqueue
from tests.backend.unit.test_daily_bars_consumer_c2 import DAY, GRANT, facts, world  # noqa: F401

A, B, C = "999991.SH", "999992.SH", "999993.SH"
CODES = [A, B, C]
EXTRA = "999994.SH"
NOV18 = dt.date(2026, 11, 18)
ONE_DAY = dt.timedelta(days=1)
EXPIRED = "daily_bars_batch_expired"
PROOF_KEYS = {"plan", "reserved", "settled"}


def _at(day, hour, minute=0):
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


def _pages(day, codes):
    return [[code, day.isoformat(), day.isoformat()] for code in codes]


@pytest.fixture
def listed(world, monkeypatch):
    world.grant = replace(GRANT, end=_at(NOV18 + 2 * ONE_DAY, 0))
    monkeypatch.setattr(bars, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 1)
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: CODES)
    with world.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": day, "is_open": True} for day in (DAY + ONE_DAY, NOV18, NOV18 + ONE_DAY)
        ])
    return world


def _gates(world, now):
    return dict(clock=lambda: now, grant_reader=lambda _: world.grant,
                stop=world.root / "STOP", halt=world.root / "HALTED")


def _enqueue(world, now, *, seq=0, remaining=None):
    with world.engine.begin() as conn:
        assert enqueue(
            conn, user_id=world.grant.user_id, trade_date=now.date(), now=now,
            batch_kind="backfill", batch_seq=seq, window_trading_days=1,
            universe="listed_sh_sz", remaining=remaining,
            grant_reader=lambda _: world.grant,
        ) == 1
        return conn.execute(select(outbox).where(outbox.c.batch_seq == seq)).one()


def _state(world, item_id):
    items, runs, _ = facts(world)
    item = next(row for row in items if row.id == item_id)
    stats = next(run.stats for run in runs if run.id == item.pipeline_run_id)
    return item, stats


def _process(world, item_id, now, *, transport=None):
    return consumer.process(
        world.engine, item_id, transport=transport or world.transport,
        continue_batches=True, **_gates(world, now),
    )


def _scan(world, now):
    return consumer.enqueue_listed_gaps(world.engine, **_gates(world, now))


def _expire(world, item_id, day, tail):
    pending, stats = _state(world, item_id)
    assert (pending.status, pending.attempted_at) == ("pending", None)
    assert stats["remaining"] == tail and PROOF_KEYS.isdisjoint(stats)
    assert _process(world, item_id, _at(day, 22, 45)) == "failed"
    expired, stats = _state(world, item_id)
    assert (expired.status, expired.attempted_at, expired.error_code) == ("failed", None, EXPIRED)
    assert stats["remaining"] == tail and PROOF_KEYS.isdisjoint(stats)


def _send_then_continue(world, item_id, now, plan):
    assert _process(world, item_id, now) == "done"
    item, stats = _state(world, item_id)
    assert item.error_code == consumer.RESUME_PENDING and item.attempted_at == now
    assert stats["plan"] == plan and stats["reserved"] == stats["settled"] == 1
    assert consumer._resume(world.engine, **_gates(world, now + dt.timedelta(minutes=1)))
    (child,) = [row for row in facts(world)[0] if row.batch_seq == item.batch_seq + 1]
    return child


@pytest.mark.parametrize(("sent", "scan_hour", "scan_minute"), [
    pytest.param(1, 19, 0, id="sent-a-recovers-bc"),
    pytest.param(2, 22, 44, id="sent-a-then-b-recovers-c"),
])
def test_listed_expired_continuation_recovers_exact_tail(listed, monkeypatch, sent, scan_hour, scan_minute):
    item = _enqueue(listed, _at(DAY, 19))
    for index in range(sent):
        item = _send_then_continue(
            listed, item.id, _at(DAY, 19, 5 * index), _pages(DAY, CODES[index:]),
        )
        assert listed.calls == CODES[:index + 1]

    tail = _pages(DAY, CODES[sent:])
    _expire(listed, item.id, DAY, tail)
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: [*CODES, EXTRA])
    before_items, before_runs, written = facts(listed)
    tomorrow = DAY + ONE_DAY
    for closed in (_at(tomorrow, 17, 15), _at(tomorrow, 22, 45)):
        assert _scan(listed, closed) == 0
        assert facts(listed) == (before_items, before_runs, written)

    now = _at(tomorrow, scan_hour, scan_minute)
    assert _scan(listed, now) == 1
    items, runs, count = facts(listed)
    assert len(items) == len(runs) == sent + 2
    assert count == written == sent
    old_ids = {row.id for row in before_items}
    (new,) = [row for row in items if row.id not in old_ids]
    assert (new.status, new.attempted_at, new.created_at, new.trade_date) == ("pending", None, now, DAY)
    assert (new.batch_kind, new.window_trading_days) == ("backfill", 1)
    stats = next(run.stats for run in runs if run.id == new.pipeline_run_id)
    assert stats["universe"] == "listed_sh_sz"
    assert stats["remaining"] == tail
    assert _scan(listed, now) == 0
    assert facts(listed) == (items, runs, count)
    assert listed.calls == CODES[:sent]


def _mark_attempted_failure(world, item, now, *, reason=EXPIRED, proof=None):
    # Seed historical intent and audit records only, using the disposable fixture.
    with world.engine.begin() as conn:
        conn.execute(update(outbox).where(outbox.c.id == item.id).values(
            status="failed", attempted_at=now, finished_at=now, error_code=reason,
        ))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == item.pipeline_run_id).values(
            status="failed", finished_at=now, error=reason,
            stats=pipeline_runs.c.stats.concat(proof or {}),
        ))


def _assert_no_recovery(world, day):
    before = facts(world)
    calls = world.calls.copy()
    assert _scan(world, _at(day + ONE_DAY, 19)) == 0
    assert facts(world) == before
    assert world.calls == calls


@pytest.mark.parametrize("attempted", [False, True], ids=["unattempted", "attempted"])
def test_listed_expired_remaining_without_earlier_proof_is_blocked(listed, attempted):
    tail = _pages(DAY, [B, C])
    item = _enqueue(listed, _at(DAY, 19), remaining=tail)
    if attempted:
        _mark_attempted_failure(listed, item, _at(DAY, 22, 45))
    else:
        _expire(listed, item.id, DAY, tail)
    _, stats = _state(listed, item.id)
    assert stats["remaining"] == tail and PROOF_KEYS.isdisjoint(stats)
    _assert_no_recovery(listed, DAY)


def test_listed_expired_tail_does_not_bypass_nov18_ambiguous_attempt(listed):
    old = _enqueue(listed, _at(NOV18, 19), remaining=_pages(NOV18, [C]))
    _mark_attempted_failure(listed, old, _at(NOV18, 19), reason="daily_bars_halt_cleared")
    proven = _enqueue(listed, _at(NOV18, 19, 5), seq=1)
    _mark_attempted_failure(
        listed, proven, _at(NOV18, 19, 5),
        proof={"plan": _pages(NOV18, CODES), "reserved": 1, "settled": 1},
    )
    tail = _pages(NOV18, [B, C])
    child = _enqueue(listed, _at(NOV18, 19, 6), seq=2, remaining=tail)
    _expire(listed, child.id, NOV18, tail)
    _assert_no_recovery(listed, NOV18)


@pytest.mark.parametrize("blocker", ["pending", "running", "halted", "resume-pending"])
def test_listed_expired_tail_does_not_fork_blocked_chain(listed, blocker):
    parent = _enqueue(listed, _at(DAY, 19))
    child = _send_then_continue(listed, parent.id, _at(DAY, 19), _pages(DAY, CODES))
    _expire(listed, child.id, DAY, _pages(DAY, [B, C]))
    # Recreate a durable blocker in the older row while the newest tail is expired.
    with listed.engine.begin() as conn:
        values = (dict(status="done", error_code=consumer.RESUME_PENDING)
                  if blocker == "resume-pending"
                  else dict(status=blocker, attempted_at=None, finished_at=None))
        conn.execute(update(outbox).where(outbox.c.id == parent.id).values(**values))
    _assert_no_recovery(listed, DAY)


def test_listed_hard_stop_does_not_derive_next_day_intent(listed, monkeypatch):
    parent = _enqueue(listed, _at(DAY, 19))
    child = _send_then_continue(listed, parent.id, _at(DAY, 19), _pages(DAY, CODES))
    monkeypatch.setattr(bars, "persist_halt", lambda *_: False)

    def hard_stop(code, *_):
        listed.calls.append(code)
        return 500, None

    assert _process(listed, child.id, _at(DAY, 19, 5), transport=hard_stop) == "halted"
    halted, _ = _state(listed, child.id)
    assert (halted.status, halted.error_code) == ("halted", "daily_bars_halt_persist_failed")
    assert listed.calls == [A, B]
    _assert_no_recovery(listed, DAY)
