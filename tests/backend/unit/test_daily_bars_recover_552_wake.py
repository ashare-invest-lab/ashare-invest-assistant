"""Wake recovery from disposable PG intents using fictional bars and an in-memory queue."""

from app.db.tables.market import securities
from sqlalchemy import update

from tests.backend.unit import test_daily_bars_recover_552 as cases

c2_world, plan, world = cases.c2_world, cases.plan, cases.recovery


def test_recovery_wakes_and_dispatches_after_protected_window(world, capsys):
    world.now = cases.SCAN.replace(hour=16, minute=30)
    with world.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == cases.EXCLUDED)
                     .values(listing_status="listed"))
    item, _ = cases._submit(world, capsys)
    world.now = world.now.replace(hour=17, minute=0)
    resume = world.now.replace(minute=45)
    cases._process(world, item.id)
    assert world.calls == []

    cases._wake(world)
    world.queue.zadd.assert_called_once()
    (key, members), _ = world.queue.zadd.call_args
    (score,) = members.values()
    assert (key, score) == (cases.jobs.DELAYED_KEY, resume.timestamp())

    world.now = resume
    assert cases.jobs.beat_slots(world.settings, world.queue, resume) == ["daily_bars_recover"]
    assert cases.jobs.worker_tick(world.settings, world.queue) == [("daily_bars_recover", "ok")]
    for _ in range(2):
        cases._process(world, item.id)
    assert world.calls == list(cases.planning.CODES)
