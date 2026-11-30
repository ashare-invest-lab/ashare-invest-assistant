"""恢复批准与预算原语。所有账本和行情均为一次性 PG 中的虚构夹具。"""

# ruff: noqa: S101

import datetime as dt
import json
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
from sqlalchemy import delete, insert, select, update

from app.cli import __main__ as cli
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items as watchlist
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest.daily_bars_schedule import delay
from app.ingest.egress import single_egress
from app.marketdata import daily_bars_recovery as rules
from app.marketdata.daily_bars_outbox import enqueue
from app.workers import jobs
from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit import test_daily_bars_recover_plan as planning

world = c2.world
c2_world = c2.world
plan = planning.plan


def test_recovery_execution_entrypoints_are_closed(capsys: pytest.CaptureFixture[str]) -> None:
    """尚未开放恢复执行入口。帮助输出只经过参数解析。"""
    with pytest.raises(SystemExit) as exc:
        cli.main(["daily-bars-recover", "--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert "--trade-date" in help_text
    assert "--apply" not in help_text
    assert "daily_bars_recover" not in jobs.TASKS


def test_routine_enqueue_and_wakeup_match_main(world: SimpleNamespace) -> None:
    item_id = c2.queue(world)
    before = c2.facts(world)
    (item,), (run,), count = before
    assert (item.id, item.pipeline_run_id, item.idempotency_key) == (
        item_id,
        run.id,
        f"{c2.OWNER}:{c2.DAY}:None:daily:0",
    )
    assert (item.status, item.attempted_at, item.finished_at, item.error_code) == (
        "pending",
        None,
        None,
        None,
    )
    assert (item.trade_date, item.user_id, item.batch_kind, item.window_trading_days) == (
        c2.DAY,
        c2.OWNER,
        "daily",
        None,
    )
    assert (item.kind, item.batch_seq, item.source_licence_id, item.receipt_id) == (
        fetcher.KIND,
        0,
        c2.LID,
        c2.RID,
    )
    assert (item.created_at, item.receipt_digest) == (c2.NOW, world.grant.digest)
    assert (run.status, run.stats["user_id"], count) == ("running", str(c2.OWNER), 0)
    assert not {"recovery", "codes_filter", "universe"} & run.stats.keys()
    with world.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                trade_date=c2.DAY,
                user_id=c2.OWNER,
                now=c2.NOW,
                grant_reader=lambda _: world.grant,
            )
            == 0
        )
        until = c2.NOW + dt.timedelta(minutes=1)
        conn.execute(update(licences).values(paused_until=until))
    redis = Mock()
    gates = {"stop": world.root / "STOP", "halt": world.root / "HALTED"}
    for _ in range(2):
        consumer.wake_delayed(world.engine, redis, clock=lambda: c2.NOW, **gates)
    assert redis.zadd.call_count == 2
    assert redis.zadd.call_args_list[0] == redis.zadd.call_args_list[1]
    (key, members), _ = redis.zadd.call_args
    ((payload, score),) = members.items()
    assert (key, score) == ("jobs:delayed", until.timestamp())
    assert json.loads(payload) == {
        "task": "daily_bars_fetch",
        "enqueued_at": int(score),
        "args": {
            "trade_date": str(c2.DAY),
            "user_id": str(c2.OWNER),
            "batch_kind": "daily",
            "batch_seq": 0,
            "window_trading_days": None,
        },
    }
    assert c2.process(world, item_id) == "delayed"
    assert (c2.facts(world), world.calls, list(world.root.iterdir())) == (before, [], [])
    assert (
        consumer.process(
            world.engine,
            item_id,
            transport=world.transport,
            grant_reader=lambda _: world.grant,
            clock=lambda: until,
            **gates,
        )
        == "done"
    )
    (item,), (run,), count = c2.facts(world)
    assert (item.id, item.status, item.attempted_at, item.finished_at) == (
        item_id,
        "done",
        until,
        until,
    )
    assert (run.id, run.status, count, world.calls) == (item.pipeline_run_id, "ok", 2, c2.CODES)
    assert not list(world.root.glob("*.HALTED"))


@pytest.mark.parametrize("signal", [103, 429, 503, "daily-halt"])
def test_routine_stop_matches_main(world: SimpleNamespace, signal: int | str) -> None:
    def send(code: str, first: dt.date, last: dt.date) -> tuple[int, None]:
        assert (first, last) == (c2.DAY, c2.DAY)
        world.calls.append(code)
        if isinstance(signal, str):
            raise fetcher.DailyHaltError("fictional stop")
        return signal, None

    item_id = c2.queue(world)
    hard = signal in {503, "daily-halt"}
    expected = "halted" if hard else "failed"
    assert c2.process(world, item_id, send) == expected
    (item,), (run,), count = c2.facts(world)
    assert (item.id, item.status, run.status, count) == (item_id, expected, "failed", 0)
    assert item.attempted_at == item.finished_at == c2.NOW
    assert world.calls == c2.CODES[:1]
    assert (world.root / "mairui-daily-bars-routine.HALTED").exists() is hard
    if hard:
        assert (world.root / "mairui-daily-bars-routine.HALTED").read_bytes() == fetcher.HALT_HARD
    assert not (world.root / "HALTED").exists()
    with world.engine.connect() as conn:
        assert conn.scalar(select(licences.c.paused_until)) is None
    retry = (c2.NOW + dt.timedelta(minutes=1)).isoformat()
    assert run.stats.get("retry_at") == (None if hard else retry)


@pytest.mark.parametrize(
    ("change", "remaining"),
    [
        ("add-code", None),
        ("remove-code", None),
        ("licence-replaced", None),
        ("one-filled", [planning.B, planning.C]),
        ("all-filled", []),
    ],
    ids=[
        "cli-add-code",
        "cli-remove-code",
        "cli-licence-replaced",
        "cli-one-filled",
        "cli-all-filled",
    ],
)
def test_frozen_scope(plan: SimpleNamespace, change: str, remaining: list[str] | None) -> None:
    owner, licence = plan.grant.user_id, plan.grant.licence_id
    with plan.engine.connect() as conn:
        frozen = rules.targets(conn, planning.DAY, planning.SCAN)
        assert frozen == {
            str(owner): {"codes": list(planning.CODES[:3]), "licence_id": str(licence)}
        }
        approval = {
            "tag": rules.TAG,
            "frozen_targets": frozen,
            "max_calls": 4,
            "approved_scope": rules.digest(planning.DAY, rules.TAG, frozen),
            "approved_on": str(planning.SCAN.date()),
        }
        assert rules.scope_matches(
            conn, planning.DAY, owner, list(planning.CODES[:3]), planning.SCAN, approval, licence
        )
        assert not rules.scope_matches(
            conn,
            planning.DAY,
            owner,
            list(planning.CODES[:3]),
            planning.SCAN,
            {**approval, "approved_scope": ""},
            licence,
        )
    if change in {"remove-code", "licence-replaced"}:
        planning._seed(plan, planning._bar(planning.C))
    with plan.engine.begin() as conn:
        if change == "add-code":
            conn.execute(insert(watchlist).values(user_id=owner, security_code=planning.OTHER))
        elif change == "remove-code":
            conn.execute(delete(watchlist).where(watchlist.c.security_code == planning.C))
        elif change == "licence-replaced":
            licence = UUID(int=817)
            conn.execute(update(licences).values(id=licence))
    if remaining is not None:
        planning._seed(
            plan, *(planning._bar(code) for code in planning.CODES[:3] if code not in remaining)
        )
    with plan.engine.connect() as conn:
        current = rules.targets(conn, planning.DAY, planning.SCAN)[str(owner)]
        rows = {row.code: row for row in conn.execute(select(daily_bars))}
        missing = [
            code
            for code in current["codes"]
            if rules.bar_status(
                conn,
                rows.get(code),
                owner,
                current["licence_id"],
                planning.DAY,
                planning.SCAN,
            )
            == "missing"
        ]
        if remaining is not None:
            assert missing == remaining
        assert rules.scope_matches(
            conn, planning.DAY, owner, missing, planning.SCAN, approval, licence
        ) is (remaining is not None)
    assert plan.blocked.mock_calls == []
    assert plan.calls == []


@pytest.mark.parametrize("attempt", ["settled", "uncertain", "missing-ledger"])
def test_recovery_never_replays_original_attempt(plan: SimpleNamespace, attempt: str) -> None:
    stamp = planning.DAY.isoformat()
    pages = [[code, stamp, stamp] for code in planning.CODES[:3]]
    with plan.engine.begin() as conn:
        item = outbox.c.user_id == plan.grant.user_id
        run = pipeline_runs.c.id == select(outbox.c.pipeline_run_id).where(item).scalar_subquery()
        assert rules.prior_attempts(conn, plan.grant.user_id, planning.DAY) == set()
        conn.execute(update(outbox).where(item).values(attempted_at=planning.CREATED))
        if attempt != "missing-ledger":
            conn.execute(
                update(pipeline_runs)
                .where(run)
                .values(
                    stats=pipeline_runs.c.stats.concat(
                        {"plan": pages, "reserved": 2, "settled": int(attempt == "settled") * 2},
                    )
                )
            )
        assert rules.prior_attempts(conn, plan.grant.user_id, planning.DAY) == (
            None if attempt == "missing-ledger" else {planning.A, planning.B}
        )


@pytest.mark.parametrize("delivery", ["repeat", "concurrent"])
def test_cap_available_shares_reservations_across_owners(
    world: SimpleNamespace, delivery: str
) -> None:
    owner, tag = UUID(int=814), rules.TAG
    with world.engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=owner,
                username="fictional_overlap",
                display_name="fictional",
                role="user",
                status="approved",
                password_hash="unusable",  # noqa: S106 - synthetic user cannot authenticate.
            )
        )
    stamp = planning.SCAN
    first = replace(world.grant, start=planning.CREATED, end=stamp + dt.timedelta(minutes=1))
    approval = {
        "approved_scope": "fictional-digest",
        "frozen_targets": {},
        "approved_on": str(stamp.date()),
        "max_calls": 5,
    }
    with single_egress(world.engine) as lease:
        assert lease is not None
        for grant, charge in ((first, 3), (replace(first, user_id=owner), 2)):
            with world.engine.begin() as conn:
                queue = partial(
                    enqueue,
                    conn,
                    trade_date=rules.DAY,
                    user_id=grant.user_id,
                    now=stamp,
                    grant_reader=lambda _, grant=grant: grant,
                    batch_kind="backfill",
                    window_trading_days=1,
                    codes=list(planning.CODES[:3]),
                    recovery=tag,
                    approval=approval,
                )
                assert queue() == 1
                if delivery == "repeat":
                    assert queue() == 0
                else:
                    with single_egress(world.engine) as other:
                        assert other is None
                assert rules.cap_available(conn, tag, 5, additional=charge)
                run = select(outbox.c.pipeline_run_id).where(outbox.c.user_id == grant.user_id)
                conn.execute(
                    update(pipeline_runs)
                    .where(pipeline_runs.c.id.in_(run))
                    .values(
                        stats=pipeline_runs.c.stats.concat({"reserved": charge, "settled": 0}),
                    )
                )
        with world.engine.connect() as conn:
            assert rules.cap_available(conn, tag, 5, additional=0)
            assert not rules.cap_available(conn, tag, 5, additional=1)
            assert not rules.cap_available(conn, tag, True, additional=0)
    items, runs, count = c2.facts(world)
    assert {item.user_id for item in items} == {c2.OWNER, owner}
    assert len(items) == len(runs) == 2
    assert (count, world.calls) == (0, [])
    for run in runs:
        assert run.stats["recovery"] == {
            "tag": tag,
            "requested_at": stamp.isoformat(),
            **approval,
        }


def test_approval_fields_are_preserved_in_recovery_wakeup() -> None:
    fields = {
        "approved_scope": "fictional-digest",
        "frozen_targets": {},
        "approved_on": str(planning.SCAN.date()),
        "max_calls": 5,
    }
    assert tuple(fields) == rules.APPROVAL_FIELDS
    assert rules.SCOPE_CHANGED == "daily_bars_recovery_scope_changed"
    assert rules.CAP_EXCEEDED == "daily_bars_recovery_cap_exceeded"
    args = {
        "trade_date": str(planning.DAY),
        "user_id": str(c2.OWNER),
        "codes": [planning.A],
        "recovery": rules.TAG,
        **fields,
    }
    redis = Mock()
    delay(redis, {**args, "batch_kind": "backfill", "window_trading_days": 1}, planning.SCAN)
    assert redis.zadd.call_count == 1
    (key, members), _ = redis.zadd.call_args
    ((payload, score),) = members.items()
    assert (key, score) == ("jobs:delayed", planning.SCAN.timestamp())
    assert json.loads(payload) == {
        "task": "daily_bars_recover",
        "args": args,
        "enqueued_at": int(score),
    }
