"""Authenticated natural BJ close using real Beat/worker, PG, Redis and a fake raw wire."""

import datetime as dt
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.cli import daily_bars_bj as cli
from app.db.tables.market import (
    daily_bar_final_evidence,
    daily_bars,
    securities,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.ingest import bj_market_close as close
from app.ingest import daily_bars as fetcher
from app.ingest import daily_market_close, egress, egress_limiter, runtime
from app.ingest.egress import mairui_get as shared_get
from app.marketdata.bars_read import BarsQuery
from app.marketdata.owned_daily_read import OwnedDailyBarsReader
from app.workers import jobs
from sqlalchemy import delete, insert, select, update

from tests.backend.unit.test_daily_bars_gapfill import CODES, OWNER, world  # noqa: F401
from tests.backend.unit.test_daily_market_close_pg import market_close, queue_daily  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CODES_BJ = ("920001.BJ", "920002.BJ")


@pytest.fixture
def close_day(market_close, monkeypatch):  # noqa: F811
    w = market_close
    ordinary = egress.mairui_get
    w.bj_wires = []
    with w.engine.begin() as c:
        c.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "name": "synthetic",
                    "exchange": "BJ",
                    "board": "main",
                    "type": "stock",
                    "listing_status": "listed",
                    "list_date": w.day,
                }
                for code in CODES_BJ
            ],
        )

    def wire(path, secret, query, decimal, *, at_wire, on_response, on_raw_response):
        at_wire()
        if hasattr(w, "wire_wait"):
            w.wire_wait()
        w.bj_wires.append(path)
        body = [
            {
                "t": str(w.day),
                "o": 8,
                "h": 9,
                "l": 7,
                "c": 8,
                "pc": 8,
                "sf": 0,
                "v": 1,
                "a": 8,
            }
        ]
        on_raw_response(json.dumps(body).encode())
        on_response(body)
        return 200, body

    monkeypatch.setattr(egress, "_https_get", wire)
    monkeypatch.setattr(
        egress,
        "mairui_get",
        lambda **kw: (
            shared_get(**kw, transport=wire)
            if kw["path"].startswith("/bj/")
            else ordinary(**kw)
        ),
    )
    monkeypatch.setattr(egress, "get_settings", lambda: w.settings)
    monkeypatch.setattr(egress_limiter, "_clock", lambda _: w.stamp)
    monkeypatch.setattr(close, "CAPTURE_ROOT", w.root)
    return w


def price_status(w):
    with w.engine.connect() as c:
        return c.execute(
            select(
                pipeline_runs.c.status, pipeline_runs.c.error, pipeline_runs.c.stats
            ).where(pipeline_runs.c.step == close.STEP)
        ).one_or_none()


def test_beat_personal_then_bj_first_and_remaining(close_day):
    w = close_day
    queue_daily(w)
    assert not jobs.beat_slots(w.settings, w.client, w.stamp)
    w.heartbeat()
    assert [path for path, _ in w.calls] == [fetcher.history_path(CODES[0])]
    assert not w.bj_wires and price_status(w) is None
    w.stamp = w.stamp.replace(hour=17, minute=45)
    w.heartbeat()
    assert w.bj_wires == [fetcher.bj_history_path(CODES_BJ[0])], price_status(w)
    assert price_status(w).stats["cursor"] == 1
    for _ in range(8):
        w.stamp += dt.timedelta(seconds=65)
        w.heartbeat()
    assert w.bj_wires == [fetcher.bj_history_path(code) for code in CODES_BJ], (
        price_status(w)
    )
    result = price_status(w)
    assert result.status == "ok" and result.stats["priced"] == 2
    for code in CODES_BJ:
        data = OwnedDailyBarsReader(w.engine).read(
            OWNER, code, BarsQuery("d", "none", w.day, w.day, None, 1)
        )
        assert len(data["items"]) == 1
        (item,) = data["items"]
        assert item["is_final"] and item["close"] == "8.0000"
    with w.engine.connect() as c:
        assert (
            c.execute(
                select(daily_bars.c.volume, daily_bars.c.amount).where(
                    daily_bars.c.code.in_(CODES_BJ)
                )
            ).all()
            == [(None, None)] * 2
        )


@pytest.mark.parametrize("block", ["closed", "uncovered", "unknown_listing", "revoked"])
def test_no_bj_wire_when_unconfirmed(close_day, block):
    w = close_day
    queue_daily(w)
    w.heartbeat()
    with w.engine.begin() as c:
        if block == "closed":
            c.execute(
                update(trading_calendar)
                .where(trading_calendar.c.date == w.day)
                .values(is_open=False)
            )
        elif block == "uncovered":
            c.execute(delete(trading_calendar).where(trading_calendar.c.date == w.day))
        elif block == "unknown_listing":
            c.execute(
                update(securities)
                .where(securities.c.code == CODES_BJ[0])
                .values(list_date=None)
            )
        else:
            w.active = None
    w.stamp = w.stamp.replace(hour=17, minute=45)
    w.heartbeat()
    assert not w.bj_wires and price_status(w) is None


def test_manual_capture_recovered_without_resend(close_day, capsys):
    w = close_day
    queue_daily(w)
    w.heartbeat()
    w.stamp = w.stamp.replace(hour=17, minute=45)
    folder = w.root / f"bj-price-{w.day:%Y%m%d}"
    # A manual capture-only pilot settled first, leaving the formal projection absent.
    args = [
        "--start",
        str(w.day),
        "--end",
        str(w.day),
        "--codes",
        CODES_BJ[0],
        "--max-calls",
        "1",
        "--tag",
        "MANUAL-BJ",
        "--capture-only",
        str(folder),
    ]
    assert (
        cli.main(args, settings=w.settings, engine=w.engine, clock=lambda: w.stamp) == 0
    )
    assert "captured=1" in capsys.readouterr().out
    for _ in range(10):
        w.stamp += dt.timedelta(seconds=65)
        w.heartbeat()
    assert w.bj_wires == [fetcher.bj_history_path(code) for code in CODES_BJ], (
        price_status(w)
    )
    assert price_status(w).stats["priced"] == 2


def test_manual_same_ticket_during_natural_wire(close_day):
    w = close_day
    queue_daily(w)
    w.heartbeat()
    w.stamp = w.stamp.replace(hour=17, minute=45)
    on_wire, release = threading.Event(), threading.Event()

    def pause():
        on_wire.set()
        assert release.wait(15)

    w.wire_wait = pause
    folder = w.root / f"bj-price-{w.day:%Y%m%d}"
    args = [
        "--start",
        str(w.day),
        "--end",
        str(w.day),
        "--codes",
        CODES_BJ[0],
        "--max-calls",
        "1",
        "--tag",
        "MANUAL-OVERLAP",
        "--capture-only",
        str(folder),
        "--price-only",
    ]
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(w.heartbeat)
        try:
            assert on_wire.wait(15)
            assert (
                cli.main(
                    args, settings=w.settings, engine=w.engine, clock=lambda: w.stamp
                )
                == 0
            )
        finally:
            release.set()
        task.result()
    assert w.bj_wires == [fetcher.bj_history_path(CODES_BJ[0])]
    assert price_status(w).stats["cursor"] == 1


def test_bj_yields_to_pending_regular_close(close_day):
    w = close_day
    queue_daily(w)
    # Keep the ordinary ticket pending, as on an ingest restart after the Beat delivery.
    daily_market_close.advance(
        w.engine, now=w.stamp, stop=w.stop, halt=w.halt, paused=lambda: False
    )
    w.stamp = w.stamp.replace(hour=17, minute=45)
    close.advance(
        w.engine, w.settings, runtime.get_ingest_core(), clock=lambda: w.stamp
    )
    assert price_status(w).error == "higher_priority_pending"
    assert not w.bj_wires and not w.calls
    w.heartbeat()
    assert w.calls[0][0] == fetcher.history_path(CODES[0])
    before = len(w.bj_wires)
    w.stamp = w.stamp.replace(hour=22, minute=45)
    w.heartbeat()
    assert price_status(w).status == "partial"
    assert price_status(w).error == "bj_listed_close_window_ended"
    assert len(w.bj_wires) == before


@pytest.mark.parametrize("installed_limit", [500, 2000])
def test_501_listed_prices_get_two_capped_groups(close_day, monkeypatch, installed_limit):
    w = close_day
    monkeypatch.setattr(fetcher, "DAILY_BARS_BACKFILL_BATCH_LIMIT", installed_limit)
    codes = tuple(f"920{i:03d}.BJ" for i in range(1, 502))
    with w.engine.begin() as conn:
        conn.execute(insert(securities).values(
            name="synthetic", exchange="BJ", board="main", type="stock",
            listing_status="listed", list_date=w.day,
        ), [{"code": code} for code in codes[2:]])
    queue_daily(w)
    w.heartbeat()
    w.stamp = w.stamp.replace(hour=17, minute=45)

    def tick():
        close.advance(w.engine, w.settings, runtime.get_ingest_core(), clock=lambda: w.stamp)
        w.stamp += dt.timedelta(seconds=65)

    tick()
    first = price_status(w)
    assert first is not None and first.stats["pool_size"] == 501
    assert w.bj_wires == [fetcher.bj_history_path(codes[0])]
    with w.engine.begin() as conn:
        first_cap = conn.scalar(select(pipeline_runs.c.stats["call_cap"]).where(
            pipeline_runs.c.step == close.BJ_HISTORY_STEP))
        assert first_cap["max_calls"] == 500
        # Model a restart immediately before stock 500 with the intervening prices already present.
        sample = dict(conn.execute(select(daily_bars).where(daily_bars.c.code == codes[0])).mappings().one())
        conn.execute(insert(daily_bars), [{**sample, "code":code} for code in codes[1:499]])
        conn.execute(update(pipeline_runs).where(pipeline_runs.c.step == close.STEP).values(
            stats={**first.stats, "cursor":499}))
    tick()
    assert price_status(w).stats["cursor"] == 500
    tick()
    tick()
    assert w.bj_wires == [fetcher.bj_history_path(code) for code in (codes[0], *codes[499:])]
    assert price_status(w).stats["priced"] == 501 and price_status(w).status == "ok"
    with w.engine.connect() as conn:
        pages = {s["code"]:s["call_cap"] for s in conn.scalars(select(pipeline_runs.c.stats).where(
            pipeline_runs.c.step == close.BJ_HISTORY_STEP))}
        assert pages[codes[499]] == first_cap
        assert pages[codes[500]]["max_calls"] == 1 and pages[codes[500]]["tag"] != first_cap["tag"]


@pytest.mark.parametrize("state", ["preliminary", "suspended", "suspended_first"])
def test_existing_projection_and_next_stock(close_day, state, monkeypatch):
    w = close_day
    code = CODES_BJ[0] if state == "suspended_first" else CODES_BJ[1]
    suspended = state != "preliminary"
    third = "920003.BJ"
    with w.engine.begin() as c:
        c.execute(insert(securities).values(code=third, name="synthetic", exchange="BJ",
                  board="main", type="stock", listing_status="listed", list_date=w.day))
        received = w.stamp if suspended else w.stamp.replace(hour=16)
        prices = {} if suspended else {"open": 8, "high": 9, "low": 7, "close": 8}
        c.execute(insert(daily_bars).values(code=code, trade_date=w.day, adj_type="none",
                  source="mairui", source_licence_id=w.grant.licence_id, is_suspended=suspended,
                  fetched_at=received, **prices))
    queue_daily(w)
    w.heartbeat()
    w.stamp = w.stamp.replace(hour=17, minute=45)
    for _ in range(5):
        close.advance(w.engine, w.settings, runtime.get_ingest_core(), clock=lambda: w.stamp)
        w.stamp += dt.timedelta(seconds=65)
    row = price_status(w)
    assert row.stats["cursor"] == 3 and row.stats["priced"] == 2
    assert row.stats["suspended"] == int(suspended)
    assert w.bj_wires.count(fetcher.bj_history_path(third)) == 1
    if suspended:
        assert row.status == "ok" and len(w.bj_wires) == 2
        assert fetcher.bj_history_path(code) not in w.bj_wires
    else:
        assert row.status == "partial" and len(set(w.bj_wires)) == len(w.bj_wires) == 3
        assert row.stats["protected_reasons"][code] == "bj_listed_final_projection_missing"
        # The task still records the immutable preliminary projection. Reads
        # may use the separate same-licence evidence only from its receipt.
        e = daily_bar_final_evidence.c
        with w.engine.connect() as conn:
            stamp = conn.execute(select(e.fetched_at).where(
                e.code == code, e.trade_date == w.day, e.source_licence_id == w.grant.licence_id,
            )).scalar_one()
        reader = OwnedDailyBarsReader(w.engine)
        query = BarsQuery("d", "none", w.day, w.day, None, 1)
        for cutoff, expected in ((stamp - dt.timedelta(microseconds=1), False), (stamp, True)):
            monkeypatch.setattr("app.marketdata.owned_daily_read._now", lambda at=cutoff: at)
            assert reader.read(OWNER, code, query)["items"][0]["is_final"] is expected


def test_window_expires_during_downtime_without_new_grant(close_day):
    w = close_day
    queue_daily(w)
    w.heartbeat()
    w.stamp = w.stamp.replace(hour=17, minute=45)
    w.heartbeat()
    assert price_status(w).stats["cursor"] == 1
    w.active = None
    w.stamp = (w.stamp + dt.timedelta(days=1)).replace(hour=8)
    w.heartbeat()
    assert price_status(w).status == "partial"
    assert price_status(w).error == "bj_listed_close_window_ended"
    assert len(w.bj_wires) == 1
