"""#552 升级回归。仅使用隔离的临时 PG、虚构行情和假 transport。"""

import datetime as dt
import json
import uuid
from types import SimpleNamespace

import pytest
from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars_consumer as consumer
from app.ingest.daily_bars import KIND, DailyBarsGrant
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_recovery as rules
from app.workers import jobs
from sqlalchemy import Row, insert, select, update

from tests.backend.unit import test_daily_bars_recover_552 as base

c2_world = base.c2_world
plan = base.plan
recovery = base.recovery

DAY = base.DAY
DAY_TEXT = DAY.isoformat()
COOLDOWN = dt.timedelta(seconds=61)
type RowsById = dict[uuid.UUID, Row]


def _legacy_approval(
    world: SimpleNamespace,
    grant: DailyBarsGrant,
    codes: tuple[str, ...],
) -> dict[str, object]:
    frozen = {str(grant.user_id): {"codes": list(codes), "licence_id": str(grant.licence_id)}}
    return {
        "approved_scope": rules.digest(DAY, rules.TAG, frozen),
        "frozen_targets": frozen,
        "max_calls": 5,
        "approved_on": world.now.date().isoformat(),
    }


def _legacy_message(task: str, args: dict[str, object], stamp: dt.datetime) -> str:
    # Seed the persisted format directly so changes to producers cannot hide the regression.
    return json.dumps(
        {"task": task, "args": args, "enqueued_at": int(stamp.timestamp())}, sort_keys=True
    )


def _stop_with_429(world: SimpleNamespace, item_id: uuid.UUID) -> None:
    assert base._process(world, item_id, lambda _: (429, None)) == "failed"
    stats = base._item(world, item_id)["stats"]
    assert stats["recovery_tag_stopped"] is True
    assert consumer.RECOVERY_STOPPED in stats["issues"]
    assert world.calls == [base.A]
    world.calls.clear()


def _poll(world: SimpleNamespace, day: dt.date = DAY) -> None:
    def send(code: str, first: dt.date, last: dt.date) -> tuple[int, market.DailyBar]:
        assert first == last == day
        assert code in base.CODES
        world.calls.append(code)
        return 200, base._bar(code, day)

    for _ in range(3):
        base._wake(world)
        consumer.tick(world.engine, transport=send, **world.gates)


def _legacy_retry_stats(until: dt.datetime) -> dict[str, object]:
    return {
        "plan": [[code, DAY_TEXT, DAY_TEXT] for code in base.CODES],
        "reserved": 0,
        "settled": 0,
        "retry_at": until.isoformat(),
        "issues": ["daily_bars_quota_deferred"] * len(base.CODES),
    }


def _expire_original(world: SimpleNamespace, item_id: uuid.UUID) -> None:
    # The old routine must already be terminal when the legacy recovery is polled.
    assert base._process(world, item_id) == "failed"
    assert base._item(world, item_id)["error_code"] == "daily_bars_batch_expired"
    assert world.calls == []


def _snapshot(world: SimpleNamespace) -> tuple[RowsById, RowsById]:
    items, runs, _ = base.c2.facts(world)
    return {row.id: row for row in items}, {row.id: row for row in runs}


def _apply_fresh(
    world: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    expected_codes: tuple[str, ...],
    old_rows: tuple[RowsById, RowsById],
) -> None:
    world.now += dt.timedelta(seconds=1)
    assert base._run(world, *base._approve(world, capsys, cap=5)) == 0
    base._dispatch(world)

    old_items, old_runs = old_rows
    (new,) = [item for item in base._batches(world) if item.id not in old_items]
    assert (new.status, new.attempted_at) == ("pending", None)
    assert new.pipeline_run_id not in old_runs

    _poll(world)

    assert world.calls == list(expected_codes)
    saved = base._item(world, new.id)
    assert saved["status"] == "done"
    assert (saved["stats"]["reserved"], saved["stats"]["settled"]) == (len(expected_codes),) * 2

    items, runs = _snapshot(world)
    assert items.keys() - old_items.keys() == {new.id}
    assert runs.keys() - old_runs.keys() == {new.pipeline_run_id}
    assert {item_id: items[item_id] for item_id in old_items} == old_items
    assert {run_id: runs[run_id] for run_id in old_runs} == old_runs


@pytest.mark.parametrize("source", ["jobs", "jobs:delayed"])
def test_legacy_recovery_message_without_approved_at_fails_closed(
    recovery: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    source: str,
) -> None:
    world = recovery
    _expire_original(world, world.original)
    first, _ = base._submit(world, capsys, cap=5)
    codes = base.CODES[1:]
    other = base._other_owner(world, codes)
    delivery = world.now + COOLDOWN
    args = {
        "trade_date": DAY_TEXT,
        "user_id": str(other.user_id),
        "codes": list(codes),
        "recovery": rules.TAG,
        **_legacy_approval(world, other, codes),
    }
    message = _legacy_message(
        market.DAILY_BARS_RECOVER, args, world.now if source == "jobs" else delivery,
    )

    _stop_with_429(world, first.id)
    # Make B the sole eligible original owner when its already queued message arrives.
    with world.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == first.user_id).values(status="rejected"))
    assert base._enqueue(world, base.CREATED, grant=other) == 1
    with world.engine.connect() as conn:
        original = conn.scalar(select(outbox.c.id).where(outbox.c.user_id == other.user_id))
    assert original is not None
    _expire_original(world, original)
    # These old messages have no outbox of their own. Preserve all rows already present.
    old_rows = _snapshot(world)

    world.now = delivery
    seen = set()
    for _ in range(3):
        if source == "jobs":
            world.queue.lpush(jobs.QUEUE_KEY, message)
        else:
            world.queue.zadd(jobs.DELAYED_KEY, {message: delivery.timestamp()})
        world.queue.zadd.reset_mock()
        jobs.beat_slots(world.settings, world.queue, world.now)
        assert jobs.worker_tick(world.settings, world.queue) == [
            (market.DAILY_BARS_RECOVER, "blocked"),
        ]

        (new,) = [item for item in base._batches(world) if item.id not in old_rows[0]]
        seen.add(new.id)
        saved = base._item(world, new.id)
        assert saved["error_code"] == consumer.RECOVERY_STOPPED
        assert consumer.RECOVERY_STOPPED in saved["stats"]["issues"]
        base._assert_recovery_requires_apply(saved)
        assert base._charges(saved) == (0, 0)
        _poll(world)
        assert world.calls == []
        world.queue.zadd.assert_not_called()

    items, runs = _snapshot(world)
    old_items, old_runs = old_rows
    assert items.keys() - old_items.keys() == seen == {new.id}
    assert runs.keys() - old_runs.keys() == {new.pipeline_run_id}
    run = runs[new.pipeline_run_id]
    assert (run.error, run.finished_at) == (consumer.RECOVERY_STOPPED, new.finished_at)
    assert {item_id: items[item_id] for item_id in old_items} == old_items
    assert {run_id: runs[run_id] for run_id in old_runs} == old_runs
    assert world.queue.messages == []
    assert world.queue.zrangebyscore(jobs.DELAYED_KEY, 0, float("inf")) == []
    _apply_fresh(world, capsys, codes, (items, runs))


def test_legacy_egress_denied_retry_intent_fails_closed_after_upgrade(
    recovery: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = recovery
    _expire_original(world, world.original)
    grant = world.grant
    until = world.now + dt.timedelta(minutes=1)
    stats = {
        **market._empty_stats(grant.user_id, 1),
        **_legacy_retry_stats(until),
        "codes_filter": list(base.CODES),
        "recovery": {
            **_legacy_approval(world, grant, base.CODES),
            "tag": rules.TAG,
            "requested_at": world.now.isoformat(),
        },
    }
    # The old consumer left a pending row after egress denied before the send.
    with world.engine.begin() as conn:
        run_id = conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                step="daily_bars.fetch",
                run_date=DAY,
                status="running",
                started_at=world.now,
                stats=stats,
            )
            .returning(pipeline_runs.c.id)
        ).scalar_one()
        item_id = conn.execute(
            insert(outbox)
            .values(
                pipeline_run_id=run_id,
                idempotency_key=f"{grant.user_id}:{DAY_TEXT}:1:backfill:0:recover={rules.TAG}",
                kind=KIND,
                trade_date=DAY,
                user_id=grant.user_id,
                window_trading_days=1,
                batch_kind="backfill",
                batch_seq=0,
                source_licence_id=grant.licence_id,
                receipt_id=grant.receipt_id,
                receipt_digest=grant.digest,
                status="pending",
                attempted_at=None,
                created_at=world.now,
            )
            .returning(outbox.c.id)
        ).scalar_one()

    old_rows = _snapshot(world)
    base._wake(world)  # The old future retry must not be rescheduled either.
    world.now = until + dt.timedelta(seconds=1)
    _poll(world)

    items, runs = _snapshot(world)
    saved = runs[run_id].stats if run_id in runs else {}
    assert (
        len(world.calls), saved.get("reserved"), saved.get("settled"), world.queue.zadd.call_count
    ) == (0, 0, 0, 0)
    assert items[item_id] == old_rows[0][item_id]
    assert runs[run_id] == old_rows[1][run_id]
    assert (items, runs) == old_rows
    _apply_fresh(world, capsys, base.CODES, old_rows)


def test_legacy_routine_message_without_approved_at_still_sends(
    recovery: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = recovery
    first, _ = base._submit(world, capsys)
    day = world.now.date()
    args = {"trade_date": day.isoformat(), "user_id": str(world.grant.user_id)}
    message = _legacy_message(market.DAILY_BARS_FETCH, args, world.now)
    world.queue.lpush(jobs.QUEUE_KEY, message)
    _stop_with_429(world, first.id)

    world.now += COOLDOWN
    assert jobs.worker_tick(world.settings, world.queue) == [(market.DAILY_BARS_FETCH, "ok")]
    _poll(world, day)

    assert world.calls == list(base.CODES)
    items, _ = _snapshot(world)
    (routine,) = [item for item in items.values() if item.trade_date == day]
    assert routine.status == "done"


def test_legacy_routine_egress_denied_retry_intent_still_sends(recovery: SimpleNamespace) -> None:
    world = recovery
    world.now = base.CREATED
    until = world.now + dt.timedelta(minutes=1)
    original = base._item(world, world.original)
    assert (original["status"], original["attempted_at"]) == ("pending", None)
    with world.engine.begin() as conn:
        conn.execute(
            update(pipeline_runs).where(pipeline_runs.c.id == original["pipeline_run_id"]).values(
                stats={**original["stats"], **_legacy_retry_stats(until)},
            )
        )

    world.now = until + dt.timedelta(seconds=1)
    _poll(world)

    saved = base._item(world, world.original)
    assert saved["status"] == "done"
    assert world.calls == list(base.CODES)
    assert (saved["stats"]["reserved"], saved["stats"]["settled"]) == (3, 3)


def _insert_legacy_recovery(
    world: SimpleNamespace,
    *,
    batch_seq: int = 0,
    attempted_at: dt.datetime | None = None,
    finished_at: dt.datetime | None = None,
    extra_stats: dict[str, object] | None = None,
) -> uuid.UUID:
    grant = world.grant
    stats = {
        **market._empty_stats(grant.user_id, 1),
        "codes_filter": list(base.CODES),
        "recovery": {
            **_legacy_approval(world, grant, base.CODES),
            "tag": rules.TAG,
            "requested_at": world.now.isoformat(),
        },
        **(extra_stats or {}),
    }
    with world.engine.begin() as conn:
        run_id = conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                step="daily_bars.fetch",
                run_date=DAY,
                status="failed" if finished_at else "running",
                started_at=world.now,
                finished_at=finished_at,
                stats=stats,
            )
            .returning(pipeline_runs.c.id)
        ).scalar_one()
        return conn.execute(
            insert(outbox)
            .values(
                pipeline_run_id=run_id,
                idempotency_key=(
                    f"{grant.user_id}:{DAY_TEXT}:1:backfill:{batch_seq}:recover={rules.TAG}"
                ),
                kind=KIND,
                trade_date=DAY,
                user_id=grant.user_id,
                window_trading_days=1,
                batch_kind="backfill",
                batch_seq=batch_seq,
                source_licence_id=grant.licence_id,
                receipt_id=grant.receipt_id,
                receipt_digest=grant.digest,
                status="failed" if finished_at else "pending",
                attempted_at=attempted_at,
                created_at=world.now,
                finished_at=finished_at,
            )
            .returning(outbox.c.id)
        ).scalar_one()


def _poll_intent(world: SimpleNamespace, item_id: uuid.UUID) -> None:
    # Exercise direct delivery before tick can turn a crashed routine into a file halt.
    for _ in range(3):
        base._process(world, item_id)
    _poll(world)


@pytest.mark.parametrize("status", ["pending", "running"])
def test_recovery_blocked_by_uncertain_routine_row_cross_scope(
    recovery: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    status: str,
) -> None:
    world = recovery
    original = base._item(world, world.original)
    # Model the committed first reservation in isolated PG, with no response or HALT.
    with world.engine.begin() as conn:
        conn.execute(
            update(outbox)
            .where(outbox.c.id == world.original)
            .values(status=status, attempted_at=base.CREATED)
        )
        conn.execute(
            update(pipeline_runs)
            .where(pipeline_runs.c.id == original["pipeline_run_id"])
            .values(
                stats={
                    **original["stats"],
                    "plan": [[code, DAY_TEXT, DAY_TEXT] for code in base.CODES],
                    "reserved": 1,
                    "settled": 0,
                }
            )
        )

    item, message = base._submit(world, capsys)
    assert "approved_at" in json.loads(message)
    assert not world.gates["halt"].exists()
    assert not consumer.halt_file(world.gates["halt"], True).exists()
    old_items, old_runs = _snapshot(world)

    _poll_intent(world, item.id)

    assert (world.calls, base._charges(base._item(world, item.id))) == ([], (0, 0))
    items, runs = _snapshot(world)
    assert items[item.id] == old_items[item.id]
    assert runs[item.pipeline_run_id] == old_runs[item.pipeline_run_id]


def test_cross_day_recovery_retry_at_does_not_delay_next_routine(
    recovery: SimpleNamespace,
) -> None:
    world = recovery
    next_routine = base.SCAN.replace(hour=17, minute=15)
    retry = next_routine.replace(minute=40)
    world.now = base.CREATED.replace(hour=19, minute=0)
    _insert_legacy_recovery(
        world,
        attempted_at=world.now,
        extra_stats={**_legacy_retry_stats(retry), "reserved": 1, "settled": 1},
    )
    world.now = next_routine
    _expire_original(world, world.original)

    base._assert_next_routine_lands(world, now=next_routine)


def test_legacy_run_with_only_issues_stays_closed(recovery: SimpleNamespace) -> None:
    world = recovery
    world.now = base.SCAN.replace(hour=17, minute=45)
    _expire_original(world, world.original)
    finished_at = world.now + dt.timedelta(seconds=1)
    _insert_legacy_recovery(
        world,
        finished_at=finished_at,
        extra_stats={"issues": [consumer.RECOVERY_STOPPED]},
    )
    item_id = _insert_legacy_recovery(world, batch_seq=1)
    old_rows = _snapshot(world)
    world.now = finished_at

    _poll_intent(world, item_id)

    assert world.calls == []
    assert _snapshot(world) == old_rows


def test_legacy_pending_recovery_intent_without_approved_at(recovery: SimpleNamespace) -> None:
    world = recovery
    world.now = base.SCAN.replace(hour=17, minute=46)
    _expire_original(world, world.original)
    item_id = _insert_legacy_recovery(world)
    old_rows = _snapshot(world)

    _poll_intent(world, item_id)

    assert world.calls == []
    assert _snapshot(world) == old_rows
