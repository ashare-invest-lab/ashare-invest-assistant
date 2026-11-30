"""Listed recovery across two rollovers on disposable PG with fictional codes and fake HTTP."""

from dataclasses import replace

import pytest
from app.db.tables.market import trading_calendar
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from sqlalchemy import insert

from tests.backend.unit.test_daily_bars_consumer_c2 import facts, world  # noqa: F401
from tests.backend.unit.test_daily_bars_listed_expired_tail import (
    CODES,
    DAY,
    EXPIRED,
    EXTRA,
    ONE_DAY,
    PROOF_KEYS,
    A,
    B,
    C,
    _at,
    _enqueue,
    _expire,
    _gates,
    _pages,
    _process,
    _scan,
    _send_then_continue,
    _state,
    listed,  # noqa: F401
)

SECOND_OPEN = DAY + ONE_DAY
# The third session is open in this synthetic calendar.
THIRD_OPEN = SECOND_OPEN + ONE_DAY


@pytest.fixture
def rollovers(listed):  # noqa: F811
    listed.grant = replace(listed.grant, end=_at(THIRD_OPEN + ONE_DAY, 0))
    with listed.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=THIRD_OPEN, is_open=True))
    return listed


def _send_a_and_continue(state):
    parent = _enqueue(state, _at(DAY, 19))
    child = _send_then_continue(state, parent.id, _at(DAY, 19), _pages(DAY, CODES))
    item, stats = _state(state, child.id)
    assert (item.status, item.attempted_at) == ("pending", None)
    assert PROOF_KEYS.isdisjoint(stats)
    assert stats["remaining"] == _pages(DAY, [B, C])
    assert state.calls == [A]
    assert facts(state)[2] == 1
    return child


def _send_b_then_expire_before_c(state, child, created_day):
    sent_at = _at(created_day, 19, 5)
    assert _process(state, child.id, sent_at) == "done"
    item, stats = _state(state, child.id)
    assert (item.status, item.error_code, item.attempted_at) == (
        "done", "daily_bars_resume_pending", sent_at,
    )
    assert stats["plan"] == _pages(DAY, [B, C])
    assert stats["reserved"] == stats["settled"] == 1

    items, runs, written = facts(state)
    assert not consumer._resume(state.engine, **_gates(state, _at(created_day, 22, 45)))
    expired, stats = _state(state, child.id)
    assert (expired.status, expired.error_code, expired.attempted_at) == ("done", EXPIRED, sent_at)
    assert stats["plan"] == _pages(DAY, [B, C])
    assert stats["reserved"] == stats["settled"] == 1
    after_items, after_runs, after_written = facts(state)
    assert {row.id for row in after_items} == {row.id for row in items}
    assert {row.id for row in after_runs} == {row.id for row in runs}
    assert state.calls == [A, B]
    assert after_written == written == 2


def _assert_one_recovery(state, now, codes):
    before_items, before_runs, before_written = facts(state)
    before_calls = state.calls.copy()
    queued = _scan(state, now)
    snapshot = facts(state)
    items, runs, written = snapshot
    assert _scan(state, now) == 0
    assert facts(state) == snapshot
    assert state.calls == before_calls
    assert written == before_written
    assert queued == 1
    old_ids = {row.id for row in before_items}
    assert len(items) == len(before_items) + 1
    assert len(runs) == len(before_runs) + 1
    (new,) = [row for row in items if row.id not in old_ids]
    assert (new.status, new.attempted_at, new.created_at, new.trade_date) == ("pending", None, now, DAY)
    assert (new.batch_kind, new.window_trading_days) == ("backfill", 1)
    stats = next(run.stats for run in runs if run.id == new.pipeline_run_id)
    assert stats["universe"] == "listed_sh_sz"
    assert PROOF_KEYS.isdisjoint(stats)
    assert stats["remaining"] == _pages(DAY, codes)
    return new


def _assert_only_c_next_open(state, monkeypatch, day):
    monkeypatch.setattr(bars, "listed_sh_sz_history_codes", lambda *_: [*CODES, EXTRA])
    before = facts(state)
    # Check both time gates before a pending C could independently block the scan.
    for hour, minute in ((17, 15), (22, 45)):
        assert _scan(state, _at(day, hour, minute)) == 0
        assert facts(state) == before
    assert state.calls == [A, B]
    _assert_one_recovery(state, _at(day, 19), [C])


def test_listed_two_rollovers_enqueue_only_c_on_third_open(rollovers, monkeypatch):
    child = _send_a_and_continue(rollovers)
    _expire(rollovers, child.id, DAY, _pages(DAY, [B, C]))
    recovered = _assert_one_recovery(rollovers, _at(SECOND_OPEN, 19), [B, C])
    _send_b_then_expire_before_c(rollovers, recovered, SECOND_OPEN)
    _assert_only_c_next_open(rollovers, monkeypatch, THIRD_OPEN)


def test_listed_without_unattempted_expiry_enqueues_only_c_next_open(rollovers, monkeypatch):
    child = _send_a_and_continue(rollovers)
    _send_b_then_expire_before_c(rollovers, child, DAY)
    _assert_only_c_next_open(rollovers, monkeypatch, SECOND_OPEN)
