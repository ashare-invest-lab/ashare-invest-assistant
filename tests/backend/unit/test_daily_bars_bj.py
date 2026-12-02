"""BJ contract tests with a counted fake wire and disposable PostgreSQL/Redis."""

from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256

import pytest
import redis
from app.bj_offline_volume import (
    RowReject,
    _bj_write_unconfirmed,
    revoke_reviewed_bj_volume,
)
from app.bj_volume_evidence import confirm_reviewed_bj_volume
from app.cli import __main__ as cli
from app.cli import daily_bars_bj as bj_cli
from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import (
    data_licence_events,
    mairui_egress_limits,
    user_data_licences,
)
from app.db.tables.market import (
    daily_bars,
    master_snapshots,
    raw_payloads,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, egress, egress_limiter, runtime
from app.ingest.core import IngestCore
from app.ingest.daily_bars import BJ_ROUTE
from app.ingest.state import Priority
from app.marketdata import daily_bars as market
from app.marketdata.daily_bars_gaps import listed_market_gap_codes
from app.marketdata.daily_bars_outbox import enqueue
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP, cap_available
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from tests.backend.unit.ta172_bj_gate_support import pairs, reviewed_volume_files
from tests.backend.unit.test_daily_bars_consumer_c2 import GRANT
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401

D1 = dt.date(2025, 12, 31)
D2 = dt.date(2026, 1, 5)
D3 = dt.date(2026, 1, 6)
D4 = dt.date(2026, 1, 7)
NOW = dt.datetime(2026, 1, 7, 11, tzinfo=dt.UTC)
SYNTHETIC_SH, SYNTHETIC_SZ = "999991.SH", "999992.SZ"
FIRST, SECOND, UNKNOWN = ("920991.BJ", "920992.BJ", "920993.BJ")
OLD_CODES = ("439997.BJ", "839997.BJ", "879997.BJ")
TAG = "BJ-SYNTHETIC"
GATE_KEY = "ingest:paused:synthetic-bj"
REAL_GET = egress.mairui_get


def _rows(*days, adjust="n"):
    close = 10 if adjust == "n" else 20
    return [
        {"t": day.isoformat(), "o": close, "h": close + 1, "l": close - 1, "c": close,
         "v": Decimal("3.1200"), "a": 3120, "sf": 0}
        for day in days
    ]


def _seed_security(conn, code, *, first=D1, exchange="BJ", basis="listing"):
    conn.execute(
        insert(securities).values(
            code=code, type="stock", name="synthetic", exchange=exchange,
            listing_status="listed", list_date=first, list_date_basis=basis,
        )
    )


@pytest.fixture
def bj_world_with_real_gate(c2_world, redis_url, monkeypatch, capsys):  # noqa: F811 - fixture forwarding
    world = c2_world
    world.grant = replace(GRANT, start=NOW - dt.timedelta(days=1), end=NOW + dt.timedelta(days=1))
    world.responses = {}
    world.priorities = []
    world.clock = NOW
    world.stops = bj_cli.StopPaths(*(world.root / name for name in ("STOP", "SHARED", "BJ", "D1")))
    world.enabled = True
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        conn.exec_driver_sql("CREATE SCHEMA ops")
        for table in (
            securities, master_snapshots, security_listing_status_history,
            user_data_licences, data_licence_events, mairui_egress_limits, raw_payloads,
        ):
            table.create(conn)
        conn.exec_driver_sql("DROP TABLE app.user_data_licence_status")
        conn.exec_driver_sql(
            "CREATE VIEW app.user_data_licence_status AS "
            "SELECT id,user_id,tier,status,expires_on,deleted_at,paused_until,"
            "per_minute_limit_override "
            "FROM app.user_data_licences"
        )
        conn.execute(insert(user_data_licences).values(
            id=GRANT.licence_id, user_id=GRANT.user_id, seal_key_version=1,
            ciphertext=b"\x00", licence_hmac=b"\x00", status="active", tier="diamond",
        ))
        conn.execute(delete(trading_calendar))
        calendar = [D1 + dt.timedelta(days=i) for i in range((D4 - D1).days + 1)]
        conn.execute(insert(trading_calendar), [
            {"date": day, "is_open": day in (D1, D2, D3, D4)} for day in calendar
        ])
        _seed_security(conn, FIRST)
        _seed_security(conn, SECOND)
        _seed_security(conn, "999991.SH", exchange="SH")

    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: world.grant)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "synthetic-placeholder")
    # Reuse the real shared lease, admission, pacing, call classification and settlement.
    # Only the HTTP transport is replaced.

    def send(**kwargs):
        assert kwargs["decimal"] is True

        def wire(path, _credential, query, *, decimal):
            assert decimal
            world.calls.append((path, query))
            world.priorities.append(kwargs["priority"])
            reply = world.responses[path, query]
            if isinstance(reply, Exception):
                raise reply
            return reply

        return REAL_GET(**kwargs, transport=wire)

    monkeypatch.setattr(egress, "mairui_get", send)
    cfg = Settings(
        _env_file=None, daily_bars_source="mairui", redis_url=redis_url,
        ingest_paused_key=GATE_KEY,
    )
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    # Advance shared pacing within a synthetic session and across clock changes.
    started = time.monotonic()
    monkeypatch.setattr(
        egress_limiter, "_clock",
        lambda _: world.clock + dt.timedelta(seconds=time.monotonic() - started),
    )
    monkeypatch.setattr(
        runtime, "get_ingest_core",
        lambda: IngestCore(cfg=cfg.business.ingest.licences, engine=world.engine),
    )
    with redis.Redis.from_url(redis_url) as client:
        world.redis = client

        def run(*codes, start=D1, end=D2, page_days=250, cap=5, tag=TAG, apply=True, evidence=None):
            argv = ["--start", str(start), "--end", str(end), "--page-days", str(page_days)]
            if codes:
                argv += ["--codes", ",".join(codes)]
            if apply:
                argv += ["--apply", "--tag", tag, "--max-calls", str(cap)]
            if evidence is not None:
                argv += ["--unit-evidence", str(evidence)]
            rc = bj_cli.main(
                argv, settings=cfg, engine=world.engine, clock=lambda: world.clock,
                stops=world.stops,
            )
            output = capsys.readouterr().out
            return rc, dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

        world.run = run
        try:
            yield world
        finally:
            client.delete(GATE_KEY)


@pytest.fixture
def bj_world(bj_world_with_real_gate, monkeypatch):
    world = bj_world_with_real_gate
    monkeypatch.setattr(
        market, "_bj_write_unconfirmed", lambda row: not world.enabled and row["code"].endswith(".BJ"),
    )
    return world


def _reply(world, code, start, end, *days, adjust="n", status=200, body=None):
    path = BJ_ROUTE.format(code=code, adjust=adjust)
    query = f"?st={start:%Y%m%d}&et={end:%Y%m%d}"
    world.responses[path, query] = (status, _rows(*days, adjust=adjust) if body is None else body)
    return path, query


def _facts(world):
    with world.engine.connect() as conn:
        entries = conn.execute(
            select(pipeline_runs.c.status, pipeline_runs.c.stats)
            .where(pipeline_runs.c.step == BJ_HISTORY_STEP)
        ).all()
        values = conn.execute(
            select(daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.adj_type,
                   daily_bars.c.volume)
            .order_by(daily_bars.c.code, daily_bars.c.trade_date, daily_bars.c.adj_type)
        ).all()
        return entries, values


def test_registered_cli_defaults_to_dry_run():
    assert cli.COMMANDS["daily-bars-bj"] is bj_cli.main


def test_two_codes_two_days_cross_year_and_replay(bj_world):
    world = bj_world
    requests = [
        _reply(world, code, D1, D2, D1, D2, adjust=adjust)
        for code in (FIRST, SECOND) for adjust in ("n", "b")
    ]
    rc, report = world.run(apply=False)
    assert rc == 0 and report["estimated_calls"] == "4" and report["expected_rows"] == "8"
    assert report["dry-run sent"] == "0"
    assert _facts(world) == ([], []) and world.calls == []

    rc, report = world.run()
    assert rc == 0 and world.calls == requests
    assert all(query == "?st=20251231&et=20260105" for _, query in requests)
    assert world.priorities == [Priority.P2] * 4
    assert [report[key] for key in ("reserved", "settled", "inserted", "blocked")] == [
        "4", "4", "8", "0",
    ]
    runs, rows = _facts(world)
    assert rows == [
        (code, day, adj_type, Decimal(312))
        for code in (FIRST, SECOND) for day in (D1, D2) for adj_type in ("hfq", "none")
    ]
    assert len(runs) == 4 and all(
        stage == "ok" and stats["reserved"] == stats["settled"] == 1 for stage, stats in runs
    )
    with world.engine.connect() as conn:
        captures = conn.execute(select(raw_payloads)).all()
        closes = set(conn.execute(select(daily_bars.c.adj_type, daily_bars.c.close)).all())
    assert closes == {("none", Decimal(10)), ("hfq", Decimal(20))}
    assert {str(row.id) for row in captures} == {stats["raw_payload_id"] for _, stats in runs}
    assert {row.endpoint for row in captures} == {
        "/bj/history/{code}/d/n/", "/bj/history/{code}/d/b/",
    }
    assert all(row.fetched_at == NOW and row.status == "200" for row in captures)
    assert all(len(row.body) == 2 and len(row.body_hash) == 64 for row in captures)
    rc, report = world.run(tag="BJ-DUPLICATE")
    assert rc == 0 and report["reserved"] == "0" and report["ready_reused"] == "8"
    assert world.calls == requests and _facts(world) == (runs, rows)


def test_bound_daily_adapter_routes_bj_and_keeps_sh_sz_route(bj_world, monkeypatch):
    world = bj_world
    sh, sz = SYNTHETIC_SH, SYNTHETIC_SZ
    existing_market = fetcher.market_of
    # Map the reserved synthetic bare codes without changing the real route logic.
    synthetic_markets = {sh[:6]: "SH", sz[:6]: "SZ"}
    monkeypatch.setattr(
        fetcher, "market_of",
        lambda code: synthetic_markets[code] if code in synthetic_markets else existing_market(code),
    )
    query = "?st=20251231&et=20251231"
    requests = [
        _reply(world, FIRST, D1, D1, D1),
        (f"/hsstock/history/{sh}/d/n/", query),
        (f"/hsstock/history/{sz}/d/n/", query),
    ]
    for request in requests[1:]:
        world.responses[request] = (200, _rows(D1))

    for code in (FIRST, sh, sz):
        with egress.single_egress(world.engine) as lease:
            assert lease is not None
            send = fetcher.MairuiDailyBarsSource().bind(
                engine=world.engine, lease=lease, licence_id=world.grant.licence_id,
                user_id=world.grant.user_id, clock=lambda: NOW,
                stop=world.stops.stop, halt=world.stops.shared,
            )
            status, result = send(code, D1, D1)
            assert status == 200 and result is not None
            assert [(bar.code, bar.adj_type) for bar in result.bars] == [(code, "none")]

    assert world.calls == requests and world.priorities == [Priority.P1] * 3


def test_short_page_records_missing_day_stops_segment_and_resists_smaller_replay(bj_world):
    world = bj_world
    first = _reply(world, FIRST, D1, D2, D1)
    adjusted_first = _reply(world, FIRST, D1, D2, D1, D2, adjust="b")
    adjusted_last = _reply(world, FIRST, D3, D4, D3, D4, adjust="b")
    requests = [first, adjusted_first, adjusted_last]
    rc, report = world.run(FIRST, end=D4, page_days=2)
    assert rc == 0 and world.calls == requests
    assert report["inserted"] == "5" and report["missing"] == "1"
    runs, rows = _facts(world)
    assert [row for row in rows if row.adj_type == "none"] == [(FIRST, D1, "none", Decimal(312))]
    assert runs[0][0] == "partial" and runs[0][1]["missing_days"] == [D2.isoformat()]
    rc, report = world.run(FIRST, start=D2, end=D4, page_days=1, tag="BJ-DUPLICATE")
    assert rc == 0 and report["protected_missing"] == "3" and report["reserved"] == "0"
    assert world.calls == requests and _facts(world) == (runs, rows)


def test_two_full_pages_continue_and_respect_open_days(bj_world):
    world = bj_world
    requests = [
        _reply(world, FIRST, start, end, start, end, adjust=adjust)
        for adjust in ("n", "b") for start, end in ((D1, D2), (D3, D4))
    ]
    rc, report = world.run(FIRST, end=D4, page_days=2)
    assert rc == 0 and world.calls == requests
    assert report["inserted"] == "8"
    assert all(status == "ok" and stats["missing_days"] == [] for status, stats in _facts(world)[0])


def test_ready_day_divides_missing_segment(bj_world):
    world = bj_world
    with world.engine.begin() as conn:
        conn.execute(insert(daily_bars).values(
            code=FIRST, trade_date=D2, adj_type="none", open=10, high=11, low=9, close=10,
            volume=312, amount=3120, is_suspended=False, source="mairui",
            source_licence_id=world.grant.licence_id, fetched_at=NOW,
        ))
    first = _reply(world, FIRST, D1, D1, D1)
    second = _reply(world, FIRST, D3, D3, D3)
    adjusted = _reply(world, FIRST, D1, D3, D1, D2, D3, adjust="b")
    rc, report = world.run(FIRST, end=D3)
    assert rc == 0 and world.calls == [first, second, adjusted]
    assert report["ready_reused"] == "1" and report["inserted"] == "5"


def test_cap_is_cumulative_and_shared_across_bj_and_regular_outbox(bj_world):
    world = bj_world
    call_cap = {"tag": TAG, "max_calls": 2}
    with world.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=D4, user_id=world.grant.user_id, now=NOW,
            window_trading_days=1, batch_kind="backfill", codes=["999991.SH"],
            grant_reader=lambda _: world.grant, call_cap=call_cap,
        ) == 1
        run_id = conn.scalar(select(outbox.c.pipeline_run_id))
        stats = conn.scalar(select(pipeline_runs.c.stats).where(pipeline_runs.c.id == run_id))
        conn.execute(update(outbox).values(status="done", attempted_at=NOW, finished_at=NOW))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
            status="ok", stats={**stats, "reserved": 1, "settled": 1},
        ))
    first = _reply(world, FIRST, D1, D2, D1, D2)
    rc, report = world.run(cap=2)
    assert (rc, report["reserved"], report["stop_reason"], world.calls) == (
        1, "1", "call_cap_reached_or_unverified", [first],
    )
    assert report["stop_reason"] == "call_cap_reached_or_unverified"
    rc, report = world.run(SECOND, cap=2)
    assert rc == 1 and report["reserved"] == "0" and world.calls == [first]
    rc, report = world.run(SECOND, cap=3)
    assert rc == 1 and report["reserved"] == "0" and world.calls == [first]
    with world.engine.connect() as conn:
        assert not cap_available(conn, TAG, 2, additional=1, scope="call_cap")
        assert cap_available(conn, TAG, 2, additional=0, scope="call_cap")


def test_redis_pause_before_reservation(bj_world):
    world = bj_world
    world.redis.set(GATE_KEY, "1")
    rc, report = world.run()
    assert rc == 1 and report["stop_reason"] == "ingest_paused"
    assert report["reserved"] == "0" and world.calls == []
    assert _facts(world) == ([], []) and world.redis.exists(GATE_KEY) == 1


@pytest.mark.parametrize("flag", ["stop", "shared", "listed", "routine"])
def test_stop_and_halt_flags_are_preserved(bj_world, flag):
    world = bj_world
    path = getattr(world.stops, flag)
    path.write_text("synthetic halt")
    rc, report = world.run()
    assert rc == 1 and report["stop_reason"] == "halt_present"
    assert report["reserved"] == "0" and world.calls == []
    assert _facts(world) == ([], []) and path.read_text() == "synthetic halt"


def test_legacy_unknown_and_historical_listing_bounds(bj_world):
    world = bj_world
    with world.engine.begin() as conn:
        for code in OLD_CODES:
            _seed_security(conn, code)
        _seed_security(conn, UNKNOWN, first=D1, basis="neeq_select")
        conn.execute(insert(security_listing_status_history).values(
            code=SECOND, listing_status="listed", valid_from=D2, reason="exchange_list",
        ))
    requests = [
        _reply(world, code, start, D2, *days, adjust=adjust)
        for code, start, days in ((FIRST, D1, (D1, D2)), (SECOND, D2, (D2,)))
        for adjust in ("n", "b")
    ]
    rc, report = world.run()
    assert rc == 0 and world.calls == requests
    assert report["old_code_skipped"] == "3" and report["listing_unverified"] == "2"
    assert report["listed_bj"] == "5" and report["expected_rows"] == "6"
    assert report["inserted"] == "6"


def test_closed_write_gate_counts_all_blocked_rows_and_sends_zero(bj_world):
    world = bj_world
    world.enabled = False
    rc, report = world.run()
    assert rc == 1 and report["stop_reason"] == "bj_write_gate_closed"
    assert report["blocked"] == "8" and report["reserved"] == "0"
    assert world.calls == [] and _facts(world) == ([], [])


def test_write_gate_rechecked_after_response_keeps_the_page_partial(bj_world, monkeypatch):
    world = bj_world
    request = _reply(world, FIRST, D1, D1, D1)
    upsert = bj_cli.upsert_daily_bars

    def revoked(*args, **kwargs):
        world.enabled = False
        return upsert(*args, **kwargs)

    monkeypatch.setattr(bj_cli, "upsert_daily_bars", revoked)
    rc, report = world.run(FIRST, end=D1)
    assert (rc, world.calls, report["settled"], report["missing"]) == (1, [request], "1", "1")
    assert report["stop_reason"] == "bj_write_gate_closed"
    runs, rows = _facts(world)
    assert not rows and len(runs) == 1
    assert runs[0][0] == "partial" and runs[0][1]["missing_days"] == [D1.isoformat()]
    assert runs[0][1]["blocked"] == 1 and runs[0][1]["raw_payload_id"]


def test_bj_counts_in_shared_history_bucket_and_yields_to_realtime(bj_world, monkeypatch):
    world = bj_world
    world.clock = dt.datetime.combine(D4, dt.time(6, 58), dt.UTC)
    normal = _reply(world, FIRST, D1, D2, D1, D2)
    adjusted = _reply(world, FIRST, D1, D2, D1, D2, adjust="b")
    realtime = ("/hsrl/ssjy_more/999991.SH/", "")
    world.responses[realtime] = (200, [])

    rc, report = world.run(FIRST)
    assert rc == 0 and report["deferred_reason"] == "higher_priority_pending"
    assert dt.datetime.fromisoformat(report["retry_at"]) == dt.datetime.combine(
        D4, dt.time(7), dt.UTC,
    )
    assert report["stop_reason"] == "" and report["reserved"] == "0"
    assert world.calls == [] and _facts(world) == ([], [])
    with world.engine.connect() as conn:
        assert conn.execute(select(mairui_egress_limits.c.scope)).all() == []

    with egress.single_egress(world.engine) as lease:
        assert lease is not None
        reply = egress.mairui_get(
            lease=lease, core=runtime.get_ingest_core(), engine=world.engine,
            licence_id=world.grant.licence_id, user_id=world.grant.user_id,
            path=realtime[0], secret=daily_lists.credential(world.engine, world.grant.licence_id),
            priority=Priority.P0,
            clock=lambda: world.clock, stop=world.stops.stop, halt=world.stops.shared, decimal=True,
        )
    assert reply.status == 200 and world.calls == [realtime]
    world.clock = NOW

    def store_unavailable(*_args):
        raise SQLAlchemyError("synthetic ledger error")

    with monkeypatch.context() as scoped:
        scoped.setattr(egress_limiter, "mark_wire", store_unavailable)
        rc, report = world.run(FIRST)
    assert rc == 0 and report["deferred_reason"] == "shared_limiter_unavailable"
    assert report["stop_reason"] == "" and report["reserved"] == "0"
    assert world.calls == [realtime] and _facts(world) == ([], [])
    assert not any(path.exists() for path in (world.stops.shared, world.stops.listed))

    rc, report = world.run(FIRST)
    assert rc == 0 and report["reserved"] == report["settled"] == "2"
    assert world.calls == [realtime, normal, adjusted]
    assert world.priorities == [Priority.P0, Priority.P2, Priority.P2]
    limits = mairui_egress_limits.c
    with world.engine.connect() as conn:
        usage = {scope: (attempts, units) for scope, attempts, units in conn.execute(
            select(limits.scope, limits.http_attempts, limits.quota_units)
        )}
    assert usage["provider"] == (3, 3)
    assert usage["history"] == (2, 2)
    assert [v for k, v in usage.items() if k.startswith("licence:")] == [(3, 3)]


def test_same_day_pending_routine_takes_priority(bj_world):
    world = bj_world
    with world.engine.begin() as conn:
        assert enqueue(
            conn, trade_date=D4, user_id=world.grant.user_id, now=NOW,
            grant_reader=lambda _: world.grant,
        ) == 1
    rc, report = world.run()
    assert rc == 0 and report["deferred_reason"] == "higher_priority_pending"
    assert report["stop_reason"] == ""
    assert dt.datetime.fromisoformat(report["retry_at"]) == NOW + dt.timedelta(seconds=1)
    assert report["reserved"] == "0" and world.calls == [] and _facts(world) == ([], [])


def test_uncertain_send_is_charged_and_never_resent(bj_world):
    world = bj_world
    request = _reply(world, FIRST, D1, D2, D1, D2)
    world.responses[request] = egress.WireNetworkError("synthetic")
    rc, report = world.run(FIRST)
    assert rc == 1 and report["reserved"] == "1" and report["settled"] == "0"
    adjusted = _reply(world, FIRST, D2, D2, D2, adjust="b")
    world.clock += dt.timedelta(minutes=3)
    rc, report = world.run(FIRST, start=D2, tag="BJ-DUPLICATE")
    assert rc == 0 and report["protected_missing"] == "1" and report["reserved"] == "1"
    runs, rows = _facts(world)
    assert len(runs) == 2 and runs[0][0] == "failed"
    assert rows == [(FIRST, D2, "hfq", Decimal(312))] and world.calls == [request, adjusted]


@pytest.fixture
def reviewed_material(tmp_path, monkeypatch):
    """Use the same parsers and gate as production, with isolated reviewed bytes."""
    codes = {FIRST, *(pair["mairui"]["code"] for pair in pairs()[:19])}
    root, manifest, doc = reviewed_volume_files(tmp_path, sorted(codes), D1, lots="3.1200", shares=312)
    monkeypatch.setattr(bj_cli, "REVIEWED_MANIFEST", manifest)
    try:
        yield root, manifest, doc, codes
    finally:
        revoke_reviewed_bj_volume()


def test_reviewed_bytes_open_real_writer_only_for_matched_codes(reviewed_material):
    root, manifest, _, codes = reviewed_material
    assert not market.daily_bar_write_allowed(FIRST)
    proof = confirm_reviewed_bj_volume(root, manifest)
    assert proof.codes == codes and len(proof.codes) == 20
    assert all(market.daily_bar_write_allowed(code) for code in codes)
    assert not market.daily_bar_write_allowed(SECOND)
    assert _bj_write_unconfirmed({"code": FIRST})
    assert not market.daily_bar_write_allowed(FIRST, licence_update=True)


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing_endpoint", "bj_volume_evidence_invalid"),
    ("missing_date", "trade_date_invalid"),
    ("changed_bytes", "bj_volume_evidence_hash_mismatch"),
    ("wrong_units", "bj_offline_volume_mismatch"),
    ("small", "bj_offline_requires_20_distinct_codes"),
])
def test_invalid_reviewed_material_revokes_previous_proof(reviewed_material, problem, reason):
    root, manifest, doc, _ = reviewed_material
    confirm_reviewed_bj_volume(root, manifest)
    assert market.daily_bar_write_allowed(FIRST)
    entry = next(item for item in doc["entries"] if item["code"] == FIRST)
    if problem == "missing_endpoint":
        del entry["endpoint"]
    elif problem == "missing_date":
        del doc["trade_date"]
    elif problem in {"changed_bytes", "wrong_units"}:
        raw = json.dumps([{"t": D1.isoformat(), "v": "3.1201", "sf": 0}]).encode("ascii")
        (root / f"{FIRST}.json").write_bytes(raw)
        if problem == "wrong_units":
            entry["mairui_sha256"] = sha256(raw).hexdigest()
    else:
        doc["entries"].remove(entry)
    manifest.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(RowReject, match=reason):
        confirm_reviewed_bj_volume(root, manifest)
    assert not market.daily_bar_write_allowed(FIRST)

def test_cli_uses_real_evidence_gate_and_common_pool(bj_world_with_real_gate, reviewed_material):
    world = bj_world_with_real_gate
    root, manifest, _, _ = reviewed_material
    with world.engine.begin() as conn:
        _seed_security(conn, SYNTHETIC_SZ, exchange="SZ")
        pool = set(listed_market_gap_codes(conn, D1))
        assert {SYNTHETIC_SH, SYNTHETIC_SZ, FIRST, SECOND} <= pool
        assert UNKNOWN not in pool
    rc, result = world.run(FIRST, end=D1)
    assert rc == 1 and result["stop_reason"] == "bj_write_gate_closed"
    assert not world.calls and _facts(world) == ([], [])
    rc, result = world.run(FIRST, end=D1, evidence=root, apply=False)
    assert rc == 0 and result["bj_write_gate"] == "closed"
    assert not world.calls
    original = manifest.read_bytes()
    invalid = json.loads(original)
    del invalid["entries"][0]["endpoint"]
    manifest.write_text(json.dumps(invalid), encoding="utf-8")
    rc, result = world.run(FIRST, end=D1, evidence=root)
    assert rc == 1 and result["stop_reason"] == "bj_volume_evidence_invalid"
    assert not world.calls and _facts(world) == ([], [])
    manifest.write_bytes(original)
    requests = [_reply(world, FIRST, D1, D1, D1, adjust=adjust) for adjust in ("n", "b")]
    rc, result = world.run(FIRST, end=D1, evidence=root)
    assert rc == 0 and result["settled"] == result["inserted"] == "2"
    assert world.calls == requests
    runs, rows = _facts(world)
    assert len(rows) == len(runs) == 2
    assert all(row.code == FIRST and row.volume == 312 for row in rows)
    with world.engine.connect() as conn:
        assert set(conn.scalars(select(daily_bars.c.source))) == {"mairui"}
    for _, statistics in runs:
        audit = statistics["unit_evidence"]
        assert audit["trade_date"] == D1.isoformat()
        assert audit["manifest_sha256"] == sha256(manifest.read_bytes()).hexdigest()
        assert audit["tdx_sha256"] == sha256((root / audit["tdx_file"]).read_bytes()).hexdigest()
        assert audit["mairui_sha256"] == sha256((root / audit["mairui_file"]).read_bytes()).hexdigest()
    assert not market.daily_bar_write_allowed(FIRST)
