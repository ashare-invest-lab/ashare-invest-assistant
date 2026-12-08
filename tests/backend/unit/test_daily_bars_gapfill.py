"""Fictional N1 and SE1 observations; the existing daily consumer owns every send."""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from functools import partial
from types import SimpleNamespace

import pytest
import redis
import yaml
from app import bj_offline_volume
from app.config_files import IngestConfig
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata.daily_bars_outbox import enqueue
from sqlalchemy import func, insert, select, update

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

DAY = dt.date(2026, 11, 16)
NOW = dt.datetime(2026, 12, 1, 19, 5, tzinfo=BEIJING)
CODES = ["999991.SH", "999992.SH", "999993.SH", "999994.SH", "999995.SH"]
OWNER, LICENCE, RID = (uuid.UUID(int=i) for i in (8001, 8002, 8003))


@pytest.fixture
def world(isolated_pg, redis_url, monkeypatch, tmp_path, repo_root):
    # Register only these fictional symbols with the exchange classifier for this test.
    fictional_sh = tuple(code.removesuffix(".SH") for code in CODES)
    monkeypatch.setattr(bj_offline_volume, "_SH", bj_offline_volume._SH + fictional_sh)
    engine = isolated_pg
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=OWNER,
                username="fictional_gapfill",
                role="user",
                status="approved",
                password_hash="unused",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=OWNER,
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=LICENCE.bytes,
            )
        )
        conn.execute(
            insert(securities).values(
                type="stock",
                exchange="SH",
                name="fictional",
                board="main",
                listing_status="listed",
            ),
            [{"code": code} for code in CODES],
        )
        conn.execute(
            insert(watchlist_items).values(user_id=OWNER),
            [{"security_code": code} for code in CODES],
        )
        conn.execute(
            insert(trading_calendar),
            [{"date": day, "is_open": True} for day in (DAY, NOW.date(), dt.date(2026, 11, 13))],
        )
    cfg = yaml.safe_load((repo_root / "config/ingest.yaml").read_text())
    core = IngestCore(IngestConfig.model_validate(cfg).licences, engine=engine)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: core)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BATCH_LIMIT", 5)
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", 5)
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared-halt")
    calls = []

    def wire(path, secret, query, *, decimal):
        calls.append((path, time.monotonic()))
        w.receipts.append(getattr(w, "response_status", 200))
        if getattr(w, "empty_response", False):
            return 200, []
        if getattr(w, "response_status", 200) != 200:
            return w.response_status, {}
        date = dt.date.fromisoformat(query.split("st=")[1].split("&")[0])
        return 200, [
            {
                "t": date.isoformat(),
                "o": 8,
                "h": 8,
                "l": 8,
                "c": 8,
                "pc": 8,
                "v": 1,
                "a": 8,
                "sf": 0,
            }
        ]

    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get, transport=wire))
    grant = fetcher.DailyBarsGrant(
        OWNER,
        LICENCE,
        RID,
        NOW - dt.timedelta(days=1),
        NOW + dt.timedelta(days=1),
        "fictional-grant",
    )
    client = redis.Redis.from_url(redis_url)
    key = "gapfill-test:" + uuid.uuid4().hex
    w = SimpleNamespace(
        rates=core.cfg,
        engine=engine,
        root=tmp_path,
        calls=calls,
        receipts=[],
        grant=grant,
        client=client,
        key=key,
        observations=[(OWNER, DAY, code) for code in CODES[:3]],
        booked={CODES[2]},
        planned=set(),
        states={},
        stamp=NOW,
    )
    try:
        yield w
    finally:
        client.delete(key)
        client.close()


def sources(w):
    from app.ingest.daily_bars_gapfill import (
        DailyGap,
        GapfillInputs,
        Observation,
        QuotaEvidence,
    )

    return GapfillInputs(
        scan=lambda conn, now: [
            Observation(
                DailyGap(*obs, getattr(w, "licence", LICENCE)),
                *w.states.get(obs, ("missing", "daily_bar_missing")),
            )
            for obs in w.observations
        ],
        requested=getattr(
            w,
            "requested",
            lambda conn, owner, day: None if w.booked is None else w.booked | w.planned,
        ),
        paused=lambda: bool(w.client.exists(w.key)),
        quota=lambda conn, cell, now: getattr(
            w,
            "quota",
            QuotaEvidence(now.date(), LICENCE, "rate_only", "fictional N0 rate-only source", True),
        ),
    )


def polling(w, with_inputs=True):
    kwargs = {"gapfill": sources(w)} if with_inputs else {}
    return consumer.tick(
        w.engine,
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
        redis_client=w.client,
        **kwargs,
    )


def counts(w):
    with w.engine.connect() as conn:
        return [conn.scalar(select(func.count()).select_from(t)) for t in (outbox, daily_bars)]


def wire_charges(w):
    c = mairui_egress_limits.c
    with w.engine.connect() as conn:
        rows = conn.execute(select(c.scope, c.http_attempts, c.quota_units))
        return {row.scope: (row.http_attempts, row.quota_units) for row in rows}


def assert_two_paced_history_calls(w):
    rate = min(w.rates.shared_per_minute, w.rates.history_per_minute, w.rates.tier_per_minute.free)
    assert len(w.calls) == 2
    assert w.calls[1][1] - w.calls[0][1] >= 60 / rate
    assert wire_charges(w) == {"provider": (2, 2), "history": (2, 2), f"licence:{LICENCE}": (2, 2)}


def test_gapfill_deduplicates_and_uses_existing_consumer(world):
    w = world
    w.observations.append(w.observations[0])
    while polling(w):
        assert len(w.calls) <= 2
    assert counts(w) == [2, 2]
    assert sorted(p for p, _ in w.calls) == sorted(fetcher.history_path(c) for c in CODES[:2])
    assert_two_paced_history_calls(w)
    with w.engine.connect() as conn:
        rows = conn.execute(
            select(outbox.c.status, outbox.c.batch_kind, pipeline_runs.c.stats).join_from(
                outbox, pipeline_runs
            )
        ).all()
        assert all((r.status, r.batch_kind) == ("done", "backfill") for r in rows)
        assert sum(r.stats["reserved"] for r in rows) == sum(r.stats["settled"] for r in rows) == 2
    assert polling(w) == 0 and counts(w) == [2, 2] and len(w.calls) == 2


@pytest.mark.parametrize("legacy", ["intact", "changed_list", "partial_ledger", "unbounded"])
def test_old_completed_list_holds_only_its_proven_members(world, legacy):
    w = world
    w.observations = [(OWNER, DAY, code) for code in CODES[:2]]
    with w.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=None if legacy == "unbounded" else CODES[:1],
            now=NOW, grant_reader=lambda _: w.grant,
        ) == 1
        prior = conn.execute(select(outbox)).mappings().one()
        stats = dict(conn.scalar(select(pipeline_runs.c.stats)))
        stats.update(codes=1, missing=1)
        if legacy == "changed_list":
            stats["codes_filter"] = CODES[1:2]
        if legacy == "partial_ledger":
            stats["reserved"] = 1
        conn.execute(update(pipeline_runs).values(stats=stats, status="partial", finished_at=NOW))
        conn.execute(update(outbox).values(status="done", attempted_at=NOW, finished_at=NOW))

    for _ in range(3):
        polling(w)
    expected = [CODES[1]] if legacy == "intact" else []
    assert [path for path, _ in w.calls] == [fetcher.history_path(code) for code in expected]
    with w.engine.connect() as conn:
        assert list(conn.scalars(select(daily_bars.c.code))) == expected
        assert conn.scalar(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.id == prior["pipeline_run_id"],
        )) == stats
    assert counts(w) == [1 + len(expected), len(expected)]


def test_gapfill_pause_sends_zero(world):
    w = world
    w.client.set(w.key, "1")
    assert polling(w) == 0
    assert counts(w) == [0, 0] and w.calls == []


def seed_pending(w, *, day=DAY, window=1, codes=CODES[:1]):
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                trade_date=day,
                user_id=OWNER,
                window_trading_days=window,
                batch_kind="backfill",
                codes=codes,
                now=NOW,
                auto_cap=5 if window == 1 else None,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )


def test_pending_paused_intent_is_never_sent(world):
    w = world
    seed_pending(w)
    w.client.set(w.key, "1")
    assert polling(w) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_claimed_se1_cell_never_replays_pending(world):
    w = world
    seed_pending(w)
    w.booked.update(CODES[:1])
    w.observations = [(OWNER, DAY, CODES[0])]
    polling(w)
    assert w.calls == [] and counts(w) == [1, 0]


def scan_result(w):
    from app.ingest.daily_bars_gapfill import enqueue_gaps

    return enqueue_gaps(
        w.engine,
        sources(w),
        grant_reader=lambda _: w.grant,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
    )


def schedule_only(w):
    return scan_result(w).enqueued


@pytest.mark.parametrize("gate", ["stop", "shared", "listed", "routine", "licence", "routine_db"])
def test_gates_apply_to_scheduled_and_preexisting_intents(world, gate):
    w = world
    if gate == "routine_db":
        with w.engine.begin() as conn:
            enqueue(
                conn,
                trade_date=NOW.date(),
                user_id=OWNER,
                grant_reader=lambda _: w.grant,
                now=NOW,
            )
            conn.execute(update(outbox).values(status="halted"))
    seed_pending(w)
    if gate in {"stop", "shared", "listed", "routine"}:
        names = {
            "stop": "STOP",
            "shared": "shared-halt",
            "listed": "listed-halt",
            "routine": fetcher.ROUTINE_HALT.name,
        }
        (w.root / names[gate]).touch()
    elif gate == "licence":
        with w.engine.begin() as conn:
            conn.execute(
                update(user_data_licences)
                .where(user_data_licences.c.id == LICENCE)
                .values(paused_until=NOW + dt.timedelta(minutes=10))
            )
    before = counts(w)
    assert schedule_only(w) == polling(w) == 0
    assert w.calls == [] and counts(w) == before


def test_open_day_window_and_overlapping_scan_are_idempotent(world):
    from concurrent.futures import ThreadPoolExecutor

    w = world
    for stamp in (
        NOW.replace(hour=18, minute=59),
        NOW.replace(hour=22, minute=45),
        NOW + dt.timedelta(days=1),
    ):
        w.stamp = stamp
        assert schedule_only(w) == 0
    w.stamp = NOW
    with ThreadPoolExecutor(2) as pool:
        counts_created = list(pool.map(lambda _: schedule_only(w), range(2)))
    assert sum(counts_created) == 2
    assert schedule_only(w) == 0 and counts(w) == [2, 0] and w.calls == []


def test_existing_routine_intent_reserves_its_day(world):
    w = world
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                trade_date=DAY,
                user_id=OWNER,
                grant_reader=lambda _: w.grant,
                now=NOW,
            )
            == 1
        )
    assert schedule_only(w) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_unknown_prior_se1_evidence_and_missing_inputs_fail_closed(world):
    w = world
    w.booked = None
    assert schedule_only(w) == 0
    seed_pending(w)
    assert polling(w, with_inputs=False) == 0
    assert counts(w) == [1, 0] and w.calls == []


def test_n1_withdraws_cell_while_pending(world):
    w = world
    seed_pending(w)
    w.observations.clear()
    assert polling(w) == 1
    assert counts(w) == [1, 0] and w.calls == []


@pytest.mark.parametrize("boundary", ["pacing_wait", "after_page_reservation"])
def test_pause_between_admission_and_wire_leaves_no_charge(world, redis_url, monkeypatch, boundary):
    w = world
    w.observations = [(OWNER, DAY, CODES[0])]
    assert schedule_only(w) == 1
    deadline_clock = NOW

    def pause_during_pacing(seconds):
        nonlocal deadline_clock
        assert seconds > 0
        w.client.set(w.key, "1")
        deadline_clock += dt.timedelta(seconds=seconds)

    with monkeypatch.context() as patch:
        if boundary == "pacing_wait":
            # A fresh shared limiter admits immediately. Seed a real per-licence wait.
            with w.engine.begin() as conn:
                conn.execute(insert(mairui_egress_limits).values(
                    scope=f"licence:{LICENCE}", finished_at=deadline_clock))
            monkeypatch.setattr(egress.pacing, "_clock", lambda _: deadline_clock)
            patch.setattr(egress, "time", SimpleNamespace(
                monotonic=time.monotonic, sleep=pause_during_pacing))
        else:
            # Pause only after the consumer's before_send has committed its reservation.
            get = egress.mairui_get

            def pause_after_reserve(*, before_send, **kwargs):
                def reserve_then_pause():
                    before_send()
                    w.client.set(w.key, "1")

                return get(before_send=reserve_then_pause, **kwargs)

            patch.setattr(egress, "mairui_get", pause_after_reserve)
            patch.setattr(egress, "get_settings", lambda: SimpleNamespace(
                redis_url=redis_url, health_check_timeout_s=1, ingest_paused_key=w.key))
        processed = polling(w)
    assert w.client.exists(w.key) == 1
    assert w.calls == []
    assert wire_charges(w) == {
        "provider": (0, 0), "history": (0, 0), f"licence:{LICENCE}": (0, 0),
    }
    with w.engine.connect() as conn:
        row = conn.execute(
            select(outbox.c.status, outbox.c.attempted_at, pipeline_runs.c.stats).join_from(
                outbox, pipeline_runs
            )
        ).one()
        assert (row.status, row.attempted_at is None, row.stats["reserved"], row.stats["settled"]) == (
            "pending", True, 0, 0,
        )
    assert processed == 0
    w.client.delete(w.key)
    deadline_clock += dt.timedelta(minutes=1)
    assert polling(w) == 1 and len(w.calls) == 1 and counts(w) == [1, 1]
    assert wire_charges(w) == {
        "provider": (1, 1), "history": (1, 1), f"licence:{LICENCE}": (1, 1),
    }


def test_five_existing_nonfinal_cells_are_never_queued(world):
    w = world
    early_days = [dt.date(2026, 11, number) for number in range(9, 14)]
    early = [(OWNER, day, code) for day, code in zip(early_days, CODES, strict=True)]
    missing, final = CODES[:2]
    bar = insert(daily_bars).values(
        adj_type="none",
        source="mairui",
        source_licence_id=LICENCE,
        is_suspended=False,
        open=8,
        high=8,
        low=8,
        close=8,
        pre_close=8,
        volume=0,
        amount=0,
    )
    early_rows = [
        (code, day, dt.datetime.combine(day, dt.time(15, 6), BEIJING)) for _, day, code in early
    ]
    with w.engine.begin() as conn:
        # The base calendar already contains the last of the five early days.
        conn.execute(
            insert(trading_calendar), [{"date": day, "is_open": True} for day in early_days[:-1]]
        )
        conn.execute(
            bar,
            [
                {"code": code, "trade_date": day, "fetched_at": stamp}
                for code, day, stamp in early_rows
            ],
        )
    w.observations = [*early, (OWNER, DAY, missing), (OWNER, DAY, final)]
    w.states = {obs: ("undetermined", "daily_row_unreadable") for obs in early}
    w.booked.clear()
    result = scan_result(w)
    assert (result.early_not_final, result.enqueued) == (5, 2)
    assert counts(w) == [2, 5] and w.calls == []

    # Another writer fills one queued cell exactly at finality, before dispatch.
    with w.engine.begin() as conn:
        conn.execute(
            bar.values(
                code=final,
                trade_date=DAY,
                fetched_at=dt.datetime.combine(DAY, dt.time(17, 10), BEIJING),
            )
        )
    assert polling(w) == 1 and polling(w) == 1
    assert counts(w) == [2, 7]
    assert [path for path, _ in w.calls] == [fetcher.history_path(missing)]
    again = scan_result(w)
    assert (again.early_not_final, again.enqueued, polling(w)) == (5, 0, 0)
    with w.engine.connect() as conn:
        assert set(conn.scalars(select(outbox.c.trade_date))) == {DAY}
        preserved = conn.execute(
            select(daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.fetched_at).where(
                daily_bars.c.trade_date.in_(early_days)
            )
        ).all()
        assert set(preserved) == set(early_rows)


def test_original_reservation_before_outbox_and_changed_licence(world):
    w = world
    w.planned = set(CODES[:2])
    assert schedule_only(w) == 0 and w.calls == []
    w.planned.clear()
    w.licence = uuid.UUID(int=8100)
    assert schedule_only(w) == 0 and w.calls == []


def test_only_explicit_missing_cells_may_request(world):
    w = world
    w.states = {
        w.observations[0]: ("undetermined", "daily_row_unreadable"),
        w.observations[1]: ("missing", "unverified"),
    }
    assert schedule_only(w) == 0 and w.calls == []


def test_budget_frozen_across_repeated_polls_and_verified_before_dispatch(world):
    w = world
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(per_minute_limit_override=1))
    assert schedule_only(w) == 1 and schedule_only(w) == 0
    with w.engine.begin() as conn:
        stats = conn.scalar(select(pipeline_runs.c.stats))
        assert stats["auto_cap"] == 1 and len(stats["auto_scope"]) == 64
        conn.execute(update(pipeline_runs).values(stats={**stats, "auto_scope": "invalid"}))
    assert polling(w) == 0 and counts(w) == [1, 0] and w.calls == []


def test_missing_entire_middle_day_and_latest_day_one_cell(world):
    w = world
    w.booked.clear()
    w.observations = [(OWNER, DAY, code) for code in CODES[:2]] + [(OWNER, NOW.date(), CODES[0])]
    for _ in range(3):
        assert polling(w) == 1
    assert polling(w) == 0 and counts(w) == [3, 3] and len(w.calls) == 3
    with w.engine.connect() as conn:
        assert sorted(conn.scalars(select(daily_bars.c.trade_date))) == [
            DAY,
            DAY,
            NOW.date(),
        ]



def test_outstanding_window_one_skips_pending_later_batch(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    seed_pending(w, day=NOW.date(), window=1)
    with w.engine.connect() as conn:
        cell = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        assert sources(w).outstanding(conn, cell, None) is True


def test_outstanding_full_window_skips_pending_later_batch(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": dt.date(2026, 11, n), "is_open": True} for n in (17, 18, 19)
        ])
    seed_pending(w, day=NOW.date(), window=3, codes=CODES[:1])
    with w.engine.connect() as conn:
        cell = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        assert sources(w).outstanding(conn, cell, None) is True


def test_outstanding_short_window_falls_back_to_codes(world):
    from app.ingest.daily_bars_gapfill import DailyGap

    w = world
    w.booked, w.planned = set(), set()
    seed_pending(w, day=NOW.date(), window=3, codes=CODES[:1])
    with w.engine.connect() as conn:
        first = DailyGap(OWNER, DAY, CODES[0], LICENCE)
        other = DailyGap(OWNER, DAY, CODES[1], LICENCE)
        assert sources(w).outstanding(conn, first, None) is False
        assert sources(w).outstanding(conn, other, None) is True

def test_after_send_failure_charges_once_and_does_not_replay(world):
    w = world
    w.observations = w.observations[:1]
    w.response_status = 503
    polling(w)
    assert counts(w) == [1, 0] and len(w.calls) == 1
    with w.engine.connect() as conn:
        assert conn.scalar(select(pipeline_runs.c.stats))["reserved"] == 1
    assert polling(w) == 0 and len(w.calls) == 1


def test_uncertain_attempt_without_page_proof_never_replays(world):
    w = world
    seed_pending(w)
    with w.engine.begin() as conn:
        conn.execute(update(outbox).values(status="running", attempted_at=NOW))
    assert schedule_only(w) == 0
    polling(w)
    with w.engine.connect() as conn:
        row = conn.execute(select(outbox.c.status, outbox.c.error_code)).one()
        assert row == ("halted", "daily_bars_uncertain_attempt_no_retry")
    assert counts(w) == [1, 0] and w.calls == []


def test_planned_listed_tail_remains_with_original_chain(world):
    w = world
    with w.engine.begin() as conn:
        assert (
            enqueue(
                conn,
                user_id=OWNER,
                trade_date=DAY,
                window_trading_days=1,
                batch_kind="backfill",
                universe="listed_sh_sz",
                now=NOW,
                grant_reader=lambda _: w.grant,
            )
            == 1
        )
        stats = conn.scalar(select(pipeline_runs.c.stats))
        pages = [[code, DAY.isoformat(), DAY.isoformat()] for code in CODES[:2]]
        conn.execute(update(outbox).values(status="done", attempted_at=NOW))
        conn.execute(
            update(pipeline_runs).values(
                stats={**stats, "plan": pages, "reserved": 1, "settled": 1}
            )
        )
    assert schedule_only(w) == 0 and counts(w) == [1, 0] and w.calls == []


def test_unavailable_budget_still_counts_early_cells(world, monkeypatch):
    w = world
    w.states[w.observations[0]] = ("early_not_final", "daily_row_unreadable")
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", None)
    result = scan_result(w)
    assert result.early_not_final == 1 and result.enqueued == 0
    assert counts(w) == [0, 0] and w.calls == []


def test_se1_original_assignment_and_durable_receipt_keep_its_page(world):
    from app.cli.daily_bars_se1 import RESPONSE_META, SENT
    from app.ingest.daily_bars_gapfill import OriginalRequests

    w = world
    day = NOW.date()
    w.observations = [(OWNER, day, code) for code in CODES[:2]]
    marker = w.root / SENT
    meta = w.root / RESPONSE_META
    w.requested = OriginalRequests(lambda owner: None, day, (OWNER, CODES[0]), marker, w.root)
    with w.engine.connect() as conn:
        assert w.requested(conn, OWNER, day) == {CODES[0]}  # assigned, not yet sent
    marker.write_bytes(b"attempt reserved\n")
    assert schedule_only(w) == 0 and w.calls == []
    meta.write_text(json.dumps({"code": CODES[0], "trade_date": day.isoformat()}))
    assert polling(w) == 1 and polling(w) == 0
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[1])]
    meta.write_text(json.dumps({"code": CODES[3], "trade_date": day.isoformat()}))
    with w.engine.connect() as conn:
        assert w.requested(conn, OWNER, day) is None


def test_http_success_with_no_target_rows_has_one_receipt_no_readable_day(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.empty_response = True
    w.observations = w.observations[:1]
    polling(w)
    with w.engine.connect() as conn:
        readable = ready_for_window(conn, CODES[0], LICENCE, (DAY,), now=NOW, user_id=OWNER)
    assert (
        len(w.observations),
        counts(w)[0],
        len(w.calls),
        w.receipts,
        counts(w)[1],
        readable,
    ) == (1, 1, 1, [200], 0, False)
    assert polling(w) == 0 and len(w.calls) == 1


def test_two_pages_report_independent_batch_counts_and_zero_repeat(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.observations = w.observations[:2]
    targets = [CODES[0], CODES[1]]

    def readable():
        with w.engine.connect() as conn:
            return sum(
                ready_for_window(conn, code, LICENCE, (DAY,), now=NOW, user_id=OWNER)
                for code in targets
            )

    assert readable() == 0
    assert polling(w) == 1 and polling(w) == 1
    intents, rows = counts(w)
    assert (len(targets), intents, len(w.calls), len(w.receipts), rows, readable()) == (
        2,
        2,
        2,
        2,
        2,
        2,
    )
    with w.engine.connect() as conn:
        missing, _ = sources(w).classify(conn, NOW)
    assert not missing and scan_result(w).enqueued == 0
    assert polling(w) == 0 and (counts(w), len(w.calls), len(w.receipts), readable()) == (
        [intents, rows],
        2,
        2,
        2,
    )


@pytest.mark.parametrize(
    "kind", ["missing", "no_balance", "stale", "zero", "bounded", "no_permission"]
)
def test_no_assumption_of_daily_balance_from_frequency(world, kind, caplog):
    from app.ingest.daily_bars_gapfill import QuotaEvidence

    w = world
    day = NOW.date() if kind != "stale" else DAY
    remaining = {"zero": 0, "bounded": 1, "no_permission": 3}.get(kind)
    w.quota = (
        None
        if kind == "missing"
        else QuotaEvidence(
            day, LICENCE, "daily_remaining", "fictional source", kind != "no_permission", remaining
        )
    )
    result = scan_result(w)
    if kind == "bounded":
        assert result.enqueued == 1 and result.quota_unknown == 0
        assert polling(w) == 1 and len(w.calls) == 1
    else:
        assert result.enqueued == 0 and result.quota_unknown == (0 if kind == "zero" else 3)
        with caplog.at_level("INFO", logger=consumer.__name__):
            assert polling(w) == 0 and w.calls == []
        if kind != "zero":
            assert "enqueued=0 early_not_final=0 quota_unknown=3" in caplog.text


def test_shared_outbox_one_intent_can_send_two_pages(world):
    from app.ingest.daily_bars_plan import ready_for_window

    w = world
    w.observations = []
    with w.engine.begin() as conn:
        created = enqueue(
            conn,
            user_id=OWNER,
            trade_date=DAY,
            window_trading_days=1,
            batch_kind="backfill",
            codes=CODES[:2],
            now=NOW,
            grant_reader=lambda _: w.grant,
        )
    assert polling(w) == 1
    with w.engine.connect() as conn:
        readable = sum(
            ready_for_window(conn, code, LICENCE, (DAY,), now=NOW, user_id=OWNER)
            for code in CODES[:2]
        )
    assert (2, created, len(w.calls), len(w.receipts), counts(w)[1], readable) == (2, 1, 2, 2, 2, 2)
    assert_two_paced_history_calls(w)


@pytest.mark.parametrize("hard_stop", [False, True])
def test_routine_records_only_same_response_target_evidence(world, monkeypatch, hard_stop):
    w = world
    w.stamp = NOW.replace(hour=17, minute=9)
    day = w.stamp.date()
    base = {"t": str(day), "sf": 0, "o": 8, "h": 8, "l": 8, "c": 8, "v": 1, "a": 8}
    replies = dict(zip(CODES, [
        (200, []),
        (200, [{**base, "t": str(day - dt.timedelta(days=1))}]),
        (200, [{**base, "sf": "unrecognized"}]),
        (200, [base]),
        (500 if hard_stop else 503, {"message": "数据不存在（合成响应细节）"}),
    ], strict=True))

    def wire(path, secret, query, *, decimal):
        code = path.split("/")[3]
        w.calls.append(code)
        return replies[code]

    monkeypatch.setattr(egress, "mairui_get", partial(egress.mairui_get, transport=wire))
    with w.engine.begin() as conn:
        assert enqueue(conn, trade_date=day, user_id=OWNER, window_trading_days=None,
                       now=w.stamp, grant_reader=lambda _: w.grant) == 1
    assert polling(w, with_inputs=False) == 1
    assert w.calls == CODES
    from app.ingest.daily_bars_routine import ITEMS

    def scoped(conn, owner, licence):
        return conn.execute(ITEMS.where(outbox.c.user_id == owner,
                                        outbox.c.source_licence_id == licence)).mappings().all()

    with w.engine.connect() as conn:
        assert scoped(conn, OWNER, uuid.uuid4()) == []
        assert scoped(conn, uuid.uuid4(), LICENCE) == []
        row, = scoped(conn, OWNER, LICENCE)
        stats = row["stats"]
        assert stats["reserved"] == stats["settled"] == len(w.calls)
        expected = dict(zip(CODES, [
            "empty_response", "target_date_missing", "daily_bars_sf_unknown",
            "daily_early_final_unverified", "data_missing",
        ], strict=True))
        if hard_stop:
            assert row["status"] == "halted"
            assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
            expected[CODES[3]] = "daily_bars_upstream_halted"  # Its write rolled back.
            expected[CODES[4]] = "daily_bars_server_error"
        else:
            assert (stats["inserted"], stats["missing"]) == (1, 4)
        assert stats["target_results"] == [
            {"code": code, "trade_date": str(day), "missing_reason": reason}
            for code, reason in expected.items()
        ]
        assert "合成响应细节" not in json.dumps(stats, ensure_ascii=False)
    assert polling(w, with_inputs=False) == 0
    assert w.calls == CODES


def test_generic_results_keep_unknown_private_and_read_legacy(world):
    from app.marketdata import daily_bars as daily
    from app.marketdata.daily_snapshot import daily_bars_ready

    calls = []

    class PartialSource:
        name = "fake"

        def fetch(self, codes, start, end, adjust):
            calls.append((tuple(codes), start, end, adjust))
            # No proof of a completely decoded page. The opaque issue must never escape.
            return daily.DailyBarsResult(gaps=(
                daily.BarGap(CODES[1], DAY, "no_source", "private-upstream-description"),
            ))

    with world.engine.begin() as conn:
        assert daily.fetch_and_record(conn, PartialSource(), trade_date=DAY, user_id=OWNER,
                                      window_trading_days=None, fetched_at=NOW) == 0
        run = conn.execute(select(pipeline_runs)).one()
        assert run.stats["target_results"] == [
            {"code": code, "trade_date": str(DAY), "missing_reason": "unknown"}
            for code in CODES
        ]
        assert "private-upstream-description" not in str(run.stats)
        expected = daily_bars_ready(conn, OWNER, DAY)
        assert expected == (True, tuple(f"daily_bars_missing:{code}" for code in CODES))
        assert daily_bars_ready(conn, uuid.uuid4(), DAY) == (False, ())
        legacy = dict(run.stats)
        del legacy["target_results"]
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run.id).values(stats=legacy))
        assert daily_bars_ready(conn, OWNER, DAY) == expected
    assert calls == [(tuple(CODES), DAY, DAY, "none")]


@pytest.mark.parametrize("outside_row,expected", [
    ({"t": "2026-11-15", "sf": 0, "o": -1}, "unknown"),
    ({"t": "2026-11-15", "sf": 1}, "target_date_missing"),
    ({"t": "2026-11-16", "sf": "unspecified"}, "daily_bars_sf_unknown"),
    (None, "empty_response"),
])
def test_generic_fetch_preserves_parsed_response_evidence(world, outside_row, expected):
    from app.marketdata import daily_bars as daily

    calls = []

    class HistorySource:
        name = "fake"

        def fetch(self, codes, start, end, adjust):
            calls.append(tuple(codes))
            body = [] if outside_row is None else [outside_row]
            return fetcher.parse_history(CODES[0], start, end, body)

    with world.engine.begin() as conn:
        conn.execute(watchlist_items.delete().where(watchlist_items.c.security_code != CODES[0]))
        assert daily.fetch_and_record(conn, HistorySource(), trade_date=DAY, user_id=OWNER,
                                      window_trading_days=None, fetched_at=NOW) == 0
        stats = conn.execute(select(pipeline_runs.c.stats)).scalar_one()
        assert stats["target_results"] == [
            {"code": CODES[0], "trade_date": str(DAY), "missing_reason": expected},
        ]
    assert calls == [(CODES[0],)]


def test_production_providers_are_readable_and_fail_closed(world):
    from types import SimpleNamespace

    from app.ingest.daily_bars_gapfill import DailyGap
    from app.ingest.daily_bars_gapfill_production import (
        build_gapfill_inputs,
        quota_evidence,
        requested_codes,
        scan_n1,
        startup_self_check,
    )

    w = world
    with w.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == OWNER).values(
            created_at=w.stamp - dt.timedelta(days=1), reviewed_at=None))
    with w.engine.connect() as conn:
        observations = list(scan_n1(conn, w.stamp) or [])
        assert observations
        assert {obs.cell.owner for obs in observations} == {OWNER}
        assert requested_codes(conn, OWNER, DAY) == set()
        evidence = quota_evidence(conn, DailyGap(OWNER, DAY, CODES[0], LICENCE), w.stamp)
        assert evidence is None
    settings = SimpleNamespace(
        daily_bars_gapfill_enabled=False,
        daily_bars_source="mairui",
        ingest_paused_key=w.key,
    )
    assert build_gapfill_inputs(settings=settings, redis_client=w.client) is None
    assert startup_self_check(settings) is None
    settings.daily_bars_gapfill_enabled = True
    inputs = build_gapfill_inputs(settings=settings, redis_client=w.client)
    assert inputs is not None and callable(inputs.scan) and callable(inputs.quota)
    assert startup_self_check(settings) is None
    settings.daily_bars_source = "off"
    assert startup_self_check(settings) == "daily_bars_gapfill_source_invalid"


def test_gapfill_scan_unknown_sends_zero(world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import enqueue_gaps

    w = world
    inputs = replace(sources(w), scan=lambda conn, now: None)
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []


def test_gapfill_quota_unknown_sends_zero(world):
    from dataclasses import replace

    from app.ingest.daily_bars_gapfill import enqueue_gaps

    w = world
    inputs = replace(sources(w), quota=lambda conn, cell, now: None)
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []


def test_resume_skips_auto_gapfill_successor(world):
    w = world
    seed_pending(w)
    with w.engine.begin() as conn:
        conn.execute(update(outbox).values(status="failed", error_code="daily_bars_resume_pending"))
    before = counts(w)
    assert consumer._resume(
        w.engine, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    ) is False
    assert counts(w) == before and w.calls == []


def test_production_requested_includes_manual_outbox_scope(world):
    from app.ingest.daily_bars_gapfill_production import requested_codes

    w = world
    with w.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=[CODES[0]], now=NOW,
            grant_reader=lambda _: w.grant,
        ) == 1
    with w.engine.connect() as conn:
        assert requested_codes(conn, OWNER, DAY) == {CODES[0]}


def test_production_requested_unknown_se1_fails_closed(world, tmp_path, monkeypatch):
    import app.ingest.daily_bars_gapfill_production as production

    w = world
    monkeypatch.setattr(production, "SE1_RECEIPT_DIR", tmp_path)
    (tmp_path / "sent").write_bytes(b"attempt reserved\n")
    with w.engine.connect() as conn:
        assert production.requested_codes(conn, OWNER, DAY) is None

def test_production_quota_free_or_unknown_returns_none_and_never_sends(world):
    from types import SimpleNamespace

    from app.ingest.daily_bars_gapfill import DailyGap, enqueue_gaps
    from app.ingest.daily_bars_gapfill_production import (
        build_gapfill_inputs,
        quota_evidence,
    )

    w = world
    with w.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == OWNER).values(
            created_at=w.stamp - dt.timedelta(days=1), reviewed_at=None))
    with w.engine.connect() as conn:
        assert quota_evidence(conn, DailyGap(OWNER, DAY, CODES[0], LICENCE), w.stamp) is None
    settings = SimpleNamespace(
        daily_bars_gapfill_enabled=True,
        daily_bars_source="mairui",
        ingest_paused_key=w.key,
    )
    inputs = build_gapfill_inputs(settings=settings, redis_client=w.client)
    assert inputs is not None
    result = enqueue_gaps(
        w.engine, inputs, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.root / "STOP", halt=w.root / "listed-halt",
    )
    assert result.enqueued == 0 and counts(w) == [0, 0] and w.calls == []


def test_production_scan_requires_readable_ohlc_and_handles_suspension(world):
    from app.ingest.daily_bars_gapfill_production import scan_n1

    w = world
    with w.engine.begin() as conn:
        conn.execute(update(users).where(users.c.id == OWNER).values(
            created_at=w.stamp - dt.timedelta(days=1), reviewed_at=None))
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=False,
            open=None, high=None, low=None, close=None, volume=1, amount=1,
        ), [{"code": CODES[0]}])
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=False,
            open=8, high=8, low=8, close=8, volume=1, amount=1,
        ), [{"code": CODES[1]}])
        conn.execute(insert(daily_bars).values(
            trade_date=DAY, source="mairui", source_licence_id=LICENCE,
            adj_type="none", fetched_at=w.stamp, is_suspended=True,
            open=8, high=8, low=8, close=8, volume=0, amount=0,
        ), [{"code": CODES[2]}])
        conn.execute(insert(daily_bars).values(
            trade_date=dt.date(2026, 11, 13), source="mairui",
            source_licence_id=LICENCE, adj_type="none", fetched_at=w.stamp,
            is_suspended=False, open=8, high=8, low=8, close=8, volume=1, amount=1,
        ), [{"code": CODES[2]}])
        assert enqueue(
            conn, trade_date=DAY, user_id=OWNER, window_trading_days=1,
            batch_kind="backfill", codes=[CODES[2]], now=w.stamp,
            grant_reader=lambda _: w.grant,
        ) == 1
        run = conn.scalar(select(outbox.c.pipeline_run_id))
        conn.execute(update(outbox).values(
            status="done", attempted_at=w.stamp, finished_at=w.stamp))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run).values(
            status="ok",
            stats={"user_id": str(OWNER), "window_trading_days": 1,
                   "plan": [[CODES[2], DAY.isoformat(), DAY.isoformat()]],
                   "reserved": 1, "settled": 1, "inserted": 1},
        ))
    with w.engine.connect() as conn:
        observations = list(scan_n1(conn, w.stamp) or [])
    by_code = {obs.cell.code: obs for obs in observations if obs.cell.day == DAY}
    assert by_code[CODES[0]].status == "undetermined"
    assert CODES[1] not in by_code
    assert CODES[2] not in by_code
