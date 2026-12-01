"""Routine daily-bar miss alerts use a disposable PG and an injected transport."""
import datetime as dt

import pytest
from app.ingest.daily_bars_plan import BEIJING

from tests.backend.unit import test_daily_bars_consumer_c2 as c2

world = c2.world
AFTER_WINDOW = dt.datetime.combine(c2.DAY + dt.timedelta(days=1), dt.time(), BEIJING)
ALERT = "daily_bars_routine_missed"


def tick(world, clock):
    return c2.implementation().tick(
        world.engine, transport=world.transport, grant_reader=lambda _: world.grant,
        clock=clock, stop=world.root / "STOP", halt=world.root / "HALTED",
    )


def alerts(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(ALERT)]


def test_unsent_expiry_warns_once_for_committed_routine_batch(world, caplog):
    batch = c2.queue(world)
    assert tick(world, lambda: AFTER_WINDOW) == 1
    items, runs, count = c2.facts(world)
    assert (items[0].status, items[0].attempted_at) == ("failed", None)
    assert items[0].error_code == runs[0].error == "daily_bars_batch_expired"
    assert world.calls == [] and count == 0
    expected = [f"{ALERT} trade_date={c2.DAY} outbox_id={batch} reason=daily_bars_batch_expired"]
    assert alerts(caplog) == expected
    assert tick(world, lambda: AFTER_WINDOW) == 0
    assert alerts(caplog) == expected
    assert (items, runs, count) == c2.facts(world)


def test_expiry_after_first_send_is_not_a_miss(world, caplog):
    c2.queue(world)
    assert tick(world, lambda: AFTER_WINDOW if world.calls else c2.NOW) == 1
    items, _, _ = c2.facts(world)
    assert items[0].attempted_at is not None and len(world.calls) == 1
    assert items[0].status == "failed" and items[0].error_code == "daily_bars_batch_expired"
    assert not alerts(caplog)


def test_success_with_or_without_a_new_request_is_not_a_miss(world, caplog):
    c2.queue(world)
    assert tick(world, lambda: c2.NOW) == 1
    c2.queue(world, seq=1)
    assert tick(world, lambda: c2.NOW) == 1
    items, runs, count = c2.facts(world)
    assert [i.status for i in items] == ["done", "done"]
    assert items[0].attempted_at is not None and items[1].attempted_at is None
    assert all(run.status == "ok" for run in runs)
    assert count == len(world.calls) == 2
    assert not alerts(caplog)


@pytest.mark.parametrize("kind,window", [("backfill", 1), ("daily", 1)])
def test_unsent_nonroutine_expiry_is_not_a_routine_miss(world, caplog, kind, window):
    c2.queue(world, kind=kind, window=window)
    assert tick(world, lambda: AFTER_WINDOW) == 1
    items, _, _ = c2.facts(world)
    assert items[0].error_code == "daily_bars_batch_expired" and items[0].attempted_at is None
    assert not world.calls and not alerts(caplog)
