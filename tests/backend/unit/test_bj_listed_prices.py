import datetime as dt
import json
import uuid
from types import SimpleNamespace

import pytest
from app.aggregates.market_overview import _bj_price_counts
from app.cli import daily_bars_bj as bj
from app.config import Settings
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
    security_code_history,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, egress, egress_limiter, runtime
from app.ingest.core import IngestCore
from app.ingest.egress import mairui_get as protected_get
from app.marketdata.bars_read import BarsQuery
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from sqlalchemy import func, insert, select, update

from tests.backend.unit.test_daily_bars_consumer_c2 import DAY, GRANT, NOW
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401

CODE = "920001.BJ"
NATIVE_BACKFILL_LIMIT = fetcher.DAILY_BARS_BACKFILL_BATCH_LIMIT
RAW = b'[ { "t" : "2026-11-12", "o":8.00, "h":8.0, "l":8, "c":8.000, "pc":8, "v":1, "a":8, "sf":0 } ]\n'


def _setup(world, tmp_path, monkeypatch, redis_url):
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        for table in (
            securities,
            master_snapshots,
            security_code_history,
            security_listing_status_history,
            raw_payloads,
            user_data_licences,
            data_licence_events,
            mairui_egress_limits,
        ):
            table.create(conn)
        conn.execute(
            insert(user_data_licences).values(
                id=GRANT.licence_id,
                user_id=GRANT.user_id,
                seal_key_version=1,
                ciphertext=b"\x00",
                licence_hmac=b"\x00",
                status="active",
                tier="diamond",
            )
        )
        conn.execute(
            insert(securities).values(
                code=CODE,
                type="stock",
                name="synthetic",
                exchange="BJ",
                listing_status="listed",
                list_date=DAY,
            )
        )

    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: GRANT)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "synthetic-placeholder")
    settings = Settings(
        _env_file=None,
        daily_bars_source="mairui",
        redis_url=redis_url,
        ingest_paused_key="ingest:paused:synthetic-bj",
    )
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(
        runtime,
        "get_ingest_core",
        lambda: IngestCore(cfg=settings.business.ingest.licences, engine=world.engine),
    )
    monkeypatch.setattr(egress_limiter, "_clock", lambda _: NOW)
    stops = bj.StopPaths(*(tmp_path / name for name in ("STOP", "SHARED", "BJ", "D1")))
    return settings, stops


@pytest.fixture
def listed(c2_world, tmp_path, monkeypatch, capsys, redis_url):
    world = c2_world
    cfg, stops = _setup(world, tmp_path, monkeypatch, redis_url)
    folder = tmp_path / "listed"
    second = "920002.BJ"
    with world.engine.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE app.user_data_licence_status ADD COLUMN tier text DEFAULT 'diamond', ADD COLUMN per_minute_limit_override integer"
        )
        conn.execute(
            insert(securities).values(
                code=second,
                type="stock",
                name="synthetic",
                exchange="BJ",
                listing_status="listed",
                list_date=DAY,
            )
        )
    calls = []
    current = [NOW]
    monkeypatch.setattr(egress_limiter, "_clock", lambda _: current[0])

    def wire(path, secret, query, decimal, *, at_wire, on_response, on_raw_response):
        at_wire()
        calls.append(path)
        body = json.loads(RAW)
        on_raw_response(RAW)
        on_response(body)
        return 200, body

    monkeypatch.setattr(egress, "_https_get", wire)
    monkeypatch.setattr(
        egress, "mairui_get", lambda **kw: protected_get(**kw, transport=wire)
    )

    def run(phase, digest=None, *extra):
        current[0] += dt.timedelta(seconds=65)
        argv = [
            "--start",
            DAY.isoformat(),
            "--end",
            DAY.isoformat(),
            "--capture-only",
            str(folder),
            "--tag",
            "BJ-LISTED",
            "--max-calls",
            "2",
            "--listed-prices",
            phase,
        ]
        if digest is not None:
            argv.extend(["--plan-digest", digest])
        rc = bj.main(
            [*argv, *extra],
            settings=cfg,
            engine=world.engine,
            clock=lambda: current[0],
            stops=stops,
        )
        out = dict(
            line.split("=", 1)
            for line in capsys.readouterr().out.splitlines()
            if "=" in line
        )
        return rc, out

    rc, info = run("preview")
    assert rc == 0 and info["listed_bj"] == "2" and not folder.exists()
    return SimpleNamespace(
        w=world,
        engine=world.engine,
        run=run,
        calls=calls,
        current=current,
        digest=info["plan_digest"],
        folder=folder,
        stops=stops,
        second=second,
    )


def test_listed_prices_pilot_receipt_then_resume(listed):
    s = listed
    assert s.run("continue", s.digest)[0] == 1 and s.calls == []
    assert s.run("pilot", "1" * 64)[0] == 1 and s.calls == []
    assert s.run("pilot", s.digest)[1]["pilot_readback"] == "verified"
    assert s.run("pilot", s.digest)[1]["reserved"] == "0"
    s.stops.stop.touch()
    assert s.run("continue", s.digest)[1]["stop_reason"] == "halt_present"
    s.stops.stop.unlink()
    assert s.run("continue", s.digest)[1]["inserted"] == "1"
    assert s.run("continue", s.digest)[1]["reserved"] == "0"
    assert s.calls == [fetcher.bj_history_path(CODE), fetcher.bj_history_path(s.second)]
    with s.engine.connect() as conn:
        rows = conn.scalars(select(pipeline_runs.c.stats)).all()
        assert len(rows) == 2 and {row["listed_price_plan"] for row in rows} == {
            s.digest
        }
        assert all(
            row["call_cap"] == {"tag": "BJ-LISTED", "max_calls": 2} for row in rows
        )
        assert _bj_price_counts(conn, GRANT.licence_id, DAY, s.current[0]) == (2, 0)
    for code in (CODE, s.second):
        body = OwnedDailyBarsReader(s.engine).read(
            GRANT.user_id, code, BarsQuery("d", "none", DAY, DAY, None, 1)
        )
        assert len(body["items"]) == 1 and body["items"][0]["close"] == "8.0000"


def test_listed_prices_missing_or_altered_pilot_holds(listed):
    s = listed
    assert s.run("pilot", s.digest)[0] == 0
    capture = next(s.folder.glob("*.bytes"))
    original = capture.read_bytes()
    capture.write_bytes(original + b" ")
    assert (
        s.run("continue", s.digest)[1]["stop_reason"] == "price_plan_pilot_not_verified"
    )
    capture.write_bytes(original)
    with s.engine.begin() as conn:
        conn.execute(update(daily_bars).values(close=7))
    assert (
        s.run("continue", s.digest)[1]["stop_reason"] == "price_plan_pilot_not_visible"
    )
    with s.engine.begin() as conn:
        conn.execute(update(pipeline_runs).values(status="running", finished_at=None))
    assert s.run("pilot", s.digest)[0] == 1
    assert s.run("continue", s.digest)[0] == 1
    assert len(s.calls) == 1


def test_listed_prices_recheck_grant_before_transport(listed, monkeypatch):
    s = listed
    original = egress_limiter.mark_wire

    def revoke(*args, **kwargs):
        original(*args, **kwargs)
        monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: None)

    monkeypatch.setattr(egress_limiter, "mark_wire", revoke)
    rc, out = s.run("pilot", s.digest)
    assert rc == 1 and out["reserved"] == "0" and s.calls == []
    with s.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(pipeline_runs)) == 0


def test_355_listed_plan_preview_with_legacy_capture_cap(listed, monkeypatch):
    monkeypatch.setattr(
        fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", NATIVE_BACKFILL_LIMIT
    )
    with listed.engine.begin() as conn:
        conn.execute(
            insert(securities),
            [
                dict(
                    code=f"920{i:03d}.BJ",
                    type="stock",
                    name="synthetic",
                    exchange="BJ",
                    listing_status="listed",
                    list_date=DAY,
                )
                for i in range(3, 356)
            ],
        )
    rc, result = listed.run("preview", None, "--max-calls", "355")
    assert rc == 0, result
    assert result["listed_bj"] == result["unattempted"] == "355"
    assert result["formal_prices"] == result["protected_without_price"] == "0"
    assert listed.run("preview", None, "--max-calls", "356")[0] == 1
    assert listed.calls == [] and not listed.folder.exists()


def test_independent_pilot_counts_toward_total_and_unknown_stays_protected(listed):
    s = listed
    assert s.run("pilot", s.digest)[1]["pilot_readback"] == "verified"
    with s.engine.begin() as conn:
        record = conn.execute(select(pipeline_runs.c.id, pipeline_runs.c.stats)).one()
        previous = dict(record.stats)
        previous.pop("listed_price_plan")
        previous["call_cap"] = {"tag": "EARLIER-PILOT", "max_calls": 1}
        conn.execute(
            update(pipeline_runs)
            .where(pipeline_runs.c.id == record.id)
            .values(stats=previous)
        )
        bj.bj.reserve(
            conn,
            bj.Page(s.second, "n", (DAY,), DAY),
            {"tag": "SEPARATE-PENDING", "max_calls": 1},
            GRANT.licence_id,
            s.current[0],
        )
    assert s.run("pilot", s.digest)[1]["pilot_readback"] == "verified"
    rc, result = s.run("continue", s.digest)
    assert (
        rc == 0 and result["formal_prices"] == result["protected_without_price"] == "1"
    )
    assert result["unattempted"] == result["reserved"] == "0" and len(s.calls) == 1


def test_window_ends_after_reserve_but_before_transport(listed, monkeypatch):
    until = listed.current[0] + dt.timedelta(minutes=2)
    mark = egress_limiter.mark_wire

    def reach_deadline(*args, **kwargs):
        mark(*args, **kwargs)
        listed.current[0] = until

    monkeypatch.setattr(egress_limiter, "mark_wire", reach_deadline)
    rc, result = listed.run("pilot", listed.digest, "--until", until.isoformat())
    assert rc == 1 and result["stop_reason"] == "price_plan_window_ended"
    assert result["reserved"] == "0" and not listed.calls
    assert_no_provider_debit(listed.engine)


def assert_no_provider_debit(engine):
    limits = mairui_egress_limits.c
    with engine.connect() as conn:
        charges = conn.execute(
            select(limits.http_attempts, limits.quota_units).where(
                limits.scope == "provider"
            )
        ).one()
    assert tuple(charges) == (0, 0)


@pytest.mark.parametrize("revoke", [False, True])
def test_grant_and_deadline_after_final_database_check(listed, monkeypatch, revoke):
    until = listed.current[0] + dt.timedelta(minutes=3)
    original = bj._authorized
    mark = egress_limiter.mark_wire

    def change_after_database_check(*args):
        result = original(*args)
        if revoke:
            monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda **_: None)
        else:
            listed.current[0] = until
        return result

    def arm(*args):
        mark(*args)
        monkeypatch.setattr(bj, "_authorized", change_after_database_check)

    monkeypatch.setattr(egress_limiter, "mark_wire", arm)
    rc, result = listed.run("pilot", listed.digest, "--until", until.isoformat())
    assert rc == 1
    assert result["stop_reason"] == (
        "data_licence_unavailable" if revoke else "price_plan_window_ended"
    )
    assert result["reserved"] == "0" and not listed.calls
    assert_no_provider_debit(listed.engine)

@pytest.fixture
def history(listed, monkeypatch, capsys):
    s = listed
    today = DAY
    first = today - dt.timedelta(days=2)
    middle = today - dt.timedelta(days=1)
    with s.engine.begin() as conn:
        conn.execute(insert(trading_calendar), [{"date": d, "is_open": True} for d in (first, middle)])
        conn.execute(update(securities).where(securities.c.code == CODE).values(list_date=first))
        conn.execute(update(securities).where(securities.c.code == s.second).values(
            list_date=today + dt.timedelta(days=1)))
    calls = []
    configured = {"mode": "full"}

    def wire(path, secret, query, decimal, *, at_wire, on_response, on_raw_response):
        at_wire()
        if "occupy" in configured:
            configured["occupy"]()
        calls.append((path, query))
        start, end = (dt.datetime.strptime(v.split("=")[1], "%Y%m%d").date()
                      for v in query[1:].split("&"))
        days = [d for d in (first, middle, today) if start <= d <= end]
        mode = configured["mode"]
        if mode == "short":
            days = days[:1]
        symbol = s.second if path == fetcher.bj_history_path(s.second) else CODE
        rows = [dict(json.loads(RAW)[0], t=d.isoformat(), code=symbol) for d in days]
        if mode == "duplicate":
            rows.append(rows[-1])
        if mode == "wrong_code":
            rows[-1]["code"] = s.second
        if mode == "adjusted":
            rows[-1]["adjust"] = "h"
        if mode == "suspended":
            rows[-1]["sf"] = 1
        if mode == "timeout":
            raise TimeoutError("interrupted after wire")
        on_raw_response(json.dumps(rows).encode())
        on_response(rows)
        return 200, rows
    monkeypatch.setattr(egress, "_https_get", wire)
    monkeypatch.setattr(egress, "mairui_get", lambda **kw: protected_get(**kw, transport=wire))
    def run(phase, digest=None, *, start=middle, end=today, page_days=20):
        s.current[0] += dt.timedelta(seconds=65)
        cfg = egress.get_settings()
        argv = ["--start", str(start), "--end", str(end), "--max-calls", "2",
                "--tag", "BJ-HISTORY", "--history-prices", phase, "--page-days", str(page_days),
                "--capture-only", str(s.folder), "--until", (s.current[0]+dt.timedelta(hours=1)).isoformat()]
        if digest:
            argv.extend(["--plan-digest", digest])
        rc = bj.main(argv, settings=cfg, engine=s.engine, clock=lambda: s.current[0], stops=s.stops)
        out = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines() if "=" in line)
        return rc, out
    return SimpleNamespace(s=s, run=run, calls=calls, mode=configured, first=first, middle=middle)


@pytest.mark.parametrize(("mode", "count"), [("full", 2), ("short", 1), ("suspended", 1)])
def test_history_one_receipt_and_formal_readback(history, mode, count):
    h = history
    h.mode["mode"] = mode
    rc, preview = h.run("preview")
    assert rc == 0 and preview["estimated_calls"] == "1" and preview["unattempted_days"] == "2"
    digest = preview["plan_digest"]
    rc, result = h.run("run", digest)
    assert rc == 0, (result["stop_reason"], h.calls)
    assert result["settled"] == result["reserved"] == "1"
    assert result["inserted"] == str(count)
    assert int(result.get("received_without_price", 0)) == 2 - count
    assert h.calls == [(fetcher.bj_history_path(CODE), fetcher.history_query(h.middle, DAY))]
    assert h.run("run", digest)[1]["reserved"] == "0" and len(h.calls) == 1
    with h.s.engine.connect() as conn:
        stats, received = conn.execute(select(pipeline_runs.c.stats, pipeline_runs.c.finished_at)).one()
        assert stats["price_sessions"] == [str(h.middle), str(DAY)]
        assert stats["reserved"] == stats["settled"] == stats["captured"] == 1
        assert conn.execute(select(raw_payloads.c.fetched_at)).scalar_one() == received
        assert conn.execute(select(mairui_egress_limits.c.http_attempts, mairui_egress_limits.c.quota_units)
                            .where(mairui_egress_limits.c.scope == "provider")).one() == (1, 1)
    reader = OwnedDailyBarsReader(h.s.engine)
    for day in (h.middle, DAY)[:count]:
        body = reader.read(GRANT.user_id, CODE, BarsQuery("d", "none", day, day, None, 1))
        item, = body["items"]
        assert body["data_as_of"] and dt.datetime.fromisoformat(body["data_as_of"]) == received
        assert item["t"] == str(day) and item["is_final"]
        assert [item[k] for k in ("open", "high", "low", "close")] == ["8.0000"] * 4
        assert item["volume"] is None and item["amount"] is None


@pytest.mark.parametrize("mode", ["duplicate", "wrong_code", "adjusted", "timeout"])
def test_history_unsafe_or_unknown_protects_entire_page(history, mode):
    h = history
    h.mode["mode"] = mode
    digest = h.run("preview")[1]["plan_digest"]
    assert h.run("run", digest)[0] == 1
    assert h.run("run", digest)[1]["protected_without_price"] == "2"
    with h.s.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(daily_bars)) == 0
    assert len(h.calls) == 1


@pytest.mark.parametrize("paid", [False, True])
def test_history_existing_attempt_and_stop_split_pages(history, paid):
    h = history
    with h.s.engine.begin() as conn:
        if paid:
            receipt = {"licence": str(GRANT.licence_id), "code": CODE, "adjust": "n",
                       "start": str(h.middle), "end": str(h.middle), "segment_end": str(h.middle),
                       "reserved": 1, "settled": 1, "captured": 1,
                       "call_cap": {"tag": "BJ-OLDER", "max_calls": 1}}
            conn.execute(insert(pipeline_runs).values(kind="daily_batch", step=bj.bj.BJ_HISTORY_STEP,
                         run_date=h.middle, started_at=h.s.current[0], finished_at=h.s.current[0],
                         status="partial", stats=receipt))
        else:
            bj.bj.reserve(conn, bj.Page(CODE, "n", (h.middle,), h.middle),
                          {"tag": "BJ-OLDER", "max_calls": 1}, GRANT.licence_id, h.s.current[0])
    rc, info = h.run("preview", start=h.first)
    assert rc == 0 and info["estimated_calls"] == "2" and info["protected_without_price"] == "1"
    digest = info["plan_digest"]
    h.s.stops.stop.touch()
    assert h.run("run", digest, start=h.first)[1]["stop_reason"] == "halt_present"
    assert h.calls == []
    h.s.stops.stop.unlink()
    rc, result = h.run("run", digest, start=h.first)
    assert rc == 0 and result["settled"] == "1" and result["deferred_reason"], result
    assert h.run("run", digest, start=h.first)[1]["settled"] == "1"
    assert [query for _, query in h.calls] == [fetcher.history_query(d, d) for d in (h.first, DAY)]
    assert h.run("run", digest, start=h.first)[1]["reserved"] == "0"

def test_history_final_gate_and_bound_plan(history, monkeypatch):
    h = history
    digest = h.run("preview")[1]["plan_digest"]
    assert h.run("run", digest, page_days=1)[1]["stop_reason"] == "price_plan_digest_mismatch"
    assert h.run("preview", page_days=21)[1]["stop_reason"] == "history_page_days_out_of_range"
    assert h.calls == []
    mark = egress_limiter.mark_wire
    def newly_unlisted(*args, **kwargs):
        mark(*args, **kwargs)
        with h.s.engine.begin() as conn:
            conn.execute(update(securities).where(securities.c.code == CODE).values(list_date=DAY))
    monkeypatch.setattr(egress_limiter, "mark_wire", newly_unlisted)
    rc, out = h.run("run", digest)
    assert rc == 1 and out["stop_reason"] == "price_plan_changed"
    assert h.calls == [] and out["reserved"] == "0"
    assert_no_provider_debit(h.s.engine)


@pytest.mark.parametrize(("owner", "price", "missing"), [
    ("foreign", 8, 1), ("other_source", 8, 1), ("same", 9, 1), ("same", 8, 0),
])
def test_history_counts_only_matching_owned_formal_prices(history, owner, price, missing):
    h = history
    digest = h.run("preview")[1]["plan_digest"]

    def occupy_key_after_admission():
        with h.s.engine.begin() as conn:
            conn.execute(insert(daily_bars).values(
                code=CODE, trade_date=h.middle, adj_type="none",
                source="tdx_local" if owner == "other_source" else "mairui",
                source_licence_id={"foreign": uuid.UUID(int=999), "same": GRANT.licence_id}.get(owner),
                fetched_at=h.s.current[0] - dt.timedelta(minutes=1), is_suspended=False,
                open=8, low=8, high=max(price, 8), close=price,
            ))

    h.mode["occupy"] = occupy_key_after_admission
    rc, result = h.run("run", digest)
    assert rc == 0 and result["inserted"] == result["settled"] == "1"
    assert int(result.get("received_without_price", 0)) == missing
    assert h.run("run", digest)[1]["reserved"] == "0" and len(h.calls) == 1


@pytest.mark.parametrize("evidence", ["valid", "short", "session_changed", "wrong_licence",
                                     "changed_price", "changed_stamp", "file_changed"])
def test_history_receipt_can_verify_single_day_pilot(history, evidence):
    h = history
    if evidence == "short":
        h.mode["mode"] = "short"
    digest = h.run("preview")[1]["plan_digest"]
    assert h.run("run", digest)[0] == 0
    with h.s.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == h.s.second).values(list_date=DAY))
        receipt = conn.execute(select(pipeline_runs.c.id, pipeline_runs.c.stats)).one()
        stats = dict(receipt.stats)
        if evidence == "session_changed":
            stats["price_sessions"] = [str(DAY)]
        if evidence == "wrong_licence":
            stats["licence"] = str(uuid.UUID(int=999))
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.id == receipt.id).values(stats=stats))
        if evidence == "changed_price":
            conn.execute(update(daily_bars).where(daily_bars.c.trade_date == DAY).values(close=7))
        if evidence == "changed_stamp":
            conn.execute(update(daily_bars).where(daily_bars.c.trade_date == DAY).values(
                fetched_at=h.s.current[0] - dt.timedelta(seconds=1)))
    if evidence == "file_changed":
        next(h.s.folder.glob("*.bytes")).write_bytes(b"[]")
    new_dir = h.s.folder.with_name("single-day-captures")
    args = ("--capture-only", str(new_dir), "--pilot-evidence-dir", str(h.s.folder))
    plan = h.s.run("preview")[1]["plan_digest"]
    pilot, result = h.s.run("pilot", plan, *args)
    if evidence != "valid":
        assert pilot == 1 and h.s.run("continue", plan, *args)[0] == 1
        assert len(h.calls) == 1
    else:
        assert pilot == 0 and result["pilot_readback"] == "verified"
        assert h.s.run("continue", plan, *args)[1]["inserted"] == "1"
        assert [path for path, _ in h.calls] == [
            fetcher.bj_history_path(CODE), fetcher.bj_history_path(h.s.second)]
