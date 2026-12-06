"""Synthetic public responses and isolated PG; no supplier or exchange calls."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal

import pytest
import redis
from app.aggregates.market_overview import _stock_rows
from app.cli.bj_listed_prices import PricePlan
from app.config import Settings
from app.db.tables.market import (
    daily_bars,
    master_runs,
    master_snapshots,
    securities,
    security_listing_status_history,
    security_name_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.master import daily_delivery
from app.master import sources as src
from app.master.sync import BEIJING
from app.reports.market_close import _pool
from app.workers import jobs
from sqlalchemy import insert, select

from tests.backend.unit.test_daily_bars_consumer_c2 import GRANT
from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_master_sources_offline_s2 import xlsx

DAY = dt.date(2026, 11, 5)
OBS = DAY + dt.timedelta(days=1)
RECENT = "920991.BJ"
NEEQ = "920992.BJ"
REMOVED = "609997.SH"
SSE_STATS = "COMMON_SSE_SJ_GPSJ_GPSJZM_TJSJ_L"
SZ_STATS = f"{src.SZSE_REPORT}/data?SHOWTYPE=JSON&CATALOGID=1803_sczm&TABKEY=tab1"
BJ_STATS = "https://www.bse.cn/marketStatController/dailyReport.do"


def at(day, hour, minute=0):
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


def part(url, payload, *, jsonp=False):
    raw = json.dumps(payload, ensure_ascii=False).encode()
    return src.Part(url, b"callback(" + raw + b");" if jsonp else raw)


def deliver(root, source, day, observed, parts, proof=()):
    def encode(p):
        return {
            "url": p.url, "b64": base64.b64encode(p.body).decode(),
            "sha256": hashlib.sha256(p.body).hexdigest(),
        }

    target = root / "official-inbox" / day.isoformat() / f"{source}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({
        "format": "aia-exchange-roster/1", "source": source, "trade_date": day.isoformat(),
        "received_at": observed.isoformat(), "parts": [encode(p) for p in parts],
        "proof": [encode(p) for p in proof],
    }))
    return target


def bj(day, codes):
    pages = []
    for i, (code, listed) in enumerate(codes):
        pages.append(part(src.bse_page_url(i), [{
            "content": [{"xxzqdm": code.split(".")[0], "xxzqjc": "虚构北样", "fxssrq": str(listed)}],
            "size": 1, "number": i, "numberOfElements": 1, "totalPages": len(codes),
            "totalElements": len(codes),
        }], jsonp=True))
    return pages, [part(f"{BJ_STATS}#HQJSRQ={day:%Y%m%d}", [{
        "xxzrlx": "2", "rq": day.strftime("%Y%m%d"), "gpgsjs": len(codes), "drxzjs": 0,
    }], jsonp=True)]


def sse_segment(url, rows):
    return part(url, {
        "sqlId": "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L",
        "pageHelp": {"pageNo": 1, "pageCount": 1, "total": len(rows)}, "result": rows,
    })


def sh(day):
    segment = sse_segment(src.sse_list_url("1"), [{
        "STOCK_TYPE": "1", "A_STOCK_CODE": "609996", "SEC_NAME_CN": "虚构沪样",
        "LIST_DATE": str(DAY),
    }])
    totals = part(f"{src.SSE_QUERY}?sqlId={SSE_STATS}&PRODUCT_NAME=股票,主板,科创板&TRADE_DATE={day:%Y%m%d}", {
        "sqlId": SSE_STATS, "result": [
            {"PRODUCT_NAME": title, "SECURITY_NUM": n, "TRADE_DATE": day.strftime("%Y%m%d")}
            for title, n in (("股票", 1), ("主板", 1), ("科创板", 0))
        ],
    })
    return [segment, sse_segment(src.sse_list_url("8"), [])], [
        totals, sse_segment(src.sse_list_url("2"), []),
    ]


def sz(day):
    raw = [
        src.Part(src.szse_url("1110", "tab1"), xlsx([
            ["板块", "A股代码", "A股简称", "A股上市日期"],
            ["主板", "009991", "虚构深样", str(DAY)], ["创业板", "309991", "虚构创业", str(DAY)],
        ])),
        src.Part(src.szse_url("1110", "tab3"), xlsx([])),
    ]
    proof = [part(f"{SZ_STATS}&txtQueryDate={day}", [
        {"metadata": {"catalogid": "1803_sczm", "tabkey": "tab2", "subname": ""}, "data": []},
        {"metadata": {"catalogid": "1803_sczm", "tabkey": "tab1", "subname": str(day)},
         "data": [{"lbmc": "主板A股", "zqsl": "1"}, {"lbmc": "创业板A股", "zqsl": "1"}],
         "error": None},
    ])]
    return raw, proof


@pytest.fixture
def world(c2_world, tmp_path, monkeypatch):  # noqa: F811
    engine = c2_world.engine
    with engine.begin() as c:
        c.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS btree_gist")
        for table in (
            securities, master_snapshots, master_runs, security_listing_status_history,
            security_name_history, security_risk_flag_history,
        ):
            table.create(c)
        c.execute(insert(trading_calendar).values(date=OBS, is_open=True))
    settings = Settings(_env_file=None, master_snapshot_path=tmp_path)
    monkeypatch.setattr(jobs, "_engine", lambda _: engine)
    monkeypatch.setattr(jobs, "_now", lambda: at(OBS, 7, 40))
    return engine, settings


def test_late_official_listing_and_immutable_receipt(world, tmp_path):
    engine, settings = world
    # OBS is the date of the exchange statistics. The second listing is NEEQ-era evidence.
    codes = [(RECENT, DAY), (NEEQ, dt.date(2020, 1, 1))]
    pages, proof = bj(OBS, codes)
    # Emulate receipt on the following calendar day, before a later trading session.
    seen = at(OBS + dt.timedelta(days=1), 7)
    deliver(tmp_path, "bse_list", OBS, seen, pages, proof)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(jobs, "_now", lambda: at(OBS + dt.timedelta(days=1), 7, 30))
        run = jobs.sync_exchange_lists_task(settings, trigger="beat_0730")
    with engine.connect() as c:
        stored = c.execute(select(master_snapshots)).one()
        assert stored.fetched_at == seen and stored.trade_date == OBS
        assert c.execute(select(securities.c.master_as_of).where(securities.c.code == RECENT)).scalar_one() == seen
        rows = c.execute(select(
            security_listing_status_history.c.code, security_listing_status_history.c.valid_from
        )).all()
        assert dict(rows) == {RECENT: DAY, NEEQ: OBS}
        assert c.execute(select(securities.c.list_date_basis).where(securities.c.code == NEEQ)).scalar_one() == "neeq_select"
        assert {r.code for r in _stock_rows(c, DAY)} == {RECENT}
        assert not _stock_rows(c, DAY - dt.timedelta(days=1))
        plan = PricePlan.listed(c, OBS, GRANT, "synthetic-roster")
        assert set(plan.codes) == {RECENT, NEEQ}
        first_stats = c.execute(select(master_runs.c.stats).where(master_runs.c.id == run.run_id)).scalar_one()
        assert not first_stats["sources"]["bse_list"]["repeat"]

    with engine.begin() as c:
        # Isolated synthetic row represents an already received formal close.
        c.execute(insert(daily_bars).values(
            code=RECENT, trade_date=OBS, adj_type="none", source="mairui",
            source_licence_id=GRANT.licence_id, fetched_at=at(OBS, 17, 30),
            open=Decimal(10), high=Decimal(10), low=Decimal(10), close=Decimal(10),
            is_suspended=False,
        ))
    again = seen + dt.timedelta(minutes=5)
    deliver(tmp_path, "bse_list", OBS, again, pages, proof)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(jobs, "_now", lambda: at(OBS + dt.timedelta(days=1), 7, 40))
        repeat = jobs.sync_exchange_lists_task(settings, trade_date=str(OBS))
    with engine.connect() as c:
        assert c.execute(select(master_snapshots)).one() == stored
        stats = c.execute(select(master_runs.c.stats).where(master_runs.c.id == repeat.run_id)).scalar_one()
        item = stats["sources"]["bse_list"]
        assert item["repeat"] and dt.datetime.fromisoformat(item["observed_at"]) == again
        assert dt.datetime.fromisoformat(item["first_received_at"]) == seen
        assert c.execute(select(securities.c.master_as_of).where(securities.c.code == RECENT)).scalar_one() == seen
        assert [p.code for p in plan.remaining(c, GRANT, again)] == [NEEQ]


def test_worker_consumes_three_markets_and_beat_needs_no_volume(world, tmp_path, redis_url, monkeypatch):
    engine, worker = world
    beat = Settings(_env_file=None, master_snapshot_path=tmp_path / "unmounted")
    assert not beat.master_snapshot_path.exists()
    for source, (parts, proof) in (
        ("sse_list", sh(OBS)), ("szse_list", sz(OBS)), ("bse_list", bj(OBS, [(RECENT, OBS)])),
    ):
        deliver(tmp_path, source, OBS, at(OBS, 18, 1), parts, proof)
    c = redis.Redis.from_url(redis_url)
    prefix = "synthetic-roster:" + uuid.uuid4().hex
    for key in ("QUEUE_KEY", "DELAYED_KEY", "SLOT_PREFIX", "LOCK_PREFIX"):
        monkeypatch.setattr(jobs, key, prefix + ":" + key)
    monkeypatch.setattr(daily_delivery, "read_grant", lambda: None)
    monkeypatch.setattr(jobs, "_now", lambda: at(OBS, 18, 2))
    monkeypatch.setattr(jobs, "RECONCILE_VENDOR", "master.synthetic-forbidden-reconcile")
    def forbidden(*_, **__):
        pytest.fail("roster must not enqueue vendor reconciliation")
    monkeypatch.setitem(jobs.TASKS, jobs.RECONCILE_VENDOR, forbidden)
    try:
        assert jobs.SYNC_LISTS in jobs.beat_slots(beat, client=c, now=at(OBS, 18, 2))
        queued = json.loads(c.lindex(jobs.QUEUE_KEY, 0))
        assert queued["args"] == {"trigger": "beat_1800", "trade_date": str(OBS)}
        assert jobs.beat_slots(beat, client=c, now=at(OBS, 18, 3)) == []
        assert jobs.worker_tick(worker, client=c) == [(jobs.SYNC_LISTS, "failed")]
        assert c.llen(jobs.QUEUE_KEY) == 0
        assert c.zcard(jobs.DELAYED_KEY) == 1  # Three rosters committed; two delist lists are absent.
    finally:
        keys = list(c.scan_iter(match=prefix + "*"))
        if keys:
            c.delete(*keys)
        c.close()
    with engine.connect() as conn:
        assert set(conn.execute(select(securities.c.exchange)).scalars()) == {"SH", "SZ", "BJ"}
        assert _pool(conn, OBS, at(OBS, 17, 30))[0] == {}
        assert {r.code for r in _stock_rows(conn, OBS)} == {"609996.SH", "009991.SZ", "309991.SZ", RECENT}


def test_exchange_roster_keeps_configured_slots(world):
    _, settings = world
    business = settings.business
    securities_cfg = business.securities
    master = securities_cfg.master.model_copy(update={"fetch_times": ("18:35", "08:10")})
    custom = settings.model_copy(update={
        "business": business.model_copy(update={
            "securities": securities_cfg.model_copy(update={"master": master}),
        }),
    })
    following = OBS + dt.timedelta(days=1)

    def roster_slots(now):
        return [(task, slot, args) for task, slot, args in jobs.slot_jobs(custom, now)
                if task == jobs.SYNC_LISTS]

    assert not roster_slots(at(OBS, 18, 2))
    assert roster_slots(at(OBS, 18, 35)) == [
        (jobs.SYNC_LISTS, f"{OBS:%Y%m%d}:1835", {"trigger": "beat_1800", "trade_date": str(OBS)}),
    ]
    assert not roster_slots(at(following, 7, 30))
    assert roster_slots(at(following, 8, 10)) == [
        (jobs.SYNC_LISTS, f"{following:%Y%m%d}:0810", {"trigger": "beat_0730", "trade_date": str(OBS)}),
    ]


def test_bad_market_isolated_and_dated_delisting_is_effective(world, tmp_path, monkeypatch):
    engine, settings = world
    with engine.begin() as c:
        c.execute(insert(securities).values(
            code=REMOVED, name="虚构摘牌", exchange="SH", type="stock",
            listing_status="listed", list_date=DAY - dt.timedelta(days=7), last_seen_on=DAY,
        ))
        c.execute(insert(security_listing_status_history).values(
            code=REMOVED, listing_status="listed", valid_from=DAY - dt.timedelta(days=7),
            reason="exchange_list",
        ))
        c.execute(insert(securities).values(
            code="009992.SZ", name="虚构深旧", exchange="SZ", type="stock",
            listing_status="listed", list_date=DAY, last_seen_on=DAY,
        ))
        c.execute(insert(securities).values(
            code="920993.BJ", name="虚构北旧", exchange="BJ", type="stock",
            listing_status="listed", list_date=DAY, last_seen_on=DAY,
        ))
    parts, proof = bj(OBS, [(RECENT, OBS), (NEEQ, OBS)])
    deliver(tmp_path, "bse_list", OBS, at(OBS, 18), parts[:-1], proof)
    raw, proof = sz(OBS)
    duplicate = json.loads(proof[0].body)
    duplicate.append(duplicate[-1])
    deliver(tmp_path, "szse_list", OBS, at(OBS, 18), raw, [part(proof[0].url, duplicate)])
    good, proof = sh(OBS)
    deliver(tmp_path, "sse_list", OBS, at(OBS, 18), good, proof)
    delist = sse_segment(src.sse_delist_url(), [{
        "STOCK_TYPE": "1", "A_STOCK_CODE": REMOVED.split(".")[0],
        "SEC_NAME_CN": "虚构摘牌", "DELIST_DATE": str(DAY),
    }])
    deliver(tmp_path, "sse_delist", OBS, at(OBS, 18), [delist])
    monkeypatch.setattr(jobs, "_now", lambda: at(OBS, 19))
    run = jobs.sync_exchange_lists_task(settings, trade_date=str(OBS))
    with engine.connect() as c:
        stats = c.execute(select(master_runs.c.stats).where(master_runs.c.id == run.run_id)).scalar_one()
        assert stats["sources"]["bse_list"]["reason"] == "official_roster_unverified"
        assert stats["sources"]["szse_list"]["reason"] == "official_roster_unverified"
        assert stats["sources"]["sse_list"]["status"] == "ok"
        periods = c.execute(select(
            security_listing_status_history.c.listing_status,
            security_listing_status_history.c.valid_from,
            security_listing_status_history.c.valid_until,
        ).where(security_listing_status_history.c.code == REMOVED)).all()
        assert periods == [("listed", DAY - dt.timedelta(days=7), DAY), ("delisted", DAY, None)]
        unchanged = c.execute(select(securities.c.listing_status, securities.c.last_seen_on).where(
            securities.c.exchange.in_(("SZ", "BJ"))
        )).all()
        assert unchanged == [("listed", DAY), ("listed", DAY)]


@pytest.mark.parametrize("damage", ["foreign_day", "future_listing", "broken_digest", "before_close"])
def test_receipt_requires_native_dates_integrity_and_real_receipt_time(tmp_path, damage):
    from app.master import roster_delivery

    listed = OBS + dt.timedelta(days=1) if damage == "future_listing" else OBS
    parts, proof = bj(OBS, [(RECENT, listed)])
    timestamp = at(OBS, 17) if damage == "before_close" else at(OBS, 18)
    if damage == "foreign_day":
        _parts, bad_proof = bj(DAY, [(RECENT, DAY)])
        proof = [src.Part(proof[0].url, bad_proof[0].body)]
    path = deliver(tmp_path, "bse_list", OBS, timestamp, parts, proof)
    if damage == "broken_digest":
        doc = json.loads(path.read_bytes())
        doc["parts"][0]["sha256"] = "0" * 64
        path.write_text(json.dumps(doc))
    observation = roster_delivery.fetcher(tmp_path, OBS, at(OBS, 19))("bse_list")
    assert observation.parts is None and observation.error == "official_roster_unverified"
