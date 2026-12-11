"""R1 exercises fictional bars and requests on isolated PG and Redis."""

import datetime as dt
import json
import uuid
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import daily_bars, quotes_snapshot
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import daily_reports, pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress
from app.ingest.daily_bars_empty import proven_b1_attempts
from app.ingest.daily_bars_gapfill import DailyGap, production_gapfill_inputs
from app.ingest.daily_bars_routine import routine_close_pending
from app.marketdata import daily_snapshot
from app.marketdata.daily_snapshot import daily_bars_ready, prepare_owned_snapshot
from app.reports.service import build, latest
from app.workers import daily, jobs
from sqlalchemy import delete, func, insert, select, update

from tests.backend.unit.test_daily_bars_gapfill import CODES, LICENCE, OWNER, world  # noqa: F401
from tests.backend.unit.test_daily_market_close_pg import market_close, natural, plan  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401


def at(w, hour, minute, second=0):
    return dt.datetime.combine(w.day, dt.time(hour, minute, second), w.stamp.tzinfo)


def stage_empty(w, codes):
    # Fixture receipts and prices are synthetic and confined to this PG instance.
    with w.engine.begin() as conn:
        conn.execute(delete(watchlist_items).where(watchlist_items.c.user_id == OWNER))
        conn.execute(insert(watchlist_items), [
            {"user_id": OWNER, "security_code": code} for code in codes
        ])
        conn.execute(insert(quotes_snapshot), [
            {
                "code": code, "ts": at(w, 15, 1), "fetched_at": at(w, 15, 2),
                "source": "mairui", "source_licence_id": LICENCE,
                "price": 8, "volume": 100, "amount": 800, "batch_id": uuid.uuid4(),
                "payload": {},
            }
            for code in codes
        ])
    w.empty_response = True
    natural(w)
    assert len(w.calls) == len(codes)
    with w.engine.connect() as conn:
        assert set(proven_b1_attempts(
            conn, owner=OWNER, licence=LICENCE, codes=codes, day=w.day, now=at(w, 17, 19),
        )) == set(codes)


def enqueue_slot(w):
    return consumer.enqueue_personal_b1_retry(
        w.engine, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
        stop=w.stop, halt=w.halt, paused_check=lambda: False,
    )


def slot_rows(w):
    with w.engine.connect() as conn:
        return conn.execute(
            select(outbox.c.id, outbox.c.status, outbox.c.attempted_at,
                   outbox.c.error_code, pipeline_runs.c.stats)
            .join_from(outbox, pipeline_runs)
            .where(pipeline_runs.c.stats["b1_retry"].is_not(None))
            .order_by(outbox.c.idempotency_key)
        ).all()


def requests_for(w, code):
    r = ingest_request_log.c
    with w.engine.connect() as conn:
        return conn.execute(
            select(r.status, r.priority).where(
                r.licence_id == LICENCE, r.endpoint_key == "daily_bars.history",
                func.split_part(r.dedup_key, ":", 3) == code, r.status != "dropped",
            ).order_by(r.requested_at)
        ).all()


def test_two_b1_codes_then_listed_third_request_hard_cap(market_close):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:2])
    w.stamp = at(w, 17, 19)
    for _ in range(4):
        w.heartbeat()
    assert {r.status for r in slot_rows(w)} == {"done"}
    for code in CODES[:2]:
        assert requests_for(w, code) == [("done", "P1"), ("done", "P1")]
    w.stamp = at(w, 17, 45)
    for _ in range(10):
        w.heartbeat()
    for code in CODES[:2]:
        assert requests_for(w, code) == [("done", "P1"), ("done", "P1"), ("done", "P2")]
    w.stamp = at(w, 19, 2)
    for _ in range(3):
        w.heartbeat()
    assert all(len(requests_for(w, code)) == 3 for code in CODES[:2])
    assert plan(w)["status"] == "partial"
    assert not w.halt.exists()


def test_expired_slot_leaves_third_request_for_production_gapfill(market_close):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 1
    w.stamp = at(w, 17, 20, 30)
    w.heartbeat()
    row, = slot_rows(w)
    assert row.status == "failed" and row.attempted_at is None
    assert requests_for(w, CODES[0]) == [("done", "P1")]
    w.stamp = at(w, 17, 45)
    for _ in range(8):
        w.heartbeat()
    assert requests_for(w, CODES[0]) == [("done", "P1"), ("done", "P2")]
    w.stamp = at(w, 19, 2)
    w.empty_response = False
    w.heartbeat()
    assert requests_for(w, CODES[0]) == [("done", "P1"), ("done", "P2"), ("done", "P2")]
    assert not w.halt.exists()


def test_proven_suspension_and_uncertain_wire_are_held(market_close):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:2])
    with w.engine.begin() as conn:
        conn.execute(update(quotes_snapshot).where(quotes_snapshot.c.code == CODES[0]).values(
            volume=0, amount=0,
        ))
        conn.execute(update(ingest_request_log).where(
            func.split_part(ingest_request_log.c.dedup_key, ":", 3) == CODES[1],
        ).values(status="failed", http_status=None, mairui_code="uncertain_network_result"))
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 0
    w.calls.clear()
    w.heartbeat()
    assert not w.calls
    assert slot_rows(w) == []


@pytest.mark.parametrize("boundary", ["slow_connect", "slow_read", "last_second", "queued", "at_wire"])
def test_slot_deadline_and_lease_handoff(market_close, monkeypatch, boundary):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 1
    seconds = {"slow_read": 12, "queued": 30}.get(boundary, 29)
    w.stamp = at(w, 17, 20, seconds)
    starts = []
    phases = []
    live_get = egress.mairui_get.func

    def check_handoff():
        with w.engine.connect() as conn:
            assert routine_close_pending(conn, w.stamp)
        with egress.single_egress(w.engine) as lease:
            assert lease is None

    def synthetic_https(_path, _secret, _query, *, decimal, at_wire, on_response,
                        on_raw_response, before_connect):
        phases.append("connect")
        if boundary == "slow_connect":
            w.stamp = at(w, 17, 20, 30)
        at_wire()
        starts.append(w.stamp)
        if boundary in {"slow_read", "last_second"}:
            phases.append("response_header")
            w.stamp = at(w, 17, 21, 1)
            check_handoff()
            phases.append("response_body")
        return 200, []

    monkeypatch.setattr(egress, "_https_get", synthetic_https)
    monkeypatch.setattr(egress, "mairui_get", partial(live_get, transport=synthetic_https))
    if boundary == "at_wire":
        original_mark = egress.pacing.mark_wire

        def expire_after_reservation(engine, slot):
            original_mark(engine, slot)
            w.stamp = at(w, 17, 20, 30)

        monkeypatch.setattr(egress.pacing, "mark_wire", expire_after_reservation)
    w.heartbeat()
    row, = slot_rows(w)
    if boundary in {"slow_read", "last_second"}:
        assert starts == [at(w, 17, 20, seconds)]
        assert phases == ["connect", "response_header", "response_body"]
        assert row.status == "done"
        assert row.stats["reserved"] == row.stats["settled"] == 1
        assert len(requests_for(w, CODES[0])) == 2
    else:
        assert len(starts) == 0
        assert row.status == "failed" and row.error_code == "daily_bars_batch_expired"
        assert row.attempted_at is None
        assert row.stats.get("reserved", 0) == row.stats.get("settled", 0) == 0
        assert len(requests_for(w, CODES[0])) == 1
        if boundary == "queued":
            assert phases == []
    with w.engine.connect() as conn:
        assert not routine_close_pending(conn, w.stamp)
        assert daily_bars_ready(conn, OWNER, w.day)[0]
    with egress.single_egress(w.engine) as lease:
        assert lease is not None


def test_dns_crossing_b1_cutoff_forbids_socket_creation(market_close, monkeypatch):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 1
    w.stamp = at(w, 17, 20, 29)
    limit = mairui_egress_limits.c
    with w.engine.connect() as conn:
        before = conn.execute(select(limit.scope, limit.http_attempts, limit.quota_units)).all()

    def resolve(*args, **kwargs):
        assert w.stamp == at(w, 17, 20, 29)
        w.stamp = at(w, 17, 20, 30)
        return [(2, 1, 0, "", ("192.0.2.1", 443))]

    dns = Mock(side_effect=resolve)
    socket_factory = Mock(side_effect=AssertionError("outside B1 window"))
    tls_factory = Mock(side_effect=AssertionError("outside B1 window"))
    monkeypatch.setattr(egress, "socket", SimpleNamespace(
        AF_INET=2, SOCK_STREAM=1, getaddrinfo=dns, socket=socket_factory,
    ))
    monkeypatch.setattr(egress, "ssl", SimpleNamespace(create_default_context=tls_factory))
    monkeypatch.setattr(egress, "mairui_get", egress.mairui_get.func)
    w.heartbeat()

    dns.assert_called_once()
    socket_factory.assert_not_called()
    tls_factory.assert_not_called()
    row, = slot_rows(w)
    assert row.status == "failed" and row.error_code == "daily_bars_batch_expired"
    assert row.attempted_at is None and row.stats.get("reserved", 0) == 0
    assert requests_for(w, CODES[0]) == [("done", "P1")]
    with w.engine.connect() as conn:
        after = conn.execute(select(limit.scope, limit.http_attempts, limit.quota_units)).all()
        assert sorted(before) == sorted(after)
        assert all(row == (None, False) for row in conn.execute(select(
            limit.token, limit.wire_charged,
        )))
        assert not routine_close_pending(conn, w.stamp)
    with egress.single_egress(w.engine) as lease:
        assert lease is not None


def test_b1_licence_backoff_does_not_create_generic_wake(market_close, monkeypatch):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:2])
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 2
    w.heartbeat()
    assert sorted(row.status for row in slot_rows(w)) == ["done", "pending"]
    assert len(w.calls) == 3
    w.stamp = at(w, 17, 19, 5)
    retry_at = at(w, 17, 19, 35)
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(
            user_data_licences.c.id == LICENCE,
        ).values(paused_until=retry_at))
    consumer.wake_delayed(w.engine, w.client, clock=lambda: w.stamp, stop=w.stop, halt=w.halt)
    assert w.client.zcard(jobs.DELAYED_KEY) == 0
    w.stamp = at(w, 17, 19, 36)
    monkeypatch.setattr(jobs, "slot_jobs", lambda *_: [])
    assert jobs.beat_slots(w.settings, w.client, w.stamp) == []
    assert jobs.worker_tick(w.settings, w.client) == []
    with w.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(outbox).where(
            outbox.c.idempotency_key.contains(":daily:1:codes="),
        )) == 0
    for _ in range(2):
        w.heartbeat()
    assert [row.status for row in slot_rows(w)] == ["done", "done"]
    assert all(requests_for(w, code) == [("done", "P1"), ("done", "P1")] for code in CODES[:2])


def test_operator_pause_holds_enqueued_b1_until_expiry(market_close):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.stamp = at(w, 17, 19)
    assert enqueue_slot(w) == 1
    w.calls.clear()
    w.stamp = at(w, 17, 19, 30)
    args = {
        "grant_reader": lambda _: w.grant,
        "clock": lambda: w.stamp,
        "stop": w.stop,
        "halt": w.halt,
        "paused_check": lambda: True,
        "transport": fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: "fictional"),
    }
    row, = slot_rows(w)
    assert consumer.process(w.engine, row.id, **args) == "delayed"
    tick_args = {key: value for key, value in args.items() if key not in {"clock", "stop", "halt"}}
    assert consumer.tick(w.engine, **tick_args) == 0
    assert slot_rows(w)[0].status == "pending"
    assert not w.calls
    w.stamp = at(w, 17, 20, 30)
    assert consumer.tick(w.engine, **tick_args) == 1
    row, = slot_rows(w)
    assert row.status == "failed" and row.error_code == "daily_bars_batch_expired"
    assert row.attempted_at is None
    assert row.stats.get("reserved", 0) == row.stats.get("settled", 0) == 0
    assert not w.calls


def test_listed_isolates_only_proven_wire_and_keeps_other_pages(market_close, monkeypatch):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.empty_response = False
    live_get = egress.mairui_get.func
    transport = egress.mairui_get.keywords["transport"]
    unknown = fetcher.history_path(CODES[0])
    failures = []

    def page(path, token, query, *, decimal):
        if path == unknown:
            failures.append(path)
            raise egress.WireNetworkError("uncertain_network_result")
        return transport(path, token, query, decimal=decimal)

    monkeypatch.setattr(egress, "mairui_get", partial(live_get, transport=page))
    # Other pages can run once the existing upstream network pacing pause ends.
    w.stamp = at(w, 17, 45)
    for _ in range(9):
        w.heartbeat()
        w.stamp += dt.timedelta(minutes=2)
    assert failures == [unknown]
    w.stamp = at(w, 19, 2)
    w.heartbeat()
    assert requests_for(w, CODES[0]) == [("done", "P1"), ("failed", "P2")]
    assert all(len(requests_for(w, code)) == 1 for code in CODES[1:])
    assert plan(w)["status"] == "partial"
    assert not w.halt.exists()
    with w.engine.connect() as conn:
        assert conn.scalar(select(outbox.c.error_code).where(
            outbox.c.status == "failed", outbox.c.error_code == "daily_bars_network",
        )) == "daily_bars_network"


@pytest.fixture
def prior_report(market_close, monkeypatch):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.stamp = at(w, 17, 30)
    monkeypatch.setattr(daily, "_phase_now", lambda: w.stamp)
    daily.record_intent(w.settings, daily.ANALYZE, str(w.day))
    daily.record_intent(w.settings, daily.REPORT, str(w.day))
    assert daily.analysis_task(w.settings, str(w.day)) == 1
    assert daily.report_task(w.settings, str(w.day)) == 1
    with w.engine.connect() as conn:
        previous = latest(conn, OWNER, w.day)
        assert previous.revision == 1 and previous.status == "partial"
        assert not previous.summary["daily_bars_complete"]
        w.original_report = previous.id
    w.stamp = at(w, 19, 2)
    return w


def commit_bar(w):
    with w.engine.begin() as conn:
        # A committed, synthetic replacement for the test transport.
        conn.execute(insert(daily_bars).values(
            code=CODES[0], trade_date=w.day, adj_type="none", source="mairui",
            source_licence_id=LICENCE, fetched_at=w.stamp, is_suspended=False,
            open=8, high=8, low=8, close=8, pre_close=8, volume=100, amount=800,
        ))


def reconcile(w):
    return daily.reconcile_post_close_bar_recovery(w.settings, w.engine, w.client, now=w.stamp)


def recovery_intents(w):
    r = pipeline_runs.c
    with w.engine.connect() as conn:
        return conn.execute(select(r.step, r.status, r.stats).where(
            r.step.startswith("tb76.intent."), r.stats.contains({"post_close_bar_recovery": True}),
        ).order_by(r.step)).all()


def assert_revised(w):
    with w.engine.connect() as conn:
        reports = conn.execute(select(daily_reports).order_by(daily_reports.c.revision)).all()
        assert [row.revision for row in reports] == [1, 2]
        before, after = reports
        assert before.id == w.original_report and before.body["stocks"][0]["close"] is None
        assert after.body["stocks"][0]["close"] is not None
        assert after.summary["post_close_bar_recovery"] is True
        assert after.summary["daily_bars_complete"] is True
        assert after.summary["supersedes_revision"] == 1
        assert all(not gap["key"].startswith("pipeline.daily_bars_missing:") for gap in after.gaps)
        return after.id


@pytest.mark.parametrize("loss", ["before_intent", "before_lpush"])
def test_lost_delivery_recovers_from_committed_bar(prior_report, monkeypatch, loss):
    w = prior_report
    commit_bar(w)
    if loss == "before_lpush":
        with monkeypatch.context() as patch:
            def crash(*_a, **_k):
                raise OSError("synthetic queue outage")
            patch.setattr(jobs, "enqueue_daily_task", crash)
            with pytest.raises(OSError, match="synthetic"):
                reconcile(w)
        assert [r.status for r in recovery_intents(w)] == ["running", "running"]
    else:
        assert recovery_intents(w) == []
    assert w.client.llen(jobs.QUEUE_KEY) == 0
    assert reconcile(w) == 1 and reconcile(w) == 0
    assert jobs.worker_tick(w.settings, w.client)[:2] == [
        (daily.ANALYZE, "ok"), (daily.REPORT, "ok"),
    ]
    revised = assert_revised(w)
    with w.engine.begin() as conn:
        assert build(conn, OWNER, w.day, w.stamp, post_close_bar_recovery=True) == revised
    assert reconcile(w) == 0


@pytest.mark.parametrize("phase", [daily.ANALYZE, daily.REPORT])
def test_phase_retry_preserves_recovery_and_final_analysis_failure_still_reports(
    prior_report, monkeypatch, phase,
):
    w = prior_report
    commit_bar(w)
    assert reconcile(w) == 1
    failing = daily.analyze if phase == daily.ANALYZE else daily.build
    seen = []

    def fail(*args, **kwargs):
        seen.append(kwargs["post_close_bar_recovery"])
        if phase == daily.ANALYZE or len(seen) == 1:
            raise RuntimeError("synthetic execution outage")
        return failing(*args, **kwargs)

    monkeypatch.setattr(daily, "analyze" if phase == daily.ANALYZE else "build", fail)
    outcomes = jobs.worker_tick(w.settings, w.client)
    assert (phase, "failed") in outcomes
    assert any(row.status == "running" for row in recovery_intents(w))
    if phase == daily.ANALYZE:
        assert (daily.REPORT, "ok") not in outcomes
    for _ in range(jobs.MAX_ATTEMPTS - 1 if phase == daily.ANALYZE else 1):
        payload, = w.client.zrange(jobs.DELAYED_KEY, 0, -1)
        assert json.loads(payload)["args"]["post_close_bar_recovery"] is True
        w.client.zrem(jobs.DELAYED_KEY, payload)
        w.client.lpush(jobs.QUEUE_KEY, payload)
        outcomes = jobs.worker_tick(w.settings, w.client)
    assert (daily.REPORT, "ok") in outcomes
    assert all(seen) and len(seen) >= 2
    assert_revised(w)


def test_hourly_recover_replays_stalled_phase(prior_report):
    w = prior_report
    commit_bar(w)
    assert reconcile(w) == 1
    lost = w.client.rpop(jobs.QUEUE_KEY)
    assert json.loads(lost)["task"] == daily.ANALYZE
    r = pipeline_runs.c
    stale_id = uuid.uuid4()
    started = w.stamp - dt.timedelta(hours=2)
    with w.engine.begin() as conn:
        conn.execute(update(pipeline_runs).where(
            r.stats.contains({"post_close_bar_recovery": True}),
        ).values(started_at=started))
        intent_stats = conn.scalar(select(r.stats).where(
            r.step == "tb76.intent." + daily.ANALYZE,
            r.stats.contains({"post_close_bar_recovery": True}),
        ))
        conn.execute(insert(pipeline_runs).values(
            id=stale_id, kind="daily_batch", step="tb76." + daily.ANALYZE,
            run_date=w.day, status="running", stats=intent_stats, started_at=started,
        ))
    assert daily.recover_task(w.settings, str(OWNER)) == 1
    pending = [json.loads(raw) for raw in w.client.lrange(jobs.QUEUE_KEY, 0, -1)]
    assert pending and all(job["args"]["post_close_bar_recovery"] is True for job in pending)
    jobs.worker_tick(w.settings, w.client)
    assert_revised(w)
    with w.engine.connect() as conn:
        assert conn.scalar(select(r.status).where(r.id == stale_id)) == "skipped"


def test_production_gapfill_uses_late_bar_and_replays_report(prior_report):
    w = prior_report
    # Mark the listed cohort outside this fixture's first page.
    p = pipeline_runs.c
    with w.engine.begin() as conn:
        conn.execute(update(pipeline_runs).where(p.step == "daily_bars.listed_close").values(
            status="partial", finished_at=w.stamp,
        ))
    w.empty_response = False
    w.heartbeat()
    assert requests_for(w, CODES[0]) == [("done", "P1"), ("done", "P2")]
    assert json.loads(w.client.lindex(jobs.QUEUE_KEY, 0))["args"]["post_close_bar_recovery"] is True
    jobs.worker_tick(w.settings, w.client)
    assert_revised(w)


def test_production_gapfill_classifies_owned_bars_and_entitlement(market_close):  # noqa: F811
    w = market_close
    w.stamp = at(w, 19, 2)
    inputs = production_gapfill_inputs(w.settings, w.client)
    with w.engine.begin() as conn:
        conn.execute(insert(watchlist_items), [
            {"user_id": OWNER, "security_code": code} for code in CODES[1:]
        ])
        for index, fetched, source, licence, suspended in (
            (0, at(w, 16, 5), "mairui", LICENCE, False),
            (2, at(w, 17, 30), "tdx_local", None, None),
            (3, at(w, 17, 30), None, None, False),
            (4, at(w, 17, 30), "mairui", LICENCE, False),
        ):
            # Isolated synthetic observations for the real production scan.
            conn.execute(insert(daily_bars).values(
                code=CODES[index], trade_date=w.day, adj_type="none", source=source,
                source_licence_id=licence, fetched_at=fetched, is_suspended=suspended,
                open=8, high=8, low=8, close=8, pre_close=None if source == "tdx_local" else 8,
                volume=100, amount=800,
            ))
        assert list(inputs.scan(conn, at(w, 18, 59))) == []
        observations = {obs.cell.code: (obs.status, obs.reason) for obs in inputs.scan(conn, w.stamp)}
        assert observations == {
            CODES[0]: ("early_not_final", "early_bar"),
            CODES[1]: ("missing", "daily_bar_missing"),
            CODES[2]: ("missing", "daily_bar_missing"),
            CODES[3]: ("undetermined", "daily_row_unreadable"),
        }
        assert inputs.requested(conn, OWNER, dt.date(2026, 11, 30)) is None
        assert inputs.requested(conn, OWNER, w.day) == set()
        cell = DailyGap(OWNER, w.day, CODES[1], LICENCE)
        assert inputs.quota(conn, cell, w.stamp).rule == "rate_only"
        assert inputs.quota(
            conn, DailyGap(OWNER, w.day, CODES[1], uuid.uuid4()), w.stamp,
        ) is None
    w.active = None
    with w.engine.connect() as conn:
        assert list(inputs.scan(conn, w.stamp)) == []
    assert not w.calls


def test_b1_planner_does_not_send_under_operator_pause(market_close):  # noqa: F811
    w = market_close
    stage_empty(w, CODES[:1])
    w.calls.clear()
    w.stamp = at(w, 17, 19)

    def unavailable():
        raise OSError("synthetic pause read failed")

    for check in (lambda: True, unavailable):
        assert consumer.enqueue_personal_b1_retry(
            w.engine, grant_reader=lambda _: w.grant, clock=lambda: w.stamp,
            stop=w.stop, halt=w.halt, paused_check=check,
        ) == 0
    assert slot_rows(w) == []
    assert not w.calls


def test_only_same_day_bar_crosses_ordinary_report_cutoff(prior_report):
    w = prior_report
    commit_bar(w)
    earlier = w.day - dt.timedelta(days=1)
    with w.engine.begin() as conn:
        conn.execute(insert(daily_bars).values(
            code=CODES[0], trade_date=earlier, adj_type="none", source="mairui",
            source_licence_id=LICENCE, fetched_at=w.stamp, is_suspended=False,
            open=8, high=8, low=8, close=8, pre_close=8, volume=100, amount=800,
        ))
        original, issues = prepare_owned_snapshot(conn, OWNER, w.day, now=w.stamp)
        assert original.items["instruments"] == []
        assert issues == (f"daily_bars_after_asof:{CODES[0]}",)
        recovered, issues = prepare_owned_snapshot(
            conn, OWNER, w.day, now=w.stamp, post_close_bar_recovery=True,
        )
        assert issues == ()
        bars = recovered.items["instruments"][0]["bars"]
        assert [row["trade_date"] for row in bars] == [w.day.isoformat()]
        assert recovered.known_events["eval_cutoff"] == at(w, 17, 30).astimezone(
            dt.UTC,
        ).isoformat(timespec="microseconds")


def test_after_asof_gap_participates_in_report_recovery(prior_report, monkeypatch):
    w = prior_report
    routine_time = at(w, 17, 30)
    prefix = f"daily_bars_after_asof:{CODES[0]}"
    with w.engine.begin() as conn:
        conn.execute(insert(pipeline_runs).values(
            kind="daily_batch", step="tb76.daily_analysis", run_date=w.day,
            status="partial", started_at=routine_time, finished_at=routine_time + dt.timedelta(seconds=1),
            stats={"users": {str(OWNER): {"issues": [prefix]}}},
        ))
        build(conn, OWNER, w.day, routine_time + dt.timedelta(seconds=1))
        report = latest(conn, OWNER, w.day)
        assert any(gap["key"] == f"pipeline.{prefix}" for gap in report.gaps)
        assert not report.summary["daily_bars_complete"]
    commit_bar(w)
    with monkeypatch.context() as fixture:
        fixture.setattr(daily, "latest", lambda *_: SimpleNamespace(gaps=report.gaps, body={}))
        with w.engine.connect() as conn:
            assert daily._recovery_watermark(conn, OWNER, w.day, w.stamp) == (
                w.stamp.astimezone(dt.UTC).isoformat()
            )


def test_regular_report_clears_bar_repaired_within_ordinary_cutoff(
    market_close, monkeypatch,  # noqa: F811
):
    w = market_close
    stage_empty(w, CODES[:1])

    class SnapshotClock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return w.stamp.astimezone(tz)

    monkeypatch.setattr(daily_snapshot, "dt", SimpleNamespace(datetime=SnapshotClock, UTC=dt.UTC))
    w.stamp = at(w, 17, 19)
    with w.engine.connect() as conn:
        assert daily_bars_ready(conn, OWNER, w.day) == (True, (f"daily_bars_missing:{CODES[0]}",))
    w.empty_response = False
    w.heartbeat()
    w.stamp = at(w, 17, 30)
    with w.engine.connect() as conn:
        assert daily_bars_ready(conn, OWNER, w.day) == (True, ())
    monkeypatch.setattr(daily, "_phase_now", lambda: w.stamp)
    assert daily.analysis_task(w.settings, str(w.day)) == 1
    assert daily.report_task(w.settings, str(w.day)) == 1
    with w.engine.connect() as conn:
        report = latest(conn, OWNER, w.day)
        assert report.body["stocks"][0]["close"] is not None
        assert report.summary["daily_bars_complete"] is True
        assert report.summary["post_close_bar_recovery"] is False
