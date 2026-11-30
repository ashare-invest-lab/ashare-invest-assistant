"""Wake recovery from disposable PG intents using fictional bars and an in-memory queue."""

import datetime as dt
import json
from unittest.mock import Mock

import pytest
from sqlalchemy import update

from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import securities
from app.marketdata.daily_bars_recovery import APPROVAL_FIELDS
from tests.backend.unit import test_daily_bars_recover_552 as cases

c2_world, plan, world = cases.c2_world, cases.plan, cases.recovery


@pytest.mark.parametrize("reason", ["protected-window", "egress-pause"])
def test_recovery_wakes_and_dispatches(world, capsys, monkeypatch, reason):
    world.now = cases.SCAN.replace(hour=16, minute=30)
    with world.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == cases.EXCLUDED)
                     .values(listing_status="listed"))
    item, submitted = cases._submit(world, capsys)
    if reason == "protected-window":
        world.now = world.now.replace(hour=17, minute=0)
        resume = world.now.replace(minute=45)
    else:
        resume = world.now + dt.timedelta(minutes=5)
        with world.engine.begin() as conn:
            conn.execute(update(licences).values(paused_until=resume))
    before = cases.c2.facts(world)
    assert cases._process(world, item.id) == "delayed"
    assert (cases.c2.facts(world), world.calls) == (before, [])

    queue, jobs = world.queue, cases.jobs
    cases.consumer.wake_delayed(world.engine, queue, clock=world.gates["clock"],
                                stop=world.gates["stop"], halt=world.gates["halt"])
    queue.zadd.assert_called_once()
    (key, members), _ = queue.zadd.call_args
    ((payload, score),) = members.items()
    task = "daily_bars_recover"
    assert (key, score) == (jobs.DELAYED_KEY, resume.timestamp())
    args = json.loads(submitted)["args"]
    assert set(APPROVAL_FIELDS) <= args.keys()
    assert json.loads(payload) == {"task": task, "args": args, "enqueued_at": int(score)}

    world.now = resume
    monkeypatch.setattr(jobs, "slot_jobs", lambda *_: [])
    ordinary = Mock(side_effect=AssertionError("recovery must never fall back to fetch"))
    monkeypatch.setitem(jobs.TASKS, "daily_bars_fetch", ordinary)
    queue.zrangebyscore.return_value, queue.zrem.return_value = [payload], 1
    assert jobs.beat_slots(world.settings, queue, resume) == [task]
    with monkeypatch.context() as unregistered:
        unregistered.delitem(jobs.TASKS, task)
        assert jobs.worker_tick(world.settings, queue) == [(task, "unknown")]
    assert (cases.c2.facts(world), world.calls) == (before, [])

    queue.messages.append(payload)
    enqueue = Mock(wraps=cases.outbox.enqueue)
    monkeypatch.setattr(cases.outbox, "enqueue", enqueue)
    assert jobs.worker_tick(world.settings, queue) == [(task, "ok")]
    enqueue.assert_called_once()
    assert enqueue.call_args.kwargs["approval"] == {field: args[field] for field in APPROVAL_FIELDS}
    ordinary.assert_not_called()
    assert cases.c2.facts(world) == before
    assert cases._process(world, item.id) == "done"
    assert cases._process(world, item.id) == "noop"
    assert world.calls == list(cases.planning.CODES)
    assert cases.c2.facts(world)[2] == 4
    assert [cases._row(world, code).source_licence_id for code in world.calls] == [world.grant.licence_id] * 4
