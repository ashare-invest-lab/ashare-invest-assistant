"""Replay the scheduled producer through the unchanged worker consumer."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections import Counter
from types import SimpleNamespace

import pytest
import redis
from app.cli import official_roster_delivery as cli
from app.db.tables.market import (
    master_runs,
    master_snapshots,
    securities,
    trading_calendar,
)
from app.master import daily_delivery, roster_delivery, roster_publish, sources
from app.workers import jobs
from sqlalchemy import insert, select

from tests.backend.unit.test_exchange_roster_1650 import (  # noqa: F401
    OBS,
    RECENT,
    at,
    bj,
    c2_world,
    sh,
    sse_segment,
    sz,
    world,
)
from tests.backend.unit.test_master_sources_offline_s2 import xlsx


class Replay:
    def __init__(self, day=OBS):
        self.stamp = at(day, 18, 1)
        self.calls = []
        self.last_by_url = {}
        raw = {}
        sh_raw, sh_proof = sh(day)
        sz_raw, sz_proof = sz(day)
        bj_raw, bj_proof = bj(day, [(RECENT, day), ("920994.BJ", day)])
        for p in [*sh_raw, *sh_proof, *sz_raw, *sz_proof, *bj_raw, *bj_proof]:
            url = p.url.replace("pageHelp.pageSize=10000", "pageHelp.pageSize=2000")
            if p.url == roster_delivery.sse_stats_url(day):
                url += "&type=inParams"
            raw[url] = p.body
        sh_end = sources.sse_delist_url()
        raw[sh_end.replace("pageHelp.pageSize=10000", "pageHelp.pageSize=2000")] = sse_segment(sh_end, [{
            "STOCK_TYPE": "1", "A_STOCK_CODE": "609997", "SEC_NAME_CN": "虚构沪退",
            "DELIST_DATE": day.isoformat(),
        }]).body
        raw[sources.SOURCES["szse_delist"].url] = xlsx([
            ["证券代码", "证券简称", "上市日期", "终止上市日期"],
            ["009993", "虚构深退", str(day - dt.timedelta(days=10)), str(day)],
        ])
        self.raw = raw

    def now(self):
        return self.stamp

    def factory(self):
        return self.get

    def get(self, url, *, data=None, referer=""):
        key = url
        if url == sources.BSE_LIST_URL:
            page = int(data["page"])
            assert data == sources.bse_list_form(page)
            key = sources.bse_page_url(page)
        elif url == roster_delivery.BJ_STATS:
            assert data == {"HQJSRQ": OBS.strftime("%Y%m%d")}
            key = roster_delivery.bj_stats_url(OBS)
        else:
            assert data is None
        if url.startswith(sources.SSE_QUERY):
            assert referer == sources.SSE_REFERER
        self.stamp += dt.timedelta(seconds=1)
        self.calls.append(key)
        self.last_by_url[key] = self.stamp
        if key not in self.raw:
            raise sources.FetchError("synthetic missing response")
        return self.raw[key]


@pytest.mark.parametrize("slot", ["evening", "morning"])
def test_all_missing_then_worker_retry(world, tmp_path, redis_url, monkeypatch, capsys, slot):  # noqa: F811
    engine, settings = world
    replay = Replay()
    start = at(OBS, 18) if slot == "evening" else at(OBS + dt.timedelta(days=1), 7, 30)
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_now", replay.now)
    monkeypatch.setattr(sources, "official_getter", replay.factory)
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(daily_delivery, "read_grant", lambda: None)
    monkeypatch.setattr(jobs, "_now", replay.now)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: replay.now().timestamp()))
    prefix = "synthetic-producer:" + uuid.uuid4().hex
    for attr in ("QUEUE_KEY", "DELAYED_KEY", "LOCK_PREFIX", "SLOT_PREFIX"):
        monkeypatch.setattr(jobs, attr, f"{prefix}:{attr}")
    beat = settings.model_copy(update={"master_snapshot_path": None})
    try:
        with redis.Redis.from_url(redis_url) as queue:
            replay.stamp = start
            assert jobs.SYNC_LISTS in jobs.beat_slots(beat, client=queue, now=replay.now())
            assert jobs.worker_tick(settings, client=queue) == [(jobs.SYNC_LISTS, "failed")]
            assert queue.zcard(jobs.DELAYED_KEY) == 1
            replay.stamp = start + dt.timedelta(minutes=1)
            assert cli.main(["--confirm-network-fetch"]) == 0
            report = json.loads(capsys.readouterr().out)
            assert report == {
                "trade_date": OBS.isoformat(),
                "sources": dict.fromkeys(roster_delivery.DAILY, "published"),
            }
            stamps = {
                "sse_list": replay.last_by_url[roster_delivery.sse_stats_url(OBS) + "&type=inParams"],
                "sse_delist": replay.last_by_url[sources.sse_delist_url().replace("10000", "2000")],
                "szse_list": replay.last_by_url[roster_delivery.sz_stats_url(OBS)],
                "szse_delist": replay.last_by_url[sources.SOURCES["szse_delist"].url],
                "bse_list": replay.last_by_url[roster_delivery.bj_stats_url(OBS)],
            }
            assert len(replay.calls) == len(set(replay.calls)) == 12
            replay.stamp = start + dt.timedelta(minutes=9)
            assert jobs.SYNC_LISTS not in jobs.beat_slots(beat, client=queue, now=replay.now())
            replay.stamp = start + dt.timedelta(minutes=10)
            assert jobs.SYNC_LISTS in jobs.beat_slots(beat, client=queue, now=replay.now())
            assert jobs.worker_tick(settings, client=queue) == [(jobs.SYNC_LISTS, "ok")]
            assert not queue.llen(jobs.QUEUE_KEY)
    finally:
        with redis.Redis.from_url(redis_url) as queue:
            for key in queue.scan_iter(match=f"{prefix}:*"):
                queue.delete(key)
    with engine.connect() as conn:
        applied = conn.execute(select(master_snapshots)).all()
        assert {s.source: s.fetched_at for s in applied} == stamps
        assert {s.source: s.row_count for s in applied} == {
            "sse_list": 1, "sse_delist": 1, "szse_list": 2, "szse_delist": 1, "bse_list": 2,
        }
        assert Counter(conn.execute(select(securities.c.exchange).where(
            securities.c.listing_status == "listed",
        )).scalars()) == {"SH": 1, "SZ": 2, "BJ": 2}
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("bad", ["missing", "truncated", "foreign_date"])
def test_other_markets_publish_and_retry_keeps_first_receipt(tmp_path, bad, monkeypatch):
    replay = Replay()
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    good_page = replay.raw[sources.bse_page_url(1)]
    stats_url = roster_delivery.bj_stats_url(OBS)
    good_stats = replay.raw[stats_url]
    if bad == "missing":
        del replay.raw[sources.bse_page_url(1)]
    elif bad == "truncated":
        replay.raw[sources.bse_page_url(1)] = good_page[: len(good_page) // 2]
    else:
        replay.raw[stats_url] = good_stats.replace(f"{OBS:%Y%m%d}".encode(), b"20261101")
    result = roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)
    directory = roster_delivery.inbox(tmp_path, OBS)
    originals = {p.name: (p.read_bytes(), p.stat().st_ino) for p in directory.glob("*.json")}
    assert len(originals) == 4 and "bse_list.json" not in originals
    assert result["bse_list"] == ("fetch_failed:FetchError" if bad == "missing" else "unverified")
    assert list(result.values()).count("published") == 4

    replay.raw[sources.bse_page_url(1)] = good_page
    replay.raw[stats_url] = good_stats
    replay.calls.clear()
    replay.stamp = at(OBS + dt.timedelta(days=1), 7, 30)
    result = roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)
    assert result["bse_list"] == "published"
    assert len(replay.calls) == 3
    assert all((directory / n).read_bytes() == old for n, (old, _) in originals.items())
    assert all((directory / n).stat().st_ino == inode for n, (_, inode) in originals.items())
    first = (directory / "bse_list.json").read_bytes()
    replay.calls.clear()
    result = roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)
    assert result == dict.fromkeys(roster_delivery.DAILY, "existing")
    assert not replay.calls
    assert (directory / "bse_list.json").read_bytes() == first


def test_inbox_only_exposes_final_names(tmp_path, monkeypatch):
    replay = Replay()
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    real_replace = roster_publish.os.replace
    touched = []

    def observe(staging, target):
        assert staging.parent == target.parent
        assert staging.stat().st_size > 0
        assert roster_delivery.fetcher(tmp_path, OBS, replay.now())(target.stem).parts is None
        real_replace(staging, target)
        assert roster_delivery.fetcher(tmp_path, OBS, replay.now())(target.stem).parts is not None
        touched.append(target.stem)

    monkeypatch.setattr(roster_publish.os, "replace", observe)
    roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)
    assert touched == list(roster_delivery.DAILY)
    assert not list(tmp_path.rglob("*.tmp"))


def test_schedule_uses_custom_hours_and_authoritative_calendar(world, tmp_path, monkeypatch):  # noqa: F811
    engine, settings = world
    replay = Replay()
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    following = OBS + dt.timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=following, is_open=False))
    business = settings.business
    cfg = business.securities
    master = cfg.master.model_copy(update={"fetch_times": ("18:35", "08:10")})
    custom = settings.model_copy(update={
        "business": business.model_copy(update={"securities": cfg.model_copy(update={"master": master})}),
    })
    for stamp in (at(OBS, 17, 59), at(OBS, 18), at(following, 7, 30), at(following, 18, 35)):
        replay.stamp = stamp
        assert cli.run_scheduled(custom, now=replay.now, get=replay.factory) == (None, {})
        assert not replay.calls
    replay.stamp = at(following, 8, 10)
    day, results = cli.run_scheduled(custom, now=replay.now, get=replay.factory)
    assert day == OBS and results == dict.fromkeys(roster_delivery.DAILY, "published")
    stamp = json.loads((roster_delivery.inbox(tmp_path, OBS) / "bse_list.json").read_bytes())["received_at"]
    assert dt.datetime.fromisoformat(stamp) == replay.now()
    assert not roster_delivery.inbox(tmp_path, following).exists()



def test_existing_unverified_package_is_not_replaced(tmp_path, monkeypatch):
    replay = Replay()
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    directory = roster_delivery.inbox(tmp_path, OBS)
    directory.mkdir(parents=True)
    old = directory / "sse_list.json"
    old.write_bytes(b"synthetic damaged prior delivery")
    results = roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)
    assert results["sse_list"] == "existing_unverified"
    assert list(results.values()).count("published") == 4
    assert old.read_bytes() == b"synthetic damaged prior delivery"
    assert roster_delivery.sse_stats_url(OBS) + "&type=inParams" not in replay.calls


def test_missing_calendar_and_confirmation_do_not_open_transport(world, monkeypatch, capsys):  # noqa: F811
    _, settings = world
    replay = Replay(OBS + dt.timedelta(days=2))
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(cli, "_now", replay.now)
    monkeypatch.setattr(sources, "official_getter", replay.factory)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert cli.main([]) == 4
    assert cli.main(["--confirm-network-fetch"]) == 1
    assert "AppError" in capsys.readouterr().out
    assert not replay.calls


@pytest.mark.parametrize("slot", ["evening", "morning"])
@pytest.mark.parametrize("last_arrives", [True, False], ids=["complete", "exhaust"])
def test_partial_roster_retries_only_missing_sources(
    world, tmp_path, redis_url, monkeypatch, slot, last_arrives,  # noqa: F811
):
    engine, settings = world
    replay = Replay()
    bj_key = sources.bse_page_url(1)
    sh_key = sources.sse_delist_url().replace("10000", "2000")
    sz_key = sources.SOURCES["szse_delist"].url
    bj_page = replay.raw.pop(bj_key)
    sh_document = replay.raw.pop(sh_key)
    monkeypatch.setattr(sources, "_PAGE_PAUSE_S", 0)
    monkeypatch.setattr(daily_delivery, "read_grant", lambda: None)
    monkeypatch.setattr(jobs, "_now", replay.now)
    monkeypatch.setattr(jobs, "time", SimpleNamespace(time=lambda: replay.now().timestamp()))

    def publish(stamp):
        replay.stamp = stamp
        return roster_publish.publish(tmp_path, OBS, now=replay.now, get=replay.factory)

    if slot == "morning":
        sz_document = replay.raw.pop(sz_key)
        assert list(publish(at(OBS, 18, 1)).values()).count("published") == 2
        assert jobs.sync_exchange_lists_task(settings, trade_date=str(OBS)) == 5
        replay.raw[sz_key] = sz_document
        start = at(OBS + dt.timedelta(days=1), 7, 31)
        trigger = "beat_0730"
        initial_sources = {"sse_delist", "szse_delist", "bse_list"}
    else:
        start = at(OBS, 18, 1)
        trigger = "beat_1800"
        initial_sources = set(roster_delivery.DAILY)
    expected_count = 1 if slot == "morning" else 3
    assert list(publish(start - dt.timedelta(seconds=30)).values()).count("published") == expected_count

    calls = []
    real_fetcher = jobs._master_fetcher

    def record_sources(root, day, stamp):
        fetch = real_fetcher(root, day, stamp)

        def read(source):
            calls.append(source)
            assert day == OBS
            return fetch(source)

        return read

    monkeypatch.setattr(jobs, "_master_fetcher", record_sources)
    prefix = "synthetic-roster-partial:" + uuid.uuid4().hex
    for attr in ("QUEUE_KEY", "DELAYED_KEY", "LOCK_PREFIX", "SLOT_PREFIX"):
        monkeypatch.setattr(jobs, attr, f"{prefix}:{attr}")

    def receipts():
        with engine.connect() as conn:
            return {r.source: r for r in conn.execute(select(master_snapshots).where(
                master_snapshots.c.parse_status == "ok",
            ))}

    with redis.Redis.from_url(redis_url) as queue:
        def tick(minutes):
            calls.clear()
            replay.stamp = start + dt.timedelta(minutes=minutes)
            jobs.beat_slots(settings, client=queue, now=replay.now())
            return jobs.worker_tick(settings, client=queue)

        def check_retry(minutes, attempt):
            (entry,) = queue.zrange(jobs.DELAYED_KEY, 0, -1, withscores=True)
            body, due = json.loads(entry[0]), entry[1]
            assert due == (start + dt.timedelta(minutes=minutes)).timestamp()
            assert body["task"] == jobs.SYNC_LISTS
            assert body["attempt"] == attempt
            assert body["args"] == {"trigger": trigger, "trade_date": str(OBS)}

        try:
            assert tick(0) == [(jobs.SYNC_LISTS, "failed")]
            assert set(calls) == initial_sources
            check_retry(10, 2)
            original = receipts()
            assert set(original) == {"sse_list", "szse_list", "szse_delist"}

            replay.raw[sh_key] = sh_document
            assert publish(start + dt.timedelta(minutes=1))["sse_delist"] == "published"
            assert tick(9) == [] and not calls
            assert tick(10) == [(jobs.SYNC_LISTS, "failed")]
            assert calls == ["sse_delist", "bse_list"]
            check_retry(20, 3)

            if last_arrives:
                replay.raw[bj_key] = bj_page
                assert publish(start + dt.timedelta(minutes=11))["bse_list"] == "published"
            assert tick(20) == [(jobs.SYNC_LISTS, "ok" if last_arrives else "failed")]
            assert calls == ["bse_list"]
            assert tick(30) == [] and not calls
            assert queue.zcard(jobs.DELAYED_KEY) == 0
            if last_arrives:
                assert jobs.sync_exchange_lists_task(settings, trigger=trigger, trade_date=str(OBS)) == 0
                assert not calls
        finally:
            keys = list(queue.scan_iter(match=f"{prefix}:*"))
            if keys:
                queue.delete(*keys)

    final = receipts()
    expected = set(roster_delivery.DAILY) - (set() if last_arrives else {"bse_list"})
    assert set(final) == expected
    assert {source: final[source] for source in original} == original
    for source, row in final.items():
        staged = roster_delivery.fetcher(tmp_path, OBS, replay.now())(source)
        assert row.fetched_at == staged.observed_at
        assert row.trade_date == OBS
    with engine.connect() as conn:
        runs = conn.execute(select(master_runs).where(
            master_runs.c.trigger == trigger,
        ).order_by(master_runs.c.id)).all()
        assert [row.status for row in runs] == ["partial", "partial", "ok" if last_arrives else "failed"]
        assert set(runs[1].stats["sources"]) == {"sse_delist", "bse_list"}
        assert set(runs[2].stats["sources"]) == {"bse_list"}
        assert all(row.stats["trade_date"] == str(OBS) for row in runs)
