"""通过 CLI、内存队列和一次性 PG 验证恢复；仅使用虚构数据和假 HTTP。"""

import datetime as dt
import json
import uuid
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.cli import __main__ as cli
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, securities
from app.db.tables.research import watchlist_items as watchlist
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, egress, runtime
from app.ingest.egress import HALT_HARD
from app.ingest.egress import mairui_get as isolated_egress
from app.marketdata import daily_bars as market
from app.marketdata import daily_bars_outbox as outbox
from app.marketdata import daily_bars_recovery as rules
from app.workers import jobs
from sqlalchemy import Row, RowMapping, delete, insert, select, update

from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit import test_daily_bars_recover_552_halt as halt_tests
from tests.backend.unit import test_daily_bars_recover_plan as planning
from tests.backend.unit.test_daily_bars_recover_plan import ONE, _bar, _seed

c2_world = c2.world
plan = planning.plan
wire_world = halt_tests.wire_world

A, B, C, EXCLUDED = planning.CODES
CODES = (A, B, C)
DAY, CREATED, SCAN = planning.DAY, planning.CREATED, planning.SCAN.replace(minute=0)
MIDNIGHT = SCAN.replace(hour=0)


@pytest.fixture
def recovery(plan: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    world = plan
    world.now, world.grants = SCAN, {world.grant.user_id: world.grant}
    world.gates = {"clock": lambda: world.now, "grant_reader": world.grants.get,
                   "stop": daily_lists.STOP, "halt": fetcher.HALT}
    with world.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == EXCLUDED)
                     .values(listing_status="delisted"))
        conn.execute(insert(watchlist).values(user_id=world.grant.user_id, security_code=EXCLUDED))
    world.original = c2.facts(world)[0][0].id
    messages: list[str] = []
    delayed: dict[str, float] = {}
    world.queue = Mock(messages=messages)
    world.queue.lpush.side_effect = lambda _, payload: messages.append(payload)
    world.queue.rpop.side_effect = lambda _: messages.pop(0) if messages else None
    world.queue.zadd.side_effect = lambda _, members: delayed.update(members)
    world.queue.zrangebyscore.side_effect = lambda _, low, high: [
        payload for payload, score in delayed.items() if low <= score <= high
    ]
    world.queue.zrem.side_effect = lambda _, payload: int(delayed.pop(payload, None) is not None)
    world.settings = world.settings.model_copy(update={"daily_bars_source": "mairui"})
    monkeypatch.setattr(jobs, "_engine", lambda _: world.engine)
    monkeypatch.setattr(jobs, "slot_jobs", lambda *_: [])
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: world.now.timestamp()))
    monkeypatch.setattr(outbox, "utcnow", lambda: world.now)
    monkeypatch.setattr(fetcher, "read_daily_bars_grant",
                        lambda *, user_id, **_: world.grants.get(user_id))
    return world


def _enqueue(world: SimpleNamespace, stamp: dt.datetime, day: dt.date = DAY,
             *, grant: fetcher.DailyBarsGrant | None = None) -> int:
    owner_grant = grant or world.grant
    with world.engine.begin() as conn:
        return outbox.enqueue(conn, user_id=owner_grant.user_id, trade_date=day, now=stamp,
                       grant_reader=lambda _: owner_grant)


def _transport(world, reply, day):
    def send(code: str, first: dt.date, last: dt.date) -> tuple[int, object]:
        assert first == last == day
        assert code in (*CODES, EXCLUDED)
        world.calls.append(code)
        return reply(code)
    return send


def _process(world, item_id, reply=lambda code: (200, _bar(code)), *, day=DAY):
    return consumer.process(world.engine, item_id, transport=_transport(world, reply, day),
                            continue_batches=True, **world.gates)


def _run(world: SimpleNamespace, *flags: str, day: str = str(DAY)) -> int:
    return cli.COMMANDS["daily-bars-recover"](["--trade-date", day, *flags], now=world.now,
                                             settings=world.settings, redis_client=world.queue)


def _fields(capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    return dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line)


def _approve(world: SimpleNamespace, capsys: pytest.CaptureFixture[str],
             cap: int | None = None) -> tuple[str, ...]:
    assert _run(world) == 0
    fields = _fields(capsys)
    return ("--apply", "--approved-scope", fields["scope_sha256"], "--max-calls",
            fields["requested_calls"] if cap is None else str(cap))

def _dispatch(world: SimpleNamespace) -> None:
    outcomes = jobs.worker_tick(world.settings, world.queue)
    assert outcomes and set(outcomes) <= {(market.DAILY_BARS_RECOVER, s) for s in ("ok", "expired")}


def _wake(world: SimpleNamespace) -> None:
    consumer.wake_delayed(world.engine, world.queue, clock=world.gates["clock"],
                          stop=world.gates["stop"], halt=world.gates["halt"])


def _batches(world: SimpleNamespace) -> list[Row]:
    items, runs, _ = c2.facts(world)
    assert {item.pipeline_run_id for item in items} == {run.id for run in runs}
    return [item for item in items if item.batch_kind == "backfill"]

def _item(world: SimpleNamespace, item_id: uuid.UUID) -> RowMapping:
    query = consumer.ITEMS.add_columns(consumer.pipeline_runs.c.status.label("run_status"))
    with world.engine.connect() as conn:
        return conn.execute(query.where(consumer.outbox.c.id == item_id)).mappings().one()


def _charges(saved):
    stats = saved["stats"]
    return stats.get("reserved", 0), stats.get("settled", 0)


def _assert_recovery_requires_apply(saved):
    assert saved["status"] == saved["run_status"] == "failed"
    assert saved["finished_at"] and saved["attempted_at"] is None
    reasons = [saved["error_code"] or "", *saved["stats"].get("issues", [])]
    assert any(
        reason == consumer.RECOVERY_STOPPED
        or reason.endswith(("_apply_required", "_requires_apply", "_reapply_required",
                            "_requires_reapply", "_approval_required"))
        for reason in reasons
    ), reasons


def _submit(
    world: SimpleNamespace, capsys: pytest.CaptureFixture[str], cap: int | None = None,
) -> tuple[Row, str]:
    assert _run(world, *_approve(world, capsys, cap)) == 0
    (message,) = world.queue.messages
    _dispatch(world)
    (item,) = _batches(world)
    assert (item.status, item.attempted_at) == ("pending", None)
    return item, message


def _other_owner(world: SimpleNamespace, codes: tuple[str, ...]) -> fetcher.DailyBarsGrant:
    grant = replace(world.grant, user_id=uuid.UUID(int=814), licence_id=uuid.UUID(int=815))
    world.grants[grant.user_id] = grant
    with world.engine.begin() as conn:
        conn.execute(insert(users).values(
            id=grant.user_id, username="fictional_overlap", display_name="fictional",
            role="user", status="approved", password_hash="unusable",
        ))
        conn.execute(insert(licences).values(
            id=grant.licence_id, user_id=grant.user_id, status="active",
        ))
        conn.execute(insert(watchlist).values(user_id=grant.user_id),
                     [{"security_code": code} for code in codes])
    return grant

SUSPENSION = market.DailyBar(A, DAY, "none", None, None, None, None, None, None, None, True)


def _row(world: SimpleNamespace, code: str) -> Row:
    with world.engine.connect() as conn:
        return conn.execute(select(daily_bars).where(
            daily_bars.c.code == code, daily_bars.c.trade_date == DAY,
        )).one()


@pytest.mark.parametrize("arrival", [
    "before-plan", "before-consume", "during-send", "positive-volume-suspension",
])
def test_existing_row_survives_recovery(
    recovery: SimpleNamespace, capsys: pytest.CaptureFixture[str], arrival: str,
) -> None:
    _seed(recovery, _bar(B))
    original = []

    def land_placeholder() -> None:
        _seed(recovery, replace(_bar(A), is_suspended=True)
              if arrival == "positive-volume-suspension" else SUSPENSION)
        original.append(_row(recovery, A))

    def reply(code: str) -> tuple[int, market.DailyBar]:
        if code == A and arrival == "during-send":
            land_placeholder()
        return 200, _bar(code)

    if arrival in {"before-plan", "positive-volume-suspension"}:
        land_placeholder()
    item, message = _submit(recovery, capsys)
    if arrival == "before-consume":
        land_placeholder()
    outcome = _process(recovery, item.id, reply)
    with capsys.disabled():
        print(f"{arrival}: calls={recovery.calls}")
    charged = [A, C] if arrival == "during-send" else [C]
    assert recovery.calls == charged
    expected_queue = [A, C] if arrival in {"before-consume", "during-send"} else [C]
    assert json.loads(message)["args"]["codes"] == expected_queue
    if arrival != "during-send":
        assert outcome == "done"
    stats = _item(recovery, item.id)["stats"]
    assert (stats["reserved"], stats["settled"]) == (len(charged), len(charged))
    assert [page[0] for page in stats["plan"][:stats["reserved"]]] == charged
    if arrival == "before-consume":
        assert stats["unfillable_this_batch"] == {"suspension_row_exists_unverified": 1}
    assert ([_row(recovery, A)], _row(recovery, C).close) == (original, ONE)
    if arrival == "positive-volume-suspension":
        assert _run(recovery) == 0
        fields = _fields(capsys)
        assert fields["remaining_gap"] == "1"
        assert fields["unfillable_this_batch_reasons"] == "suspension_row_exists_unverified:1"


@pytest.mark.parametrize(("phase", "gate"), [
    *(("cli", gate) for gate in ("bad-date", "stop", "halt", "routine-halt", "lock-window",
                                "latest-start", "intraday", "midnight", "over-limit", "overall-cap")),
    *(("worker", gate) for gate in ("halt", "stop", "next-midnight")),
    ("cli", "routine-db-halt"), ("consumer", "routine-db-halt"), ("routine", "no-db-halt"),
])
def test_apply_gate(
    recovery: SimpleNamespace, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch, phase: str, gate: str,
) -> None:
    if phase == "routine":
        _assert_next_routine_lands(recovery)
        return
    if gate == "routine-db-halt":
        approval = _approve(recovery, capsys) if phase == "cli" else None
        if phase == "consumer":
            _submit(recovery, capsys)
        with recovery.engine.begin() as conn:
            conn.execute(update(consumer.outbox).where(consumer.outbox.c.id == recovery.original)
                         .values(status="halted"))
            assert consumer._halted(conn, True) and not consumer._halted(conn, False)
        assert not any(flag.exists() for flag in (daily_lists.STOP, fetcher.HALT, fetcher.ROUTINE_HALT))
        if approval is not None:
            status = _run(recovery, *approval)
            queued = bool(recovery.queue.messages)
            if queued:
                _dispatch(recovery)
        for item in _batches(recovery):
            _process(recovery, item.id)
        assert recovery.calls == []
        if approval is not None:
            assert (status, queued) == (1, False)
        return

    budget_gate = gate == "overall-cap"
    approval, before = _approve(recovery, capsys, cap=2 if budget_gate else None), c2.facts(recovery)
    if phase == "worker":
        assert _run(recovery, *approval) == 0
        assert (len(recovery.queue.messages), c2.facts(recovery)) == (1, before)
    flags = {"stop": daily_lists.STOP, "halt": fetcher.HALT, "routine-halt": fetcher.ROUTINE_HALT}
    if gate in flags:
        flags[gate].write_bytes(HALT_HARD)
    if gate == "over-limit":
        monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 2)
    times = {"lock-window": (17, 44), "latest-start": (22, 45), "intraday": (14, 59)}
    if gate in times:
        recovery.now = SCAN.replace(hour=times[gate][0], minute=times[gate][1])
    if gate in {"midnight", "next-midnight"}:
        recovery.now = MIDNIGHT + dt.timedelta(days=int(gate == "next-midnight"))
    if phase == "cli":
        day = "invalid" if gate == "bad-date" else str(DAY)
        for _ in range(2 if budget_gate else 1):
            assert _run(recovery, *approval, day=day) == 1
        if budget_gate:
            assert capsys.readouterr().out.count("refused: exceeds_approved_calls") == 2
        assert (c2.facts(recovery), recovery.queue.messages, recovery.calls) == (before, [], [])
        return
    _dispatch(recovery)
    assert (c2.facts(recovery), recovery.calls) == (before, [])


@pytest.mark.parametrize("change", ["add-code", "remove-code", "licence-replaced", "STOP"],
                         ids=lambda change: f"consumer-{change}")
def test_frozen_scope(
    recovery: SimpleNamespace, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    if change in {"remove-code", "licence-replaced"}:
        _seed(recovery, _bar(C))
    item, _ = _submit(recovery, capsys)
    if change == "add-code":
        prior_attempts = rules.prior_attempts

        def change_after_scope_check(*args):
            with recovery.engine.begin() as conn:
                conn.execute(update(securities).where(securities.c.code == EXCLUDED)
                             .values(listing_status="listed"))
            return prior_attempts(*args)

        # The initial consumer and plan checks have accepted the approved scope.
        monkeypatch.setattr(rules, "prior_attempts", change_after_scope_check)
    with recovery.engine.begin() as conn:
        if change == "remove-code":
            conn.execute(delete(watchlist).where(watchlist.c.security_code == C))
        elif change == "licence-replaced":
            conn.execute(update(licences).values(id=uuid.UUID(int=817)))
    if change == "STOP":
        daily_lists.STOP.touch()
    assert _process(recovery, item.id) == ("halted" if change == "STOP" else "failed")
    expected = "daily_bars_upstream_halted" if change == "STOP" else rules.SCOPE_CHANGED
    saved = _item(recovery, item.id)
    assert (saved["error_code"], saved["attempted_at"], recovery.calls) == (expected, None, [])
    assert saved["stats"].get("reserved", 0) == 0


@pytest.mark.parametrize("scenario", ["reserved", "partial", "uncertain", "cutoff", "routine"])
def test_protection_window(
    recovery: SimpleNamespace, capsys: pytest.CaptureFixture[str], scenario: str,
) -> None:
    world = recovery
    world.now = world.now.replace(hour=16, minute=59)
    window = world.now + dt.timedelta(minutes=1)
    if scenario == "routine":
        _assert_next_routine_lands(world, now=window)
        return

    if scenario == "uncertain":
        world.now = CREATED
        with pytest.raises(KeyboardInterrupt):
            _process(world, world.original, Mock(side_effect=KeyboardInterrupt))
        world.now = window - dt.timedelta(minutes=1)
        # Close the synthetic crashed row while retaining its unsettled reservation.
        with world.engine.begin() as conn:
            conn.execute(update(consumer.outbox).where(consumer.outbox.c.id == world.original)
                         .values(status="failed"))

    item, _ = _submit(world, capsys)

    def clock():
        # A separate connection sees the reservation only after it commits.
        if world.now < window and _item(world, item.id)["stats"].get("reserved") == 1:
            world.now = window
        return world.now

    def reply(code):
        if scenario in {"partial", "uncertain"} and world.now < window:
            world.now = window
            return 200, None  # The ledger must prevent replay even without a stored bar.
        return 200, _bar(code)

    if scenario == "cutoff":
        world.now = window.replace(hour=22, minute=45)
    elif scenario == "reserved":
        world.gates["clock"] = clock
    _process(world, item.id, reply)
    held_calls, saved = world.calls.copy(), _item(world, item.id)
    if scenario == "cutoff":
        assert (saved["error_code"], saved["attempted_at"]) == ("daily_bars_batch_expired", None)
        assert saved["finished_at"] and held_calls == []
        return

    assert world.now == window
    world.now = window.replace(minute=45)
    for _ in range(2):
        _process(world, item.id, reply)
    assert held_calls == {"partial": [A], "uncertain": [A, B]}.get(scenario, [])
    assert world.calls == list(CODES)
    assert saved["stats"]["reserved"] == saved["stats"]["settled"] == int(scenario != "reserved")
    assert (saved["status"], saved["finished_at"]) in {("pending", None), ("delayed", None)}


@pytest.mark.parametrize("scenario", ["cap", "429", "legacy-no-approved-at", "legacy-issues-only"])
def test_consumer_shares_remaining_cap(recovery, capsys, scenario):
    limited = scenario != "cap"
    other = _other_owner(recovery, CODES[1:] if limited else CODES)
    first, approved = _submit(recovery, capsys, cap=5)
    late_message = None

    def other_batches():
        return [item for item in _batches(recovery) if item.user_id == other.user_id]

    def queue_other():
        # Each approval has exactly one eligible original. Both charges share a ledger.
        with recovery.engine.begin() as conn:
            conn.execute(update(users).where(users.c.id == first.user_id).values(status="rejected"))
        assert _enqueue(recovery, CREATED, grant=other) == 1
        assert _run(recovery, *_approve(recovery, capsys, cap=5)) == 0
        (raw,) = recovery.queue.messages
        recovery.queue.messages.clear()
        message = json.loads(raw)
        args = message["args"]
        assert args["user_id"] == str(other.user_id)
        assert args["recovery"] == json.loads(approved)["args"]["recovery"] == rules.TAG
        assert set(rules.APPROVAL_FIELDS) <= args.keys()
        if scenario == "legacy-no-approved-at":
            del message["approved_at"]
            return json.dumps(message)
        recovery.queue.messages.extend([raw, raw])
        _dispatch(recovery)
        assert len(_batches(recovery)) == 2
        return None

    def first_reply(code):
        nonlocal late_message
        if code == (A if limited else C):
            # B gets its approval before A's 429. Only the legacy delivery arrives later.
            late_message = queue_other()
            if not limited:
                (second,) = other_batches()
                assert _process(recovery, second.id) == "busy"
        return (429 if limited else 200), None

    outcome = _process(recovery, first.id, first_reply)
    assert outcome == "failed"
    if late_message is not None:
        assert recovery.calls == [A] and other_batches() == []
        assert _item(recovery, first.id)["stats"]["recovery_tag_stopped"] is True
        recovery.now += dt.timedelta(seconds=61)
        seen = set()
        for _ in range(3):
            _wake(recovery)
            jobs.beat_slots(recovery.settings, recovery.queue, recovery.now)
            recovery.queue.messages.append(late_message)
            jobs.worker_tick(recovery.settings, recovery.queue)
            for item in other_batches():
                seen.add(item.id)
                _process(recovery, item.id)
        (second,) = other_batches()
        saved = _item(recovery, second.id)
        calls = recovery.calls[1:]
        assert (len(calls), _charges(saved)) == (0, (0, 0)), f"second owner sent {calls}"
        assert seen == {second.id}
        _assert_recovery_requires_apply(saved)
        return

    (second,) = other_batches()
    if limited:
        assert recovery.calls == [A]
        if scenario == "legacy-issues-only":
            # Isolated PG: keep the old stop issue as the only recognition signal.
            run = consumer.pipeline_runs
            prior = _item(recovery, first.id)["stats"]
            assert consumer.RECOVERY_STOPPED in prior["issues"]
            del prior["response"], prior["recovery_tag_stopped"]
            assert "recovery_hard_halt" not in prior
            with recovery.engine.begin() as conn:
                conn.execute(update(run).where(run.c.id == first.pipeline_run_id).values(stats=prior))
        for _ in range(3):
            _wake(recovery)
            _process(recovery, second.id)
            recovery.now += dt.timedelta(seconds=61)
        saved = _item(recovery, second.id)
        assert recovery.calls[1:] == [], f"second owner sent {recovery.calls[1:]}; reserved/settled: {_charges(saved)}"
        assert _charges(saved) == (0, 0) and saved["error_code"] == consumer.RECOVERY_STOPPED
        assert saved["pipeline_run_id"] == second.pipeline_run_id
        _assert_recovery_requires_apply(saved)
        return
    first_stats = _item(recovery, first.id)["stats"]
    assert (recovery.calls, first_stats["reserved"], first_stats["settled"]) == (list(CODES), 3, 3)
    assert consumer.RECOVERY_STOPPED in first_stats["issues"]
    assert _process(recovery, second.id, lambda _: (200, None)) == "failed"
    assert _process(recovery, second.id) == "noop"
    saved = _item(recovery, second.id)
    assert recovery.calls == [*CODES, A, B]
    assert saved["stats"]["reserved"] == saved["stats"]["settled"] == 2
    assert saved["error_code"] == rules.CAP_EXCEEDED


def test_routine_accepts_legacy_message(recovery):
    world = recovery
    world.now = CREATED
    world.queue.messages.append(json.dumps({
        "task": market.DAILY_BARS_FETCH, "enqueued_at": int(CREATED.timestamp()),
        "args": {"trade_date": str(DAY), "user_id": str(world.grant.user_id), "batch_seq": 1},
    }))
    assert jobs.worker_tick(world.settings, world.queue) == [(market.DAILY_BARS_FETCH, "ok")]
    (item,) = [row for row in c2.facts(world)[0] if row.batch_seq == 1]
    assert _process(world, item.id) == "done"
    assert (world.calls, _charges(_item(world, item.id))) == (list(CODES), (3, 3))


def test_cross_domain_uncertain_routine(recovery, capsys):
    world = recovery
    # Isolated PG: model main's committed reserve followed by a crash before sending.
    # The routine is for the current session, outside the recovery day and its page ledger.
    routine_day = world.now.date()
    attempted = world.now.replace(hour=17, minute=15)
    assert _enqueue(world, attempted, routine_day) == 1
    (routine,) = [item for item in c2.facts(world)[0] if item.trade_date == routine_day]
    run = consumer.pipeline_runs
    with world.engine.begin() as conn:
        conn.execute(update(consumer.outbox).where(consumer.outbox.c.id == routine.id)
                     .values(status="running", attempted_at=attempted))
        conn.execute(update(run).where(run.c.id == routine.pipeline_run_id).values(stats=run.c.stats.concat({
            "plan": [[code, str(routine_day), str(routine_day)] for code in CODES], "reserved": 1,
        })))
    item, _ = _submit(world, capsys)
    approval = _item(world, item.id)["stats"]["recovery"]
    assert dt.datetime.fromisoformat(approval["approved_at"]) == world.now

    for _ in range(3):
        _wake(world)
        _process(world, item.id)

    saved = _item(world, item.id)
    assert (world.calls, _charges(saved)) == ([], (0, 0)), f"sent {world.calls}"
    assert saved["attempted_at"] is None and saved["pipeline_run_id"] == item.pipeline_run_id
    assert saved["stats"]["recovery"]["tag"] == rules.TAG
    crashed = _item(world, routine.id)
    assert (crashed["status"], crashed["attempted_at"], _charges(crashed)) == ("running", attempted, (1, 0))


@pytest.mark.parametrize("entry", ["worker", "delayed", "pending"])
def test_legacy_recovery_without_approved_at(recovery, capsys, entry):
    world = recovery
    assert _process(world, world.original) == "failed"  # Expired routine, no fake send.
    world.now = SCAN.replace(hour=16, minute=30)
    resume = world.now.replace(hour=17, minute=45)
    if entry == "pending":
        # Isolated PG: d635f32b stored the TAG and scope without an approval time.
        original, _ = _submit(world, capsys)
        saved = _item(world, original.id)
        stats = saved["stats"]
        del stats["recovery"]["approved_at"]
        run = consumer.pipeline_runs
        with world.engine.begin() as conn:
            conn.execute(update(run).where(run.c.id == original.pipeline_run_id).values(stats=stats))
            conn.execute(update(consumer.outbox).where(consumer.outbox.c.id == original.id)
                         .values(idempotency_key=original.idempotency_key.split(":approved=", 1)[0]))
        saved = _item(world, original.id)
        assert saved["status"] == "pending" and "approved_at" not in saved["stats"]["recovery"]
        world.now = resume.replace(minute=0)
        _wake(world)
    else:
        assert _run(world, *_approve(world, capsys)) == 0
        body = json.loads(world.queue.messages.pop())
        del body["approved_at"]
        legacy = json.dumps(body)
        if entry == "delayed":
            world.queue.zadd(jobs.DELAYED_KEY, {legacy: resume.timestamp()})

    transport = _transport(world, lambda code: (200, _bar(code)), DAY)
    world.now = resume
    seen = set()
    for _ in range(3):
        _wake(world)
        if entry == "worker":
            world.queue.messages.append(legacy)
        elif entry == "delayed":
            jobs.beat_slots(world.settings, world.queue, world.now)
        if entry != "pending":
            jobs.worker_tick(world.settings, world.queue)
        seen.update((item.id, item.pipeline_run_id) for item in _batches(world))
        consumer.tick(world.engine, transport=transport, **world.gates)
        for item in _batches(world):
            _process(world, item.id)

    batches = _batches(world)
    saved = [_item(world, item.id) for item in batches]
    assert world.calls == [], f"sent {world.calls}; reserved/settled: {[_charges(row) for row in saved]}"
    assert {(item.id, item.pipeline_run_id) for item in batches} >= seen
    if entry == "pending":
        assert (original.id, original.pipeline_run_id) in seen
    for row in saved:
        assert _charges(row) == (0, 0) and row["attempted_at"] is None
        assert row["stats"]["recovery"]["tag"] == rules.TAG


@pytest.mark.parametrize("recovering", [True, False],
                         ids=["legacy-egress-retry-at", "routine-egress-retry-at"])
def test_legacy_egress_retry_at(recovery, capsys, recovering):
    world = recovery
    if recovering:
        item_id = _submit(world, capsys)[0].id
        # Clear the expired routine from the head of tick's pending queue.
        assert _process(world, world.original) == "failed"
    else:
        world.now, item_id = CREATED, world.original
    until = world.now + dt.timedelta(seconds=60)
    item = _item(world, item_id)
    # Model the old pre-send denial in disposable PG. Keep the approval timestamp
    # on recovery so the retry gate is tested independently of the timestamp gate.
    run = consumer.pipeline_runs
    plan = [[code, str(DAY), str(DAY)] for code in CODES]
    with world.engine.begin() as conn:
        conn.execute(update(run).where(run.c.id == item["pipeline_run_id"]).values(
            stats=run.c.stats.concat({"plan": plan, "reserved": 0, "settled": 0,
                                      "retry_at": until.isoformat(),
                                      "issues": ["daily_bars_quota_deferred"] * len(plan)}),
        ))
    before = _item(world, item_id)
    assert (before["status"], before["attempted_at"], world.calls) == ("pending", None, [])
    _wake(world)
    world.now = until + dt.timedelta(seconds=1)
    transport = _transport(world, lambda code: (200, _bar(code)), DAY)
    for _ in range(3):
        _wake(world)
        jobs.beat_slots(world.settings, world.queue, world.now)
        jobs.worker_tick(world.settings, world.queue)
        consumer.tick(world.engine, transport=transport, **world.gates)
        _process(world, item_id)

    saved = _item(world, item_id)
    expected = (0, (0, 0)) if recovering else (3, (3, 3))
    assert (len(world.calls), _charges(saved)) == expected, f"sent {world.calls}"
    if recovering:
        # 07:20/t444u: legacy rows are left untouched and stay traceable.
        assert dict(saved) == dict(before)
        assert saved["stats"]["recovery"]["tag"] == rules.TAG
    else:
        assert saved["status"] == "done" and world.calls == list(CODES)


@pytest.mark.parametrize("mode", ["routine-429", "routine-egress", "recovery-egress"])
def test_consumer_egress_retry_requires_recovery_apply(recovery, capsys, monkeypatch, mode):
    world = recovery
    recovering = mode == "recovery-egress"
    if recovering:
        item, message = _submit(world, capsys)
        item_id = item.id
    else:
        world.now, item_id = CREATED, world.original
    until = world.now + dt.timedelta(seconds=60)
    denied = []

    def send(*, path, preflight, before_send, **_):
        assert path in CODES
        preflight()
        if mode != "routine-429" and world.now < until:
            denied.append(path)
            raise egress.EgressDenied("core_denied", until=until)
        before_send()
        world.calls.append(path)
        status = 429 if mode == "routine-429" and world.now < until else 200
        signal, _ = egress.response_signal(status, [])
        return egress.EgressResult(status, [], signal, [])

    monkeypatch.setattr(fetcher, "history_path", lambda code: code)
    monkeypatch.setattr(egress, "mairui_get", send)
    adapter = fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    process = partial(consumer.process, world.engine, transport=adapter,
                      continue_batches=True, **world.gates)
    tick = partial(consumer.tick, world.engine, transport=adapter, **world.gates)

    process(item_id)
    _wake(world)
    if not recovering:
        tick()
    assert world.calls == ([A] if mode == "routine-429" else [])
    assert denied == ([] if mode == "routine-429" else [A])

    world.now = until + dt.timedelta(seconds=1)
    for _ in range(3):
        _wake(world)
        if recovering:
            jobs.beat_slots(world.settings, world.queue, world.now)
            world.queue.messages.append(message)
            _dispatch(world)
        tick()

    if recovering:
        assert world.calls == [], f"sent without a fresh --apply: {world.calls}"
        world.now += dt.timedelta(seconds=1)
        assert _run(world, *_approve(world, capsys)) == 0
        _dispatch(world)
        for _ in range(3):
            tick()
    assert world.calls == list(CODES)


def test_recovery_stop_does_not_block_next_routine(recovery, capsys):
    item, _ = _submit(recovery, capsys)
    assert _process(recovery, recovery.original) == "failed"
    assert _process(recovery, item.id, lambda _: (503, None)) == "failed"
    saved = _item(recovery, item.id)
    assert saved["status"] == saved["run_status"] == "failed"
    assert saved["finished_at"] and saved["stats"].get("retry_at") is None
    assert consumer.RECOVERY_STOPPED in saved["stats"]["issues"]
    assert saved["stats"]["recovery_hard_halt"] is True
    assert fetcher.HALT.exists() and not fetcher.ROUTINE_HALT.exists()
    assert _process(recovery, item.id) == "noop"
    assert recovery.calls == [A]
    _assert_next_routine_lands(recovery)


def _assert_next_routine_lands(world, *, now=SCAN):
    world.now = now
    today = now.date()
    previous_calls = world.calls.copy()
    assert _enqueue(world, now, today) == 1
    (item,) = [row for row in c2.facts(world)[0] if row.trade_date == today]
    _process(world, item.id, lambda code: (200, _bar(code, today)), day=today)
    assert world.calls == [*previous_calls, *CODES]
    with world.engine.connect() as conn:
        assert conn.execute(select(daily_bars.c.code, daily_bars.c.trade_date)
                            .order_by(daily_bars.c.code)).all() == [(code, today) for code in CODES]


@pytest.fixture(params=[ConnectionError, TimeoutError], ids=["connection", "timeout"])
def wire_failure(recovery, wire_world, capsys, monkeypatch, request):
    recovery.now = CREATED.replace(hour=19, minute=0)
    # Give this wire-failure case an idle history slot. A pending routine wins it.
    with recovery.engine.begin() as conn:
        original = conn.execute(
            consumer.ITEMS.where(consumer.outbox.c.id == recovery.original)
        ).mappings().one()
        consumer._finish_with_issue(conn, original, "daily_bars_batch_expired", recovery.now)
    item, _ = _submit(recovery, capsys)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: wire_world.core)
    monkeypatch.setattr(fetcher, "history_path", lambda code: f"/fictional/{code}/")

    def wire(path, *_args, **_kwargs):
        recovery.calls.append(path.split("/")[-2])
        raise request.param("fictional wire failure")

    monkeypatch.setattr(egress, "mairui_get", partial(isolated_egress, transport=wire))
    adapter = fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: "")
    consumer.process(recovery.engine, item.id, transport=adapter, continue_batches=True, **recovery.gates)
    return recovery, item.id, adapter


def test_wire_failure_stops_recovery_batch(wire_failure):
    world, item_id, adapter = wire_failure
    saved = _item(world, item_id)
    assert (saved["status"], saved["run_status"]) == ("failed", "failed")
    assert saved["attempted_at"] == saved["finished_at"] == world.now
    assert consumer.RECOVERY_STOPPED in saved["stats"]["issues"]
    assert saved["stats"].get("retry_at") is None
    assert consumer.process(world.engine, item_id, transport=adapter, **world.gates) == "noop"
    assert ([item.id for item in _batches(world)], c2.facts(world)[2]) == ([item_id], 0)
    assert world.calls == [A]
    with world.engine.connect() as conn:
        gates = tuple(consumer._halted(conn, routine, uncertain_blocks=False)
                      for routine in (False, True))
    assert ("recovery_hard_halt" in saved["stats"],
            fetcher.HALT.exists(), fetcher.ROUTINE_HALT.exists(), gates) == (
        False, False, False, (False, False),
    )
    _assert_next_routine_lands(world)
