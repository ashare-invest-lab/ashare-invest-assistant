"""Two open sessions, the registered worker, and synthetic upstream traffic only."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.aggregates.models import MarketClock
from app.config import Settings
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    index_daily_bar_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.ingest import benchmark_close as bench
from app.ingest import (
    daily_lists,
    egress,
    index_bars,
    personal_minute_close,
    runtime,
    sector_close,
    verify_licence,
)
from app.ingest.core import IngestCore
from app.ingest.daily_bars import history_query
from app.ingest.index_bars import BENCHMARK, LIST_PATH, IndexCollector
from app.ingest.vault import VaultError
from app.marketdata.daily_bars import upsert_index_daily_bars
from app.schemas.enums import MarketSession
from app.workers import ingest
from sqlalchemy import func, insert, select, update
from sqlalchemy.exc import NoResultFound

from tests.backend.unit.test_daily_bars_grant_and_trade_date_t_t73b import (
    _forge_root_readonly,
)
from tests.backend.unit.test_daily_market_close_pg import market_close, world  # noqa: F401
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    read_three_entries,
    seed_owner,
)
from tests.backend.unit.test_index_bars import bar as index_bar
from tests.backend.unit.test_index_bars import (
    db,  # noqa: F401
    payload,
)
from tests.backend.unit.test_index_bars import receipt as seed_receipt
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

FIRST = dt.date(2026, 12, 4)
NEXT = FIRST + dt.timedelta(days=3)


def test_two_sessions_through_worker(db, tmp_path, monkeypatch):
    engine, _ = db
    with engine.begin() as conn:
        a, licence = seed_owner(conn)
        b, other = seed_owner(conn)
        conn.execute(update(user_data_licences).values(tier="diamond"))
        days = [FIRST + dt.timedelta(days=i) for i in range(-1, 6)]
        conn.execute(
            insert(trading_calendar), [dict(date=d, is_open=d.weekday() < 5) for d in days]
        )

    now = dt.datetime.combine(FIRST, dt.time(19), bench.BEIJING)
    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "CODES", (BENCHMARK,))
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    monkeypatch.setattr(verify_licence, "tick", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    monkeypatch.setattr(personal_minute_close, "tick", Mock())
    monkeypatch.setattr(sector_close, "tick", Mock())
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    redis = Mock()
    redis.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *args, **kw: redis)
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: redis)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(
        ingest,
        "dt",
        SimpleNamespace(UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: now.astimezone(tz))),
    )
    # Each heartbeat receives a fresh core, just as after a process restart.
    monkeypatch.setattr(
        runtime,
        "get_ingest_core",
        lambda: IngestCore(settings.business.ingest.licences, engine=engine),
    )
    worker_settings = SimpleNamespace(
        redis_url="redis://fixture",
        ingest_heartbeat_key="hb",
        ingest_paused_key="pause",
        health_check_timeout_s=1,
        daily_bars_source="off",
        business=settings.business,
    )

    def tick():
        ingest.write_heartbeat(worker_settings)

    def issue(owner, lid, *, kind=bench.KIND):
        p = root / f"{bench.PREFIX}{lid}.json"
        p.write_text(
            json.dumps(
                dict(
                    kind=kind,
                    endpoint=bench.SCOPE,
                    user_id=str(owner),
                    licence_id=str(lid),
                    not_before=dt.datetime.combine(FIRST, dt.time(), bench.BEIJING).isoformat(),
                    expires_at=dt.datetime.combine(
                        NEXT + dt.timedelta(days=2), dt.time(), bench.BEIJING
                    ).isoformat(),
                    quota_basis="rate_only",
                    quota_reference="fixture",
                    max_calls_per_licence_day=7,
                )
            )
        )
        _forge_root_readonly(monkeypatch, p)
        return p

    calls = []
    opened = []

    def credential(_engine, lid):
        opened.append(lid)
        return "fictional"

    monkeypatch.setattr(daily_lists, "credential", credential)
    send = egress.mairui_get
    before_wire = None

    def adapter(**kwargs):
        assert kwargs["priority"].name == "P2" and kwargs["lease"].held
        if before_wire:
            before_wire()

        def wire(path, supplied, query="", *, decimal):
            assert supplied == "fictional" and decimal
            lid = kwargs["licence_id"]
            calls.append((lid, path, query))
            if path == LIST_PATH:
                return 200, [{"dm": BENCHMARK, "mc": "沪深300指数", "jys": "SH"}]
            assert path == "/hsindex/history/000300.SH/d/"
            day = now.date()
            prev = FIRST if day == NEXT else (day - dt.timedelta(days=1))
            known_previous = (lid == licence and day == NEXT) or day > NEXT
            assert query == history_query(day if known_previous else prev, day)
            prices = (10, 12) if day == FIRST else (12, 15)
            return 200, [
                {"t": str(d), **dict.fromkeys("ohlc", str(price))}
                for d, price in zip((prev, day), prices, strict=True)
                if not known_previous or d == day
            ]

        return daily_lists.daily_bars_seam(send, sender=wire, **kwargs)

    monkeypatch.setattr(egress, "mairui_get", adapter)
    tick()
    assert not opened and not calls
    p = issue(a, licence, kind="index.000300.close")
    tick()
    assert not opened and not calls
    issue(a, licence)
    mark = egress.pacing.mark_wire

    def revoke_after_charge(*args, **kwargs):
        mark(*args, **kwargs)
        p.unlink()

    with monkeypatch.context() as mp:
        mp.setattr(egress.pacing, "mark_wire", revoke_after_charge)
        tick()
    assert calls == [] and opened == [licence]
    with engine.connect() as c:
        assert c.execute(
            select(ingest_request_log.c.status, ingest_request_log.c.http_status)
        ).all() == [("dropped", None)]
        assert c.scalar(select(raw_payloads.c.id)) is None
        assert set(c.execute(select(
            egress.pacing.limits.c.http_attempts, egress.pacing.limits.c.quota_units,
        ))) == {(0, 0)}
    opened.clear()
    issue(a, licence)
    tick()
    assert [row[1] for row in calls] == [LIST_PATH, "/hsindex/history/000300.SH/d/"]
    tick()
    assert len(calls) == 2 and opened == [licence]

    def price(user):
        with monkeypatch.context() as mp:
            overview = read_three_entries(
                engine,
                user,
                mp,
                tmp_path,
                now=now,
                clock=MarketClock(trade_date=now.date(), session=MarketSession.CLOSED),
            )
        (item,) = overview.indices
        return item.price

    assert price(a) == "12" and price(b) is None
    now += dt.timedelta(days=1)
    tick()
    assert len(calls) == 2 and opened == [licence]
    now = dt.datetime.combine(NEXT, dt.time(17, 20), bench.BEIJING)
    tick()
    assert len(calls) == 2  # Original shared P2 close window.
    now = now.replace(hour=19)
    tick()
    tick()
    assert len(calls) == 3 and calls[-1][0] == licence and calls[-1][1] != LIST_PATH
    assert price(a) == "15" and price(b) is None
    issue(b, other)
    tick()
    assert [r[0] for r in calls] == [licence] * 3 + [other] * 2 and calls[3][1] == LIST_PATH
    assert price(b) == "15"
    with engine.connect() as c:
        assert set(c.scalars(select(ingest_request_log.c.requester))) == {bench.KIND}
        assert len(list(c.scalars(select(index_daily_bar_versions.c.code)))) == 5
    now += dt.timedelta(days=1)

    def revoke():
        p.unlink(missing_ok=True)

    before_wire = revoke
    with engine.begin() as c:
        c.execute(
            update(user_data_licences).where(user_data_licences.c.id == other).values(tier="free")
        )
    tick()
    assert len(calls) == 5
    # The second account still has a valid receipt. Lose its ACK after the
    # wire and restart three times: its charged reservation must remain unique.
    before_wire = None
    with engine.begin() as c:
        c.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == other)
            .values(tier="diamond")
        )

    def lost_ack(*args, **kwargs):
        raise RuntimeError("fixture lost ACK before persistence")

    with monkeypatch.context() as mp:
        mp.setattr(IndexCollector, "_finish", lost_ack)
        tick()
    for _ in range(3):
        tick()
    assert len(calls) == 6 and calls[-1][0] == other
    with engine.connect() as c:
        assert c.execute(
            select(raw_payloads.c.status)
            .join_from(
                raw_payloads,
                ingest_request_log,
                raw_payloads.c.request_id == ingest_request_log.c.id,
            )
            .where(
                ingest_request_log.c.licence_id == other, ingest_request_log.c.status == "queued"
            )
        ).scalars().all() == ["attempted"]
    now += dt.timedelta(days=1)
    tick()
    assert len(calls) == 6


def test_six_indices_use_seven_call_daily_grant_and_no_replay(db, tmp_path, monkeypatch):
    engine, _ = db
    names = {
        "000001.SH": "上证指数",
        "399001.SZ": "深证成指",
        "399006.SZ": "创业板指",
        "000300.SH": "沪深300",
        "000905.SH": "中证500",
        "000688.SH": "科创50",
    }
    assert bench.CODES == tuple(names)
    assert bench.DAILY_CAP == len(bench.CODES) + 1 == 7
    assert bench.SCOPE.split(",") == [
        LIST_PATH,
        *(index_bars.HISTORY_PATH.format(code=code) for code in bench.CODES),
    ]
    template_path = (
        Path(__file__).resolve().parents[3]
        / "deploy/runbooks/index-benchmark-close-seven.json.template"
    )
    template = json.loads(template_path.read_text())
    assert template["endpoint"] == bench.SCOPE
    assert template["max_calls_per_licence_day"] == bench.DAILY_CAP

    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        conn.execute(insert(trading_calendar).values(date=FIRST, is_open=True))
    now = dt.datetime.combine(FIRST, dt.time(19), bench.BEIJING)
    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "ROOT", root)
    receipt = root / f"{bench.PREFIX}{licence}.json"
    receipt.write_text(json.dumps({
        "kind": bench.KIND,
        "endpoint": bench.SCOPE,
        "user_id": str(owner),
        "licence_id": str(licence),
        "not_before": (now - dt.timedelta(hours=1)).isoformat(),
        "expires_at": (now + dt.timedelta(hours=1)).isoformat(),
        "quota_basis": "rate_only",
        "quota_reference": "fixture",
        "max_calls_per_licence_day": 7,
    }))
    _forge_root_readonly(monkeypatch, receipt)
    grant = bench._grant(receipt, now)
    assert grant is not None and grant.cap == 7

    monkeypatch.setattr(bench, "_eligible", lambda *_: True)
    monkeypatch.setattr(bench, "routine_close_pending", lambda *_: False)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fictional")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    monkeypatch.setattr(
        egress,
        "_https_get",
        lambda *_args, **_kwargs: pytest.fail("test must use the injected sender"),
    )
    calls = []
    history_paths = {index_bars.HISTORY_PATH.format(code=code): code for code in bench.CODES}
    send = egress.mairui_get

    def wire(path, supplied, query="", *, decimal):
        assert supplied == "fictional" and decimal
        calls.append(path)
        if path == LIST_PATH:
            assert not query
            return 200, [
                {"dm": code, "mc": names[code], "jys": code[-2:]} for code in bench.CODES
            ]
        code = history_paths[path]
        assert query == history_query(FIRST, FIRST)
        return 200, [{"t": str(FIRST), "dm": code, **dict.fromkeys("ohlc", "12")}]

    def adapter(**kwargs):
        return daily_lists.daily_bars_seam(send, sender=wire, **kwargs)

    monkeypatch.setattr(egress, "mairui_get", adapter)
    core = IngestCore(settings.business.ingest.licences, engine=engine)
    bench.tick(engine, core, clock=lambda: now)
    assert calls == [LIST_PATH, *history_paths]
    with engine.connect() as conn:
        assert set(conn.scalars(select(index_daily_bar_versions.c.code))) == set(bench.CODES)
        log = ingest_request_log.c
        rows = conn.execute(select(log.endpoint_key).where(log.requester == bench.KIND)).all()
    assert len(rows) == 7
    assert sum(row.endpoint_key == "index_bars.list" for row in rows) == 1
    assert sum(row.endpoint_key == index_bars.ENDPOINT_KEY for row in rows) == 6
    bench.tick(engine, core, clock=lambda: now)
    assert len(calls) == 7


_SIX_NAMES = {
    "000001.SH": "上证指数",
    "399001.SZ": "深证成指",
    "399006.SZ": "创业板指",
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000688.SH": "科创50",
}


def _six_world(db, tmp_path, monkeypatch, *, owners=1, cap=7, open_day=True):
    """Six-index worker world: injected sender, fictional licences, isolated PG only."""
    engine, _ = db
    with engine.begin() as conn:
        seeded = [seed_owner(conn) for _ in range(owners)]
        if open_day:
            conn.execute(insert(trading_calendar).values(date=FIRST, is_open=True))
    now = dt.datetime.combine(FIRST, dt.time(19), bench.BEIJING)
    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "ROOT", root)
    receipts = []
    for owner, licence in seeded:
        receipt = root / f"{bench.PREFIX}{licence}.json"
        receipt.write_text(json.dumps({
            "kind": bench.KIND, "endpoint": bench.SCOPE, "user_id": str(owner),
            "licence_id": str(licence),
            "not_before": (now - dt.timedelta(hours=1)).isoformat(),
            "expires_at": (now + dt.timedelta(hours=1)).isoformat(),
            "quota_basis": "rate_only", "quota_reference": "fixture",
            "max_calls_per_licence_day": cap,
        }))
        _forge_root_readonly(monkeypatch, receipt)
        receipts.append((receipt, owner, licence))
    monkeypatch.setattr(bench, "_eligible", lambda *_: True)
    monkeypatch.setattr(bench, "routine_close_pending", lambda *_: False)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fictional")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    monkeypatch.setattr(
        egress, "_https_get",
        lambda *_a, **_k: pytest.fail("test must use the injected sender"),
    )
    calls = []
    history_paths = {index_bars.HISTORY_PATH.format(code=code): code for code in bench.CODES}
    send = egress.mairui_get

    def wire(path, supplied, query="", *, decimal):
        assert supplied == "fictional" and decimal
        calls.append(path)
        if path == LIST_PATH:
            return 200, [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        code = history_paths[path]
        return 200, [{"t": str(FIRST), "dm": code, **dict.fromkeys("ohlc", "12")}]

    monkeypatch.setattr(
        egress, "mairui_get",
        lambda **kw: daily_lists.daily_bars_seam(send, sender=wire, **kw),
    )
    core = IngestCore(settings.business.ingest.licences, engine=engine)
    return SimpleNamespace(
        engine=engine, core=core, now=now, receipts=receipts, calls=calls,
        owner=receipts[0][1] if receipts else None,
        licence=receipts[0][2] if receipts else None,
    )


def _seed_request_log(engine, licence, *, rows, at, requester=None, status="done"):
    """rows: endpoint keys; every row is one prior request for the licence day."""
    with engine.begin() as conn:
        conn.execute(insert(ingest_request_log), [
            {
                "requester": requester or bench.KIND, "priority": "P2", "dataset": None,
                "endpoint_key": key, "symbols_count": 1, "dedup_key": f"seed-{n}",
                "status": status, "licence_id": licence, "requested_at": at,
            }
            for n, key in enumerate(rows)
        ])


def _log_count(engine):
    with engine.connect() as conn:
        return conn.scalar(select(func.count()).select_from(ingest_request_log))


def _bar_codes(engine):
    with engine.connect() as conn:
        return set(conn.scalars(select(index_daily_bar_versions.c.code)))


def test_daily_quota_used_up_sends_nothing_and_keeps_six_indices_absent(
    db, tmp_path, monkeypatch,
):
    # 会让它失败的错误实现：删掉 `len(used) >= grant.cap` 判断；或写成 `>`（已用 7 仍放行第 8 次）；
    # 或额度只数 status=done 的行（失败、排队中的请求也占当日额度）。
    # 预埋的 7 条都是历史键、不含目录键，所以目录去重不会替额度判断挡住请求。
    w = _six_world(db, tmp_path, monkeypatch)
    at = w.now - dt.timedelta(hours=1)
    for status, count in (("done", 4), ("failed", 2), ("queued", 1)):
        _seed_request_log(
            w.engine, w.licence, at=at, rows=[index_bars.ENDPOINT_KEY] * count, status=status,
        )
    assert _log_count(w.engine) == 7
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert w.calls == []
    assert _log_count(w.engine) == 7
    assert _bar_codes(w.engine) == set()


def test_daily_quota_one_call_left_allows_exactly_one_more_send(db, tmp_path, monkeypatch):
    # 会让它失败的错误实现：把上限写成 `len(used) >= cap - 1`（少放一次，此用例发 0 次）；
    # 或把 `>=` 改成 `>`（放行 7 次而非 1 次，日志超 cap）。
    w = _six_world(db, tmp_path, monkeypatch)
    _seed_request_log(
        w.engine, w.licence, at=w.now - dt.timedelta(hours=1), rows=[index_bars.ENDPOINT_KEY] * 6,
    )
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert w.calls == [LIST_PATH]
    assert _log_count(w.engine) == 7
    assert _bar_codes(w.engine) == set()


def test_daily_quota_counts_only_this_licence_day_requester_and_not_dropped(
    db, tmp_path, monkeypatch,
):
    # 会让它失败的错误实现：额度查询漏掉 requester、licence_id、当日区间或 `status != "dropped"`
    # 中的任一条件（含次日上界），使他人、昨日、次日、已撤回的请求占用今日额度，本用例会少发或不发。
    w = _six_world(db, tmp_path, monkeypatch)
    at = w.now - dt.timedelta(hours=1)
    with w.engine.begin() as conn:
        _, stranger = seed_owner(conn)
    keys = [index_bars.ENDPOINT_KEY] * 7
    _seed_request_log(w.engine, w.licence, rows=keys, at=at, status="dropped")
    _seed_request_log(w.engine, w.licence, rows=keys, at=at - dt.timedelta(days=1))
    _seed_request_log(w.engine, w.licence, rows=keys, at=at + dt.timedelta(days=1))
    _seed_request_log(w.engine, w.licence, rows=keys, at=at, requester="daily.bars")
    _seed_request_log(w.engine, stranger, rows=keys, at=at)
    before = _log_count(w.engine)
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert len(w.calls) == 7
    assert _log_count(w.engine) == before + 7
    assert _bar_codes(w.engine) == set(bench.CODES)


def test_directory_already_requested_today_is_refused_even_with_quota_left(
    db, tmp_path, monkeypatch,
):
    # 会让它失败的错误实现：目录请求不再按 endpoint 去重（`return True`），当日已发过目录（失败也算）且无可复用收件时再发第二次。
    w = _six_world(db, tmp_path, monkeypatch)
    _seed_request_log(
        w.engine, w.licence, at=w.now - dt.timedelta(hours=1), rows=["index_bars.list"],
        status="failed",
    )
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert w.calls == []
    assert _log_count(w.engine) == 1
    assert _bar_codes(w.engine) == set()


@pytest.mark.parametrize("lapse", [False, True])
def test_state_changing_before_reservation_stops_the_send(lapse, db, tmp_path, monkeypatch):
    # 会让它失败的错误实现：预留阶段 `allow` 不再复核当日六码已齐（删掉其中的 `_has_bar` 判断），
    # 另一路径刚落库六码后仍发出目录请求；lapse=True 时，预留阶段 `authorised` 为假（许可刚失效）仍发出请求。
    w = _six_world(db, tmp_path, monkeypatch)
    entered = []

    def writer_finishes_during_entry_check(*_):
        entered.append(1)
        if len(entered) == 2 and lapse:  # licence lapses before the reservation
            return False
        if len(entered) == 2:  # the reservation-time `authorised` call
            seen_at = w.now - dt.timedelta(minutes=30)
            with w.engine.begin() as conn:
                for code in bench.CODES:
                    conn.execute(insert(securities).values(
                        code=code, type="index", name=_SIX_NAMES[code], exchange=code[-2:],
                    ))
                    receipt_id = seed_receipt(
                        conn, seen_at, payload(FIRST, Decimal(12)), licence_id=w.licence,
                    )
                    upsert_index_daily_bars(
                        conn, [index_bar(code, Decimal(12), FIRST)], code=code,
                        licence_id=w.licence, receipt_id=receipt_id, seen_at=seen_at,
                    )
        return True

    monkeypatch.setattr(bench, "_eligible", writer_finishes_during_entry_check)
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert len(entered) >= 2
    assert w.calls == []
    with w.engine.connect() as conn:
        mine = conn.scalar(
            select(func.count()).select_from(ingest_request_log)
            .where(ingest_request_log.c.requester == bench.KIND)
        )
    assert mine == 0
    assert _bar_codes(w.engine) == (set() if lapse else set(bench.CODES))


@pytest.mark.parametrize("calendar_row", [None, False])
def test_closed_calendar_day_sends_nothing(calendar_row, db, tmp_path, monkeypatch):
    # 会让它失败的错误实现：`plan_window` 返回 None 时不返回而继续采集（删掉 `if window is None`），
    # 在未开市日抛 AttributeError 或发出请求。
    w = _six_world(db, tmp_path, monkeypatch, open_day=False)
    if calendar_row is False:
        with w.engine.begin() as conn:
            conn.execute(insert(trading_calendar).values(date=FIRST, is_open=False))
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert w.calls == []
    assert _log_count(w.engine) == 0


@pytest.mark.parametrize("failure", [VaultError("fictional unreadable licence"), NoResultFound()])
def test_unreadable_licence_does_not_starve_the_next_owner(failure, db, tmp_path, monkeypatch):
    # 会让它失败的错误实现：捕获 VaultError/NoResultFound 后 `return`（或只捕获其一、不捕获），
    # 第一份许可坏掉就停掉全部后续许可；或收据倒序处理使坏许可根本没被先尝试（attempts 断言抓）。
    w = _six_world(db, tmp_path, monkeypatch, owners=2)
    ordered = sorted(w.receipts, key=lambda row: row[0].name)
    broken, healthy = ordered[0][2], ordered[1][2]

    attempts = []

    def credential(_engine, licence):
        attempts.append(licence)
        if licence == broken:
            raise failure
        return "fictional"

    monkeypatch.setattr(daily_lists, "credential", credential)
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert attempts[0] == broken
    assert healthy in attempts
    assert len(w.calls) == 7
    with w.engine.connect() as conn:
        licences = set(conn.scalars(select(index_daily_bar_versions.c.licence_id)))
    assert licences == {healthy}


def test_receipt_with_old_cap_two_is_ignored(db, tmp_path, monkeypatch):
    # 会让它失败的错误实现：`_grant` 仍接受 cap 2（或不校验 cap），升级后旧单指数收据仍可驱动六指数发送。
    w = _six_world(db, tmp_path, monkeypatch, cap=2)
    receipt, _owner, _licence = w.receipts[0]
    assert bench._grant(receipt, w.now) is None
    bench.tick(w.engine, w.core, clock=lambda: w.now)
    assert w.calls == []
    assert _log_count(w.engine) == 0



@pytest.mark.parametrize(
    ("case", "rows", "directory_status", "projected"),
    [
        ("empty", [], "index_directory_empty", False),
        ("target_code", [{"dm": "999991.sh", "jys": "SH", "mc": "虚构基准"}],
         "index_directory_entry_invalid", False),
        ("target_market", [{"dm": "999991.SH", "jys": "SZ", "mc": "虚构基准"}],
         "index_directory_entry_invalid", False),
        ("target_name", [{"dm": "999991.SH", "jys": "SH", "mc": "  "}],
         "index_directory_entry_invalid", False),
        ("target_duplicate", [{"dm": "999991.SH", "jys": "SH", "mc": "虚构基准"}] * 2,
         "index_directory_entry_invalid", False),
        ("target_absent", [{"dm": "999992.SH", "jys": "SH", "mc": "虚构其他"}],
         "index_directory_target_missing", False),
        ("official_wrong", [{"dm": BENCHMARK, "jys": "SH", "mc": "上证指数"}],
         "index_directory_entry_invalid", False),
        ("official_total", [{"dm": BENCHMARK, "jys": "SH", "mc": "沪深300全收益"}],
         "index_directory_entry_invalid", False),
        ("official_short", [{"dm": BENCHMARK, "jys": "sh", "mc": "沪深300"}], "ok", True),
        ("official_full", [{"dm": BENCHMARK, "jys": "SH", "mc": "沪深300指数"}], "ok", True),
        ("mixed", [{"dm": "999992.SH", "jys": "SZ", "mc": "fictional"},
                   {"dm": "999991.SH", "jys": "SH", "mc": "虚构基准", "error": "fictional"},
                   "fictional"],
         "ok", True),
    ],
)
def test_directory_outcomes_through_heartbeat(
    db, tmp_path, monkeypatch, case, rows, directory_status, projected,  # noqa: F811
):
    engine, _ = db
    target = BENCHMARK if case.startswith("official_") else "999991.SH"
    marker = "fictional"
    history_path = index_bars.HISTORY_PATH.format(code=target)
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        conn.execute(update(user_data_licences).values(tier="diamond"))
        conn.execute(insert(trading_calendar).values(date=FIRST, is_open=True))

    now = dt.datetime.combine(FIRST, dt.time(19), bench.BEIJING)
    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "CODES", (BENCHMARK,))
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(bench, "BENCHMARK", target)
    monkeypatch.setattr(bench, "CODES", (target,))
    monkeypatch.setattr(bench, "SCOPE", f"{LIST_PATH},{history_path}")
    monkeypatch.setattr(index_bars, "APPROVED", (target,))
    receipt = root / f"{bench.PREFIX}{licence}.json"
    receipt.write_text(json.dumps({
        "kind": bench.KIND, "endpoint": bench.SCOPE, "user_id": str(owner), "licence_id": str(licence),
        "not_before": (now - dt.timedelta(hours=1)).isoformat(),
        "expires_at": (now + dt.timedelta(hours=1)).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "fixture", "max_calls_per_licence_day": 7,
    }))
    _forge_root_readonly(monkeypatch, receipt)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: marker)
    for module, name in (
        (verify_licence, "tick"), (daily_lists, "tick"), (personal_minute_close, "tick"),
        (sector_close, "tick"), (runtime, "tick_ingest_core"), (ingest, "tick_realtime_quotes"),
    ):
        monkeypatch.setattr(module, name, Mock())
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *_args, **_kwargs: cache)
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: IngestCore(settings.business.ingest.licences, engine=engine))
    monkeypatch.setattr(
        ingest, "dt",
        SimpleNamespace(UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: now.astimezone(tz))),
    )
    worker = SimpleNamespace(
        redis_url="redis://fixture", ingest_heartbeat_key="hb", ingest_paused_key="pause",
        health_check_timeout_s=1, daily_bars_source="off", business=settings.business,
    )

    def no_real_http(*_args, **_kwargs):
        pytest.fail("test must use the injected sender")

    monkeypatch.setattr(egress, "_https_get", no_real_http)
    sent = []
    send = egress.mairui_get

    def wire(path, supplied, query="", *, decimal):
        assert supplied == marker and decimal
        sent.append("directory" if path == LIST_PATH else "history")
        if path == LIST_PATH:
            assert not query
            return 200, rows
        assert path == history_path and query == history_query(FIRST, FIRST)
        return 200, [{"t": str(FIRST), "dm": target, **dict.fromkeys("ohlc", "12")}]

    def adapter(**kwargs):
        return daily_lists.daily_bars_seam(send, sender=wire, **kwargs)

    monkeypatch.setattr(egress, "mairui_get", adapter)
    for _ in range(3):
        ingest.write_heartbeat(worker)
    with engine.connect() as conn:
        log_rows = conn.execute(
            select(raw_payloads, ingest_request_log.c.endpoint_key, ingest_request_log.c.licence_id,
                   ingest_request_log.c.http_status, ingest_request_log.c.status.label("request_status"))
            .join(ingest_request_log, raw_payloads.c.request_id == ingest_request_log.c.id)
        ).all()
        catalog = next(row for row in log_rows if row.endpoint == LIST_PATH)
        bars = conn.execute(select(index_daily_bar_versions)).all()

    print(json.dumps({"case": case, "directory_status": catalog.status, "directory_http": catalog.http_status,
                      "response_body_saved": catalog.body is not None, "calls": sent, "projected": len(bars)}))
    assert catalog.status == directory_status
    assert catalog.http_status == 200 and catalog.licence_id == licence
    assert sent == (["directory", "history"] if projected else ["directory"])
    assert marker not in repr(log_rows) and marker not in repr(bars)
    if projected:
        name = next(row["mc"] for row in rows if isinstance(row, dict) and row.get("dm") == target)
        assert catalog.body == [{"dm": target, "jys": "SH", "mc": name}]
        assert catalog.request_status == "done"
        (bar,) = bars
        history = next(row for row in log_rows if row.endpoint != LIST_PATH)
        assert bar.raw_payload_id == history.id != catalog.id
        assert bar.licence_id == history.licence_id == licence
        assert bar.close == 12 and history.status == "projected"
    else:
        assert catalog.body is None and catalog.body_hash is None and catalog.request_status == "failed"
        assert not bars and len(log_rows) == 1


@pytest.fixture
def close_slot(market_close, monkeypatch):  # noqa: F811
    import socket
    from functools import partial

    from tests.backend.unit.test_daily_bars_gapfill import LICENCE, OWNER

    w = market_close
    w.owner, w.index_licence = OWNER, LICENCE
    w.index_hits = []
    w.before_index_reply = None
    root = w.root / "index-receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "CODES", (BENCHMARK,))
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(daily_lists, "HALT", w.halt)
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    monkeypatch.setattr(egress, "get_settings", lambda: w.settings)
    socket_connect = socket.socket.connect

    def loopback(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1")
        return socket_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback)
    configured = egress.mairui_get
    stock = configured.keywords["transport"]

    def wire(path, value, query, *, decimal):
        if path not in {LIST_PATH, index_bars.HISTORY_PATH.format(code=BENCHMARK)}:
            return stock(path, value, query, decimal=decimal)
        assert decimal and value == "synthetic"
        w.index_hits.append((path, w.stamp))
        if path == LIST_PATH:
            assert not query
            return 200, [{"dm": BENCHMARK, "jys": "SH", "mc": "沪深300"}]
        assert query == history_query(w.day, w.day)
        if w.before_index_reply:
            w.before_index_reply()
        return 200, [{"t": str(w.day), **dict.fromkeys("ohlc", "12")}]

    monkeypatch.setattr(egress, "mairui_get", partial(configured.func, transport=wire))

    def issue(owner=OWNER, licence=LICENCE):
        p = root / f"{bench.PREFIX}{licence}.json"
        p.write_text(json.dumps({
            "kind": bench.KIND, "endpoint": bench.SCOPE, "user_id": str(owner),
            "licence_id": str(licence), "not_before": w.stamp.replace(hour=16).isoformat(),
            "expires_at": w.stamp.replace(hour=21).isoformat(),
            "quota_basis": "rate_only", "quota_reference": "fixture", "max_calls_per_licence_day": 7,
        }))
        _forge_root_readonly(monkeypatch, p)
        return p

    def price(at):
        with monkeypatch.context() as reading:
            indices = read_three_entries(
                w.engine, OWNER, reading, w.root, now=at,
                clock=MarketClock(trade_date=w.day, session=MarketSession.CLOSED),
            ).indices
        return indices[0].price if indices else None

    w.issue_index, w.price = issue, price
    return w


def close_routine(w):
    from tests.backend.unit.test_daily_market_close_pg import queue_daily

    queue_daily(w)
    w.heartbeat()


def test_index_before_report_after_real_personal_close(close_slot, monkeypatch):
    from app.db.tables.daily_bars import outbox
    from app.workers import jobs

    w = close_slot
    close_routine(w)
    with w.engine.connect() as c:
        status = c.scalar(select(outbox.c.status).where(outbox.c.batch_kind == "daily"))
    assert status == "done" and len(w.calls) == 1
    assert jobs.REPORT in {task for task, _, _ in jobs.slot_jobs(w.settings, w.stamp.replace(minute=30))}
    w.stamp = w.stamp.replace(minute=17)
    assert w.price(w.stamp) is None
    w.issue_index()
    original_reserve = egress.pacing.reserve
    history_windows = []

    def reserve(*args, **kwargs):
        history_windows.append(kwargs["history_per_minute"])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(egress.pacing, "reserve", reserve)
    w.heartbeat()
    w.heartbeat()
    price = w.price(w.stamp.replace(minute=30))
    print(f"personal={status} before_report_wire={len(w.index_hits)} at_report_price={price}")
    assert len(w.index_hits) == 2 and price == "12"
    assert history_windows == [w.rates.history_per_minute] * 2
    with w.engine.connect() as c:
        log = ingest_request_log.c
        attempts = c.execute(select(log.priority, log.endpoint_key, log.dedup_key)
                             .where(log.requester == bench.KIND)).all()
    history_path = index_bars.HISTORY_PATH.format(code=BENCHMARK)
    assert set(attempts) == {
        ("P2", "index_bars.list", index_bars.request_key(w.index_licence, w.day.isoformat(),
                                                        LIST_PATH, "")),
        ("P2", index_bars.ENDPOINT_KEY, index_bars.request_key(
            w.index_licence, "initial", history_path, history_query(w.day, w.day),
        )),
    }


@pytest.mark.parametrize("mode", ["no_personal", "other_licence", "p0", "p1"])
def test_index_close_requires_positive_personal_settlement_and_spare_priority(close_slot, mode):
    from app.ingest.core import Call
    from app.ingest.state import Priority

    w = close_slot
    if mode != "no_personal":
        close_routine(w)
    owner, licence = w.owner, w.index_licence
    if mode == "other_licence":
        with w.engine.begin() as c:
            owner, licence = seed_owner(c)
            c.execute(update(user_data_licences).where(user_data_licences.c.id == licence)
                      .values(tier="diamond"))
    core = runtime.get_ingest_core()
    if mode in {"p0", "p1"}:
        core.scheduler.submit(licence, Priority[mode.upper()], Call(endpoint="fixture"))
    w.stamp = w.stamp.replace(minute=17)
    w.issue_index(owner, licence)
    w.heartbeat()
    assert w.index_hits == []
    with w.engine.connect() as c:
        assert c.scalar(select(ingest_request_log.c.id)
                        .where(ingest_request_log.c.requester == bench.KIND)) is None
    if mode in {"p0", "p1"}:
        assert core.scheduler.has_pending_before(Priority.P2)


def test_index_close_cannot_start_ordinary_stock_history_in_the_protected_window(close_slot):
    from app.ingest.daily_bars import history_path
    from app.ingest.state import Priority

    from tests.backend.unit.test_daily_bars_gapfill import CODES

    w = close_slot
    close_routine(w)
    w.stamp = w.stamp.replace(minute=20)
    with egress.single_egress(w.engine) as lease, pytest.raises(egress.EgressDenied) as refused:
        egress.mairui_get(
            lease=lease, core=runtime.get_ingest_core(), engine=w.engine, licence_id=w.index_licence,
            user_id=w.owner, path=history_path(CODES[0]), secret="synthetic", priority=Priority.P2,
            clock=lambda: w.stamp, stop=w.stop, halt=w.halt,
            benchmark_close_ready=lambda *_: True,
        )
    assert refused.value.code == "higher_priority_pending"
    assert len(w.calls) == 1 and not w.index_hits


@pytest.mark.parametrize("hold", ["cutoff", "withdrawn", "higher_priority"])
def test_index_close_rechecks_at_wire_without_charging_a_refused_request(
    close_slot, monkeypatch, hold,
):
    from app.ingest.core import Call
    from app.ingest.state import Priority

    w = close_slot
    close_routine(w)
    w.stamp = w.stamp.replace(minute=29, second=34)
    p = w.issue_index()
    mark = egress.pacing.mark_wire

    def at_wire(*args, **kwargs):
        mark(*args, **kwargs)
        if hold == "cutoff":
            w.stamp += dt.timedelta(seconds=1)
        elif hold == "withdrawn":
            p.unlink()
        else:
            core = runtime.get_ingest_core()
            core.scheduler.submit(w.index_licence, Priority.P1, Call(endpoint="fixture"))

    with monkeypatch.context() as change:
        change.setattr(egress.pacing, "mark_wire", at_wire)
        w.heartbeat()
    assert not w.index_hits
    with w.engine.connect() as c:
        log = ingest_request_log.c
        assert c.scalars(select(log.status).where(log.requester == bench.KIND)).all() == ["dropped"]
        assert c.scalar(select(raw_payloads.c.id)) is None
    print(f"wire_recheck={hold} wire=0 charged=0")


def test_index_yields_to_another_licence_committed_after_quota_charge(close_slot, monkeypatch):
    from dataclasses import replace

    from app.db.tables.daily_bars import outbox
    from app.db.tables.research import watchlist_items
    from app.ingest import daily_bars as fetcher
    from app.marketdata.daily_bars import daily_bars_fetch_task

    from tests.backend.unit.test_daily_bars_gapfill import CODES

    w = close_slot
    close_routine(w)
    with w.engine.begin() as c:
        other, licence = seed_owner(c)
        c.execute(insert(watchlist_items).values(user_id=other, security_code=CODES[0]))
    other_grant = replace(w.active, user_id=other, licence_id=licence)
    read_grant = fetcher.read_daily_bars_grant
    monkeypatch.setattr(fetcher, "read_daily_bars_grant", lambda *, now, user_id: (
        other_grant if user_id == other else read_grant(now=now, user_id=user_id)
    ))
    w.stamp = w.stamp.replace(minute=17)
    w.issue_index()
    mark = egress.pacing.mark_wire
    log, limits = ingest_request_log.c, egress.pacing.limits.c
    charged_scopes = ()
    previous_charges = []

    def charges(conn):
        return conn.execute(select(limits.scope, limits.http_attempts, limits.quota_units)
                            .where(limits.scope.in_(charged_scopes)).order_by(limits.scope)).all()

    def commit_competing_intent(engine, slot):
        nonlocal charged_scopes
        charged_scopes = slot.scopes
        with engine.connect() as c:
            previous_charges.extend(charges(c))
        mark(engine, slot)
        daily_bars_fetch_task(w.settings, str(w.day), user_id=str(other))

    expected = index_bars.request_key(w.index_licence, w.day.isoformat(), LIST_PATH, "")
    with monkeypatch.context() as change:
        change.setattr(egress.pacing, "mark_wire", commit_competing_intent)
        w.heartbeat()
    with w.engine.connect() as c:
        pending = c.execute(select(outbox.c.status, outbox.c.source_licence_id)
                            .where(outbox.c.user_id == other)).one()
        assert pending == ("pending", licence)
        assert previous_charges and charges(c) == previous_charges
        assert c.execute(select(limits.token, limits.wire_charged)
                         .where(limits.scope == egress.pacing.PROVIDER)).one() == (None, False)
        before_retry = c.execute(select(log.status, log.dedup_key)
                                 .where(log.requester == bench.KIND)).all()
        assert c.scalar(select(raw_payloads.c.id)) is None
    assert not w.index_hits and before_retry == [("dropped", expected)]
    print("competing_durable_close_at_wire: pending=1 wire=0 charged=0 same_key=1")
    for _ in range(3):
        w.heartbeat()
    assert len(w.calls) == 2 and len(w.index_hits) == 2
    with w.engine.connect() as c:
        assert c.scalar(select(outbox.c.status).where(outbox.c.user_id == other)) == "done"
        assert c.scalars(select(log.status).where(log.dedup_key == expected)
                         .order_by(log.status)).all() == ["done", "dropped"]


def test_late_index_observation_keeps_the_original_frozen_report(close_slot):
    from app.db.tables.realtime import daily_reports

    w = close_slot
    close_routine(w)
    w.stamp = w.stamp.replace(minute=30)
    frozen_at = w.stamp
    w.issue_index()
    w.heartbeat()
    assert not w.index_hits and w.price(frozen_at) is None
    with w.engine.begin() as c:
        c.execute(insert(daily_reports).values(
            user_id=w.owner, trade_date=w.day, status="partial", generated_at=frozen_at,
            body={"benchmark": None, "data_as_of": frozen_at.isoformat()},
        ))
        original = c.execute(select(daily_reports)).one()

    w.stamp = w.stamp.replace(minute=45)
    w.heartbeat()
    w.engine.dispose()
    for _ in range(3):
        w.heartbeat()
    assert len(w.index_hits) == 2 and w.price(frozen_at) is None and w.price(w.stamp) == "12"
    with w.engine.connect() as c:
        assert c.execute(select(daily_reports)).one() == original
        assert c.scalar(select(index_daily_bar_versions.c.seen_at)) == w.stamp
    print("late_after_report: historical_as_of_empty=1 visible_after_receipt=1 archive_unchanged=1")


def test_index_sent_before_cutoff_can_first_be_seen_after_cutoff(close_slot):
    w = close_slot
    close_routine(w)
    w.stamp = w.stamp.replace(minute=29, second=34)
    w.issue_index()
    w.before_index_reply = lambda: setattr(w, "stamp", w.stamp + dt.timedelta(seconds=27))
    w.heartbeat()
    assert len(w.index_hits) == 2 and w.index_hits[-1][1].time() == dt.time(17, 29, 34)
    cutoff = w.stamp.replace(second=0)
    assert w.price(cutoff) is None and w.price(w.stamp) == "12"
    with w.engine.connect() as c:
        assert c.scalar(select(index_daily_bar_versions.c.seen_at)) == w.stamp


def _build_ephemeral_tls_contexts(tmp_path):
    """Generate an ephemeral self-signed EC cert in tmp_path (zero repo cert/key material)."""
    import ssl

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, egress.HOST)])
    now_utc = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now_utc - dt.timedelta(minutes=5))
        .not_valid_after(now_utc + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(egress.HOST)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_file = tmp_path / "ephemeral_test_cert.pem"
    key_file = tmp_path / "ephemeral_test_key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    client_ctx = ssl.create_default_context(cafile=str(cert_file))
    return client_ctx, server_ctx


def _patch_https_socketpair(monkeypatch, server_factory, *, tls_dir=None):
    """Route egress._https_get through a real local OS socketpair (plain or real TLS)."""
    import _socket
    import socket
    import threading

    client_socks = []
    threads = []
    pending_mairui = [0]
    orig_getaddrinfo = socket.getaddrinfo
    orig_socket = socket.socket
    client_ctx, server_ctx = (
        _build_ephemeral_tls_contexts(tls_dir) if tls_dir is not None else (None, None)
    )

    class _PairSocket(orig_socket):
        def connect(self, _addr):
            return None

    class _SslCtxStub:
        def wrap_socket(self, raw_sock, server_hostname=None):
            assert server_hostname == egress.HOST
            return raw_sock

    def fake_getaddrinfo(host, port, *args, **kwargs):
        if host != egress.HOST:
            return orig_getaddrinfo(host, port, *args, **kwargs)
        pending_mairui[0] += 1
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]

    def fake_socket(*args, **kwargs):
        if pending_mairui[0] <= 0:
            return orig_socket(*args, **kwargs)
        pending_mairui[0] -= 1
        a, b = _socket.socketpair()
        client_sock = _PairSocket(a.family, a.type, a.proto, fileno=a.detach())
        server_sock = orig_socket(b.family, b.type, b.proto, fileno=b.detach())
        client_socks.append(client_sock)
        handler = server_factory()

        def run():
            peer = server_sock
            try:
                if server_ctx is not None:
                    server_sock.settimeout(2.0)
                    peer = server_ctx.wrap_socket(server_sock, server_side=True)
                handler(peer)
            except OSError:
                return
            finally:
                try:
                    peer.close()
                finally:
                    server_sock.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        threads.append(thread)
        return client_sock

    monkeypatch.setattr(egress.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(egress.socket, "socket", fake_socket)
    monkeypatch.setattr(
        egress.ssl,
        "create_default_context",
        (lambda: client_ctx) if client_ctx is not None else (lambda: _SslCtxStub()),
    )
    return client_socks, threads


def _read_http_request(server_sock):
    server_sock.settimeout(2.0)
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = server_sock.recv(1024)
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def test_deadline_socket_socketpair_complete_http200_json_and_rawio_contract(monkeypatch):
    import io
    import socket
    import time

    # Direct _DeadlineSocket / _DeadlineRawIO contract checks (readable, makefile mode, recv/sendall).
    c_sock, s_sock = socket.socketpair()
    try:
        wrapped = egress._DeadlineSocket(c_sock, lambda: 1.0)
        reader = wrapped.makefile("rb")
        assert isinstance(reader, io.BufferedReader)
        assert isinstance(reader.raw, egress._DeadlineRawIO)
        assert reader.raw.readable() is True
        reader_b = wrapped.makefile("rb", buffering=128)
        assert reader_b.raw.readable() is True
        for bad_mode in ("r", "wb", "r+b"):
            with pytest.raises(ValueError, match="unsupported_deadline_makefile_mode"):
                wrapped.makefile(bad_mode)
        with pytest.raises(ValueError, match="buffer size"):
            wrapped.makefile("rb", buffering=0)
        assert wrapped._io_refs == 2
        # Ref-counting: closing wrapped while streams remain open keeps underlying fd alive.
        wrapped.close()
        assert c_sock.fileno() != -1
        reader.close()
        reader.close()  # idempotent
        assert c_sock.fileno() != -1
        wrapped.sendall(b"ping")
        assert s_sock.recv(4) == b"ping"
        s_sock.sendall(b"pong")
        assert wrapped.recv(4) == b"pong"
        s_sock.sendall(b"abcd")
        buf = bytearray(4)
        assert wrapped.recv_into(buf, 4) == 4 and bytes(buf) == b"abcd"
        assert wrapped.fileno() == c_sock.fileno()
        expired = egress._DeadlineSocket(c_sock, lambda: 0.0)
        with pytest.raises(TimeoutError, match="read_deadline_exceeded"):
            expired.recv(4)
        with pytest.raises(TimeoutError, match="read_deadline_exceeded"):
            expired.sendall(b"x")
        # Post-syscall deadline check catches expiry occurring during recv/sendall.
        ticks = iter([1.0, 0.0])
        post_expired = egress._DeadlineSocket(c_sock, lambda: next(ticks))
        s_sock.sendall(b"z")
        with pytest.raises(TimeoutError, match="read_deadline_exceeded"):
            post_expired.recv(1)
        reader_b.close()
        assert c_sock.fileno() == -1
    finally:
        s_sock.close()
        c_sock.close()

    # Positive end-to-end _https_get over real local socketpair with read_remaining > 0.
    payload_bytes = b'[{"t":"2026-12-04","c":12.5}]'
    http_reply = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        + f"Content-Length: {len(payload_bytes)}\r\n\r\n".encode("ascii")
        + payload_bytes
    )
    received_requests = []

    def ok_server(server_sock):
        req = _read_http_request(server_sock)
        if not req:
            return
        received_requests.append(req)
        server_sock.sendall(http_reply)

    socks, threads = _patch_https_socketpair(monkeypatch, lambda: ok_server)
    deadline = time.monotonic() + 3.0
    status, body = egress._https_get(
        "/hsindex/list/", "fictional", decimal=True,
        read_remaining=lambda: deadline - time.monotonic(),
    )
    for t in threads:
        t.join(timeout=2.0)
    assert status == 200
    assert body == [{"t": "2026-12-04", "c": Decimal("12.5")}]
    assert received_requests and b"GET /hsindex/list/fictional" in received_requests[0]
    assert socks[0].fileno() == -1

    # Expired read_remaining before connect returns (0, None) and closes raw cleanly.
    status_pre, body_pre = egress._https_get(
        "/hsindex/list/", "fictional", read_remaining=lambda: 0.0,
    )
    for t in threads:
        t.join(timeout=2.0)
    assert (status_pre, body_pre) == (0, None)
    assert socks[-1].fileno() == -1


@pytest.mark.parametrize("use_tls", [False, True], ids=["plain", "tls"])
def test_deadline_socket_connection_close_split_packets_plain_and_real_tls(
    monkeypatch, tmp_path, use_tls,
):
    # 会让它失败的错误实现：_DeadlineSocket.close() 不计 _io_refs 直接关闭底层 tls/socket，
    # 致使 HTTPConnection.getresponse() 在 Connection: close 响应头后提前断开，延迟到达的正文立即报 IncompleteResponseError。
    import time

    payload_bytes = b'[{"t":"2026-12-04","c":12.5}]'
    headers = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/json\r\n"
        b"Connection: close\r\n"
        + f"Content-Length: {len(payload_bytes)}\r\n\r\n".encode("ascii")
    )

    def split_close_server(server_sock):
        req = _read_http_request(server_sock)
        if not req:
            return
        server_sock.sendall(headers)
        time.sleep(0.12)
        server_sock.sendall(payload_bytes)

    socks, threads = _patch_https_socketpair(
        monkeypatch, lambda: split_close_server, tls_dir=tmp_path if use_tls else None,
    )
    deadline = time.monotonic() + 0.80
    status, body = egress._https_get(
        "/hsindex/list/", "fictional", decimal=True,
        read_remaining=lambda: deadline - time.monotonic(),
    )
    for t in threads:
        t.join(timeout=2.0)
    assert status == 200
    assert body == [{"t": "2026-12-04", "c": Decimal("12.5")}]
    assert socks[0].fileno() == -1


@pytest.mark.parametrize("use_tls", [False, True], ids=["plain", "tls"])
@pytest.mark.parametrize("stage", ["header", "body", "non_200_body"])
def test_deadline_socket_socketpair_slow_drip_aborts_at_deadline(
    monkeypatch, tmp_path, use_tls, stage,
):
    # 会让它失败的错误实现：只用 settimeout(20) 或让 makefile 退回 tls.makefile，
    # 每 0.045s 慢滴 1 字节在单次 getresponse()/read() 内永不触发空闲超时，总耗时 >1.5s 才返回 200。
    import time

    drip_stop = False
    started = []

    def slow_server(server_sock):
        _read_http_request(server_sock)
        try:
            if stage == "header":
                raw = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Connection: close\r\nContent-Length: 2\r\n\r\n[]"
                )
                started.append(time.monotonic())
                for i in range(len(raw)):
                    if drip_stop:
                        return
                    server_sock.sendall(raw[i : i + 1])
                    time.sleep(0.045)
            else:
                code_line = b"HTTP/1.1 200 OK" if stage == "body" else b"HTTP/1.1 500 Internal Error"
                body_bytes = b'{"data":"' + b"x" * 40 + b'"}'
                headers = (
                    code_line
                    + b"\r\nContent-Type: application/json\r\nConnection: close\r\n"
                    + f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii")
                )
                server_sock.sendall(headers)
                started.append(time.monotonic())
                for i in range(len(body_bytes)):
                    if drip_stop:
                        return
                    server_sock.sendall(body_bytes[i : i + 1])
                    time.sleep(0.045)
        except OSError:
            return

    socks, threads = _patch_https_socketpair(
        monkeypatch, lambda: slow_server, tls_dir=tmp_path if use_tls else None,
    )
    deadline_s = 0.22
    t0 = time.monotonic()

    def remaining():
        anchor = started[0] if started else t0
        return deadline_s - (time.monotonic() - anchor)

    try:
        if stage == "header":
            with pytest.raises(egress.WireNetworkError, match="uncertain_network_result"):
                egress._https_get("/hsindex/list/", "fictional", read_remaining=remaining)
        elif stage == "body":
            with pytest.raises(egress.IncompleteResponseError) as exc:
                egress._https_get("/hsindex/list/", "fictional", read_remaining=remaining)
            assert exc.value.http_status == 200
            assert exc.value.evidence_code == "incomplete_response"
        else:
            status, body = egress._https_get(
                "/hsindex/list/", "fictional", read_remaining=remaining
            )
            assert (status, body) == (500, None)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.8, f"slow drip exceeded absolute deadline: {elapsed:.3f}s"
        assert socks[0].fileno() == -1
    finally:
        drip_stop = True
        for t in threads:
            t.join(timeout=2.0)


def test_benchmark_close_runs_all_six_indices_after_partial_personal_close_in_early_gap(
    close_slot, monkeypatch,
):
    from functools import partial

    from app.db.tables.daily_bars import outbox
    from app.db.tables.realtime import pipeline_runs

    w = close_slot
    # Restore production six-index CODES (close_slot narrows to single BENCHMARK).
    monkeypatch.setattr(bench, "CODES", tuple(_SIX_NAMES))
    history_paths = {index_bars.HISTORY_PATH.format(code=code): code for code in bench.CODES}
    configured = egress.mairui_get
    stock_transport = configured.keywords["transport"]

    def six_wire(path, value, query="", *, decimal=False):
        if path == LIST_PATH:
            w.index_hits.append((path, w.stamp))
            return 200, [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        if path in history_paths:
            w.index_hits.append((path, w.stamp))
            return 200, [{"t": str(w.day), "dm": history_paths[path], **dict.fromkeys("ohlc", "12")}]
        return stock_transport(path, value, query, decimal=decimal)

    monkeypatch.setattr(egress, "mairui_get", partial(configured.func, transport=six_wire))
    # Simulate 17:15 personal batch finishing with empty_response (outbox=done, pipeline_runs=partial).
    w.empty_response = True
    close_routine(w)
    with w.engine.connect() as conn:
        row = conn.execute(
            select(outbox.c.status, pipeline_runs.c.status.label("run_status"))
            .join(pipeline_runs, outbox.c.pipeline_run_id == pipeline_runs.c.id)
            .where(outbox.c.batch_kind == "daily")
        ).one()
    assert row.status == "done" and row.run_status == "partial"

    # While a 17:19 B1 retry outbox row is pending, benchmark_close must stay blocked in the late gap.
    import uuid

    b1_run_id = uuid.uuid4()
    b1_code = "999991.SH"
    with w.engine.begin() as conn:
        conn.execute(insert(pipeline_runs).values(
            id=b1_run_id, kind="daily_batch", step="daily_bars.fetch",
            run_date=w.day, status="running", started_at=w.stamp.replace(minute=19),
            stats={
                "codes_filter": [b1_code],
                "b1_retry": {
                    "slot": "17:19",
                    "wire_deadline": dt.datetime.combine(w.day, dt.time(17, 20, 30), bench.BEIJING).isoformat(),
                },
            },
        ))
        conn.execute(insert(outbox).values(
            id=uuid.uuid4(), kind=bench.DAILY_BARS_KIND, user_id=w.owner,
            source_licence_id=w.index_licence, receipt_id=uuid.uuid4(),
            receipt_digest="0" * 64,
            trade_date=w.day, window_trading_days=None, batch_kind="daily", batch_seq=1,
            idempotency_key=f"{w.owner}:{w.day}:None:daily:1:b1_slot=1719:codes={b1_code}",
            pipeline_run_id=b1_run_id, status="pending",
            created_at=w.stamp.replace(minute=19),
        ))

    w.issue_index()
    w.stamp = w.stamp.replace(minute=28, second=40)
    bench.tick(w.engine, runtime.get_ingest_core(), clock=lambda: w.stamp)
    assert w.index_hits == []

    # Once B1 is terminal, benchmark_close collects all 6 indices in the late pre-report gap.
    with w.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.pipeline_run_id == b1_run_id).values(
                status="done", finished_at=w.stamp.replace(minute=20),
            )
        )
    w.heartbeat()
    assert len(w.index_hits) == 7
    assert _bar_codes(w.engine) == set(bench.CODES)
    assert w.price(w.stamp.replace(minute=30, second=0)) == "12"


def test_benchmark_close_blocks_outside_early_and_late_gaps_in_protected_window(
    close_slot,
):
    # 会让它失败的错误实现：保留旧的 17:15-17:30 整段放行，在 17:20/17:25/17:29:35 仍发请求撞 B1/S2-C2。
    w = close_slot
    close_routine(w)
    w.issue_index()
    blocked_times = (
        (17, 10, 0),
        (17, 15, 30),
        (17, 18, 30),
        (17, 19, 0),
        (17, 20, 0),
        (17, 25, 0),
        (17, 28, 34),
        (17, 29, 35),
        (17, 30, 0),
        (17, 44, 59),
    )
    for hhmmss in blocked_times:
        w.stamp = w.stamp.replace(hour=hhmmss[0], minute=hhmmss[1], second=hhmmss[2])
        w.heartbeat()
    # Also verify UTC (Z) timestamps mapping to 17:15:30+08 and 17:20:00+08 stay blocked.
    for utc_time in (dt.time(9, 15, 30), dt.time(9, 20, 0)):
        w.stamp = dt.datetime.combine(w.day, utc_time, dt.UTC)
        w.heartbeat()
    assert w.index_hits == []
    with w.engine.connect() as conn:
        mine = conn.scalar(
            select(func.count()).select_from(ingest_request_log)
            .where(ingest_request_log.c.requester == bench.KIND)
        )
    assert mine == 0


@pytest.mark.parametrize("gap", ["early", "late"])
@pytest.mark.parametrize("phase", ["dns", "at_wire"])
def test_benchmark_close_wire_deadline_refuses_and_drops_reservation_in_both_gaps(
    close_slot, monkeypatch, gap, phase,
):
    # 会让它失败的错误实现：benchmark_close 未向 IndexCollector 传 wire_deadline 或未退回预留。
    import socket

    w = close_slot
    close_routine(w)
    w.issue_index()
    w.stamp = w.stamp.replace(
        minute=18 if gap == "early" else 29,
        second=29 if gap == "early" else 34,
    )
    deadline_time = dt.time(17, 18, 30) if gap == "early" else dt.time(17, 29, 35)
    if phase == "dns":
        live_get = egress.mairui_get.func
        monkeypatch.setattr(egress, "mairui_get", live_get)
        orig_getaddrinfo = socket.getaddrinfo
        orig_socket = socket.socket
        mairui_dns_hit = [False]

        def slow_dns(host, port, *args, **kwargs):
            if host != egress.HOST:
                return orig_getaddrinfo(host, port, *args, **kwargs)
            mairui_dns_hit[0] = True
            w.stamp = dt.datetime.combine(w.day, deadline_time, bench.BEIJING)
            return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]

        def guard_socket(*args, **kwargs):
            if mairui_dns_hit[0]:
                pytest.fail("must not open socket after wire_deadline")
            return orig_socket(*args, **kwargs)

        monkeypatch.setattr(egress.socket, "getaddrinfo", slow_dns)
        monkeypatch.setattr(egress.socket, "socket", guard_socket)
    else:
        mark = egress.pacing.mark_wire

        def expire_at_wire(engine, slot):
            mark(engine, slot)
            w.stamp = dt.datetime.combine(w.day, deadline_time, bench.BEIJING)

        monkeypatch.setattr(egress.pacing, "mark_wire", expire_at_wire)

    w.heartbeat()
    if phase == "dns":
        assert mairui_dns_hit[0] is True
    assert w.index_hits == []
    with w.engine.connect() as conn:
        assert conn.scalar(select(raw_payloads.c.id)) is None
        statuses = list(conn.scalars(
            select(ingest_request_log.c.status).where(ingest_request_log.c.requester == bench.KIND)
        ))
    assert statuses == ([] if phase == "dns" else ["dropped"])


@pytest.mark.parametrize("gap", ["early", "late"])
@pytest.mark.parametrize("stage", ["header", "body"])
def test_benchmark_close_slow_drip_past_read_deadline_releases_lease_without_retry(
    close_slot, monkeypatch, gap, stage,
):
    # 会让它失败的错误实现：未传 read_deadline 或 _DeadlineSocket 未在单次高层读内拦截慢滴，
    # 导致慢滴跨过 17:18:55 / 17:29:55 继续占锁或返回 HTTP 200 / 自动重发。
    import time

    w = close_slot
    close_routine(w)
    w.issue_index()
    # Pre-seed a verified directory receipt so the wire call hits the real history endpoint.
    dir_seen = dt.datetime.combine(w.day, dt.time(17, 15, 30), bench.BEIJING)
    dir_body = [{"dm": BENCHMARK, "jys": "SH", "mc": "沪深300"}]
    with w.engine.begin() as conn:
        raw_id = seed_receipt(
            conn, dir_seen, dir_body, endpoint=LIST_PATH,
            endpoint_key="index_bars.list", dataset="index_directory",
            licence_id=w.index_licence,
        )
        conn.execute(
            update(raw_payloads).where(raw_payloads.c.id == raw_id).values(
                body_hash=index_bars._body_hash(dir_body),
            )
        )

    send_at = dt.datetime.combine(
        w.day, dt.time(17, 18, 29) if gap == "early" else dt.time(17, 29, 34), bench.BEIJING,
    )
    read_dl = dt.datetime.combine(
        w.day, dt.time(17, 18, 55) if gap == "early" else dt.time(17, 29, 55), bench.BEIJING,
    )
    drip_anchor = []
    drip_stop = False
    server_hits = []

    def slow_server(server_sock):
        req = _read_http_request(server_sock)
        server_hits.append(req)
        try:
            if stage == "header":
                raw = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 2\r\n\r\n[]"
                )
                drip_anchor.append(time.monotonic())
                for i in range(len(raw)):
                    if drip_stop:
                        return
                    server_sock.sendall(raw[i : i + 1])
                    time.sleep(0.045)
            else:
                body_bytes = b'[{"t":"' + str(w.day).encode() + b'","o":"10","h":"12","l":"10","c":"12"}]'
                headers = (
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii")
                )
                server_sock.sendall(headers)
                drip_anchor.append(time.monotonic())
                for i in range(len(body_bytes)):
                    if drip_stop:
                        return
                    server_sock.sendall(body_bytes[i : i + 1])
                    time.sleep(0.045)
        except OSError:
            return

    def live_clock():
        if not drip_anchor:
            return send_at
        return read_dl - dt.timedelta(seconds=0.22) + dt.timedelta(
            seconds=time.monotonic() - drip_anchor[0]
        )

    # Restore real egress.mairui_get (which uses real _https_get + _DeadlineSocket).
    live_get = egress.mairui_get.func
    monkeypatch.setattr(egress, "mairui_get", live_get)
    socks, threads = _patch_https_socketpair(monkeypatch, lambda: slow_server)

    t0 = time.monotonic()
    try:
        bench.tick(w.engine, runtime.get_ingest_core(), clock=live_clock)
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0, f"tick hung past read_deadline: {elapsed:.3f}s"
        assert len(server_hits) == 1
        assert socks[0].fileno() == -1
        assert not w.halt.exists()

        # Lease must be released so 17:19:00 B1 / 17:30:00 report acquires single_egress on time.
        with egress.single_egress(w.engine) as lease:
            assert lease is not None and lease.held

        with w.engine.connect() as conn:
            history_raw = conn.execute(
                select(raw_payloads.c.status).where(
                    raw_payloads.c.endpoint == index_bars.HISTORY_PATH
                )
            ).scalars().all()
            history_log = conn.execute(
                select(ingest_request_log.c.status).where(
                    ingest_request_log.c.requester == bench.KIND,
                    ingest_request_log.c.endpoint_key == index_bars.ENDPOINT_KEY,
                )
            ).scalars().all()
            bars = conn.scalar(select(func.count()).select_from(index_daily_bar_versions))
        assert history_raw == ["attempted"]
        assert history_log == ["queued"]
        assert bars == 0

        # Zero automatic retry on subsequent ticks (even after 17:45).
        after_close = dt.datetime.combine(w.day, dt.time(17, 45, 5), bench.BEIJING)
        bench.tick(w.engine, runtime.get_ingest_core(), clock=lambda: after_close)
        assert len(server_hits) == 1
    finally:
        drip_stop = True
        for t in threads:
            t.join(timeout=2.0)


def test_index_collector_rejects_naive_deadlines(db, tmp_path):  # noqa: F811
    # 会让它失败的错误实现：删掉 IndexCollector.__init__ 对 wire_deadline/read_deadline 的 tzinfo 校验。
    engine, _ = db
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
    settings = Settings(_env_file=None, app_env="test")
    core = IngestCore(settings.business.ingest.licences, engine=engine)
    naive = dt.datetime(2026, 12, 4, 17, 18, 30)
    with pytest.raises(ValueError, match="index_deadline_must_be_aware"):
        IndexCollector(
            engine, core=core, owner=owner, licence_id=licence, secret="synthetic",
            clock=lambda: dt.datetime.now(dt.UTC), stop=tmp_path / "STOP", halt=tmp_path / "HALT",
            wire_deadline=naive,
        )
    with pytest.raises(ValueError, match="index_deadline_must_be_aware"):
        IndexCollector(
            engine, core=core, owner=owner, licence_id=licence, secret="synthetic",
            clock=lambda: dt.datetime.now(dt.UTC), stop=tmp_path / "STOP", halt=tmp_path / "HALT",
            read_deadline=naive,
        )


def test_index_bars_backfill_cli_protection_window_and_budget_guards(
    db, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    # 会让它失败的错误实现：放行开市日 17:10-17:45 保护窗，或允许 --max-calls 超过剩余额度，
    # 或裸调 IndexCollector 跳过 _grant / single_egress / ingest_request_log 扣减。
    from app.cli import __main__ as cli_main
    from app.cli import index_bars_backfill as cli_mod

    assert "index-bars-backfill" in cli_main.COMMANDS
    assert cli_main.main([]) == 2
    assert "index-bars-backfill" in capsys.readouterr().err

    engine, _ = db
    closed_day = FIRST + dt.timedelta(days=1)  # Saturday
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        other_owner, other_licence = seed_owner(conn)
        conn.execute(update(user_data_licences).values(tier="diamond"))
        conn.execute(insert(trading_calendar), [
            {"date": FIRST, "is_open": True},
            {"date": closed_day, "is_open": False},
        ])

    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)

    opened_credentials = []

    def credential(_engine, lid):
        opened_credentials.append(lid)
        return "fictional"

    monkeypatch.setattr(daily_lists, "credential", credential)
    calls = []
    send = egress.mairui_get
    history_paths = {index_bars.HISTORY_PATH.format(code=c): c for c in bench.CODES}

    def wire(path, supplied, query="", *, decimal=False):
        assert supplied == "fictional" and decimal
        calls.append((path, query))
        if path == LIST_PATH:
            return 200, [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        code = history_paths[path]
        return 200, [{"t": str(FIRST), "dm": code, **dict.fromkeys("ohlc", "12")}]

    monkeypatch.setattr(
        egress, "mairui_get",
        lambda **kw: daily_lists.daily_bars_seam(send, sender=wire, **kw),
    )

    def write_receipt(u, lid, *, cap=7):
        p = root / f"{bench.PREFIX}{lid}.json"
        p.write_text(json.dumps({
            "kind": bench.KIND, "endpoint": bench.SCOPE,
            "user_id": str(u), "licence_id": str(lid),
            "not_before": dt.datetime.combine(FIRST, dt.time(), bench.BEIJING).isoformat(),
            "expires_at": dt.datetime.combine(
                FIRST + dt.timedelta(days=5), dt.time(), bench.BEIJING
            ).isoformat(),
            "quota_basis": "rate_only", "quota_reference": "fixture",
            "max_calls_per_licence_day": cap,
        }))
        _forge_root_readonly(monkeypatch, p)
        return p

    def run_cli(argv, at, *, eng=engine):
        rc = cli_mod.main(argv, engine=eng, settings=settings, clock=lambda: at)
        return rc, capsys.readouterr().out.strip()

    # 1. Missing grant or cap != 7 rejected with 0 calls.
    evening = dt.datetime.combine(FIRST, dt.time(19), bench.BEIJING)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)
    assert rc == 1 and "refused=index_grant_unavailable" in out
    bad_p = write_receipt(owner, licence, cap=2)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)
    assert rc == 1 and "refused=index_grant_unavailable" in out
    bad_p.unlink()

    def seed_cached_directory(at: dt.datetime) -> None:
        import uuid as _uuid

        body = [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        key = index_bars.request_key(licence, "initial", LIST_PATH, "")
        req_id = _uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(
                insert(ingest_request_log).values(
                    id=req_id,
                    requester=bench.KIND,
                    priority="P2",
                    dataset="index_directory",
                    endpoint_key="index_bars.list",
                    symbols_count=1,
                    dedup_key=key,
                    status="done",
                    http_status=200,
                    licence_id=licence,
                    requested_at=at,
                    finished_at=at,
                )
            )
            conn.execute(
                insert(raw_payloads).values(
                    endpoint=LIST_PATH,
                    params_hash=key,
                    fetched_at=at,
                    body=body,
                    body_hash=index_bars._body_hash(body),
                    status="ok",
                    request_id=req_id,
                )
            )

    # 2. Valid grant installed; open-day 17:10-17:45 protection window hard-refused (both +08:00 & UTC Z).
    write_receipt(owner, licence, cap=7)
    seed_cached_directory(dt.datetime.combine(FIRST, dt.time(17, 16), bench.BEIJING))
    for hhmmss in ((17, 10, 0), (17, 15, 0), (17, 25, 0), (17, 44, 59)):
        protected_at = dt.datetime.combine(FIRST, dt.time(*hhmmss), bench.BEIJING)
        rc, out = run_cli(
            ["--start", str(FIRST), "--end", str(FIRST), "--apply"], protected_at
        )
        assert rc == 1 and "refused=protected_close_window" in out
    utc_protected = dt.datetime.combine(FIRST, dt.time(9, 20, 0), dt.UTC)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST), "--apply"], utc_protected)
    assert rc == 1 and "refused=protected_close_window" in out
    # Uncovered calendar date inside 17:10-17:45 fails closed.
    uncovered_at = dt.datetime.combine(FIRST + dt.timedelta(days=2), dt.time(17, 20), bench.BEIJING)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], uncovered_at)
    assert rc == 1 and "refused=calendar_uncovered_for_protected_window" in out
    assert calls == [] and opened_credentials == []

    # 3. Closed day (weekend) at 17:20 passes dry-run with default single benchmark code;
    #    open day after 17:45 is hard-refused with index_backfill_requires_closed_day (0 calls).
    weekend_1720 = dt.datetime.combine(closed_day, dt.time(17, 20), bench.BEIJING)
    evening = dt.datetime.combine(closed_day, dt.time(19, 0), bench.BEIJING)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], weekend_1720)
    assert rc == 0 and "mode=dry-run" in out and "codes=1" in out and "remaining=7" in out
    for open_after in (
        dt.datetime.combine(FIRST, dt.time(17, 45), bench.BEIJING),
        dt.datetime.combine(FIRST, dt.time(9, 45), dt.UTC),
    ):
        rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], open_after)
        assert rc == 1 and "refused=index_backfill_requires_closed_day" in out
    assert calls == [] and opened_credentials == []

    # 4. Invalid args/state guards all refuse with 0 calls.
    assert run_cli(["--start", str(FIRST), "--end", str(FIRST - dt.timedelta(days=1))], evening)[0] == 1
    assert run_cli(["--start", str(FIRST), "--end", str(FIRST)], dt.datetime.combine(FIRST, dt.time(14, 30), bench.BEIJING))[0] == 1
    assert run_cli(["--start", str(FIRST), "--end", str(FIRST), "--max-calls", "0"], evening)[0] == 1
    assert run_cli(["--start", str(FIRST), "--end", str(FIRST)], dt.datetime(2026, 12, 4, 19, 0))[0] == 1
    assert run_cli(["--start", str(FIRST), "--end", str(closed_day)], weekend_1720)[0] == 1
    no_db_cfg = Settings(_env_file=None, app_env="test", database_url=None)
    assert cli_mod.main(
        ["--start", str(FIRST), "--end", str(FIRST)],
        engine=None, settings=no_db_cfg, clock=lambda: evening,
    ) == 1
    assert "refused=ingest_environment_unavailable" in capsys.readouterr().out
    with monkeypatch.context() as mp:
        mp.setenv("MAIRUI_MODE", "replay")
        assert run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)[0] == 1
    (tmp_path / "STOP").write_text("stop")
    assert run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)[0] == 1
    (tmp_path / "STOP").unlink()

    # Multiple grants without --licence-id refused; with --licence-id accepted.
    other_p = write_receipt(other_owner, other_licence, cap=7)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)
    assert rc == 1 and "refused=multiple_index_grants" in out
    rc, out = run_cli(
        ["--start", str(FIRST), "--end", str(FIRST), "--licence-id", str(licence)], evening
    )
    assert rc == 0 and "mode=dry-run" in out
    other_p.unlink()
    assert calls == [] and opened_credentials == []

    # 5. single_egress busy refuses without sending.
    with egress.single_egress(engine) as held_lease:
        assert held_lease is not None
        rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST), "--apply"], evening)
    assert rc == 1 and "refused=index_shared_egress_busy" in out
    assert calls == []

    # 6. --max-calls may only narrow within grant.cap - used_today (5 used -> remaining 2).
    _seed_request_log(
        engine, licence, at=evening - dt.timedelta(minutes=30),
        rows=[index_bars.ENDPOINT_KEY] * 5, status="done",
    )
    rc, out = run_cli(
        ["--start", str(FIRST), "--end", str(FIRST), "--max-calls", "3", "--apply"], evening
    )
    assert rc == 1 and "refused=index_max_calls_exceeds_remaining" in out
    assert calls == []

    rc, out = run_cli(
        [
            "--start", str(FIRST), "--end", str(FIRST),
            "--codes", ",".join(bench.CODES[:3]),
            "--max-calls", "2", "--apply",
        ],
        evening,
    )
    assert rc == 0 and "mode=apply" in out and "wire_calls=2" in out and "capped=true" in out
    assert len(calls) == 2
    assert _log_count(engine) == 8

    # Remaining is now 0 -> apply refused for unprojected subset with 0 additional calls.
    rc, out = run_cli(
        ["--start", str(FIRST), "--end", str(FIRST), "--codes", ",".join(bench.CODES[:3]), "--apply"],
        evening,
    )
    assert rc == 1 and "refused=index_daily_quota_exhausted" in out
    assert len(calls) == 2

    # Already-projected single code from the previous batch is idempotent even when remaining == 0.
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST), "--codes", bench.CODES[0], "--apply"], evening)
    assert rc == 0 and "wire_calls=0" in out
    assert len(calls) == 2

    # Non-diamond licence is refused with 0 additional calls.
    with engine.begin() as conn:
        conn.execute(
            update(user_data_licences).where(user_data_licences.c.id == licence).values(tier="free")
        )
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST)], evening)
    assert rc == 1 and "refused=index_licence_not_authorised" in out
    with engine.begin() as conn:
        conn.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == licence)
            .values(tier="diamond")
        )

    # Open day mid-session is refused by closed-day gate with 0 calls.
    next_open = FIRST + dt.timedelta(days=3)
    with engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=next_open, is_open=True))
    mid_session = dt.datetime.combine(next_open, dt.time(10, 0), bench.BEIJING)
    rc, out = run_cli(["--start", str(FIRST), "--end", str(FIRST), "--apply"], mid_session)
    assert rc == 1 and "refused=index_backfill_requires_closed_day" in out
    assert len(calls) == 2

    # Default UTC clock fallback and engine_for/install_guard wiring on engine=None.
    assert cli_mod.main(
        ["--start", str(FIRST), "--end", str(FIRST - dt.timedelta(days=1))],
        engine=engine, settings=settings,
    ) == 1
    assert "refused=index_window_invalid" in capsys.readouterr().out
    guard_hits = []
    with monkeypatch.context() as mp:
        mp.setattr(egress, "install_guard", lambda: guard_hits.append("guard"))
        mp.setattr(cli_mod.ingest, "_probe_halt_directory", lambda: guard_hits.append("halt"))
        mp.setattr(cli_mod, "engine_for", lambda *_a, **_k: engine)
        mp.setattr(cli_mod.ingest, "legacy_licence_present", lambda: False)
        mp.setattr(cli_mod.ingest, "master_key_present", lambda: False)
        wired_cfg = Settings(
            _env_file=None, app_env="test",
            database_url="postgresql+psycopg://fictional@127.0.0.1:64731/fictional",
        )
        rc, out = (
            cli_mod.main(
                ["--start", str(FIRST), "--end", str(FIRST), "--codes", ",".join(bench.CODES[:3]), "--apply"],
                engine=None, settings=wired_cfg, clock=lambda: evening,
            ),
            capsys.readouterr().out.strip(),
        )
    assert guard_hits == ["guard", "halt"]
    assert rc == 1 and "refused=index_daily_quota_exhausted" in out

    # Unexpected runtime failure is sanitized without leaking credential/DB details.
    sunday = closed_day + dt.timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=sunday, is_open=False))
    with monkeypatch.context() as mp:
        mp.setattr(
            daily_lists, "credential",
            lambda *_a, **_k: (_ for _ in ()).throw(VaultError("secret-detail")),
        )
        rc, out = run_cli(
            ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
            dt.datetime.combine(sunday, dt.time(19, 0), bench.BEIJING),
        )
    assert rc == 1 and out == "refused=index_bars_backfill_failed"
    assert "secret-detail" not in out
    assert len(calls) == 2


def test_index_bars_backfill_cli_60d_warmup_feeds_index_regime_read(
    db, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    from app.cli import __main__ as cli_main
    from app.reports import index_regime
    from app.schemas.enums import MarketRegime

    engine, _ = db
    cal_path = Path(__file__).resolve().parents[3] / "config/trading_calendar.json"
    open_days = [
        dt.date.fromisoformat(d)
        for d in json.loads(cal_path.read_text())["open_days"]
        if d <= str(FIRST)
    ][-61:]
    assert len(open_days) == 61
    start_day, end_day = open_days[0], open_days[-1]
    closed_run_day = end_day + dt.timedelta(days=1)
    now = dt.datetime.combine(closed_run_day, dt.time(19), bench.BEIJING)
    cal_seen = dt.datetime.combine(start_day, dt.time(8), bench.BEIJING)

    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        conn.execute(update(user_data_licences).values(tier="diamond"))
        all_days = [
            start_day + dt.timedelta(days=n)
            for n in range((closed_run_day - start_day).days + 1)
        ]
        open_set = set(open_days)
        conn.execute(
            insert(trading_calendar),
            [
                {
                    "date": d, "is_open": d in open_set,
                    "source": "reference", "first_seen_at": cal_seen, "fetched_at": cal_seen,
                }
                for d in all_days
            ],
        )
        import uuid as _uuid

        dir_body = [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        dir_key = index_bars.request_key(licence, "initial", LIST_PATH, "")
        dir_at = dt.datetime.combine(end_day, dt.time(17, 16), bench.BEIJING)
        dir_req_id = _uuid.uuid4()
        conn.execute(
            insert(ingest_request_log).values(
                id=dir_req_id,
                requester=bench.KIND,
                priority="P2",
                dataset="index_directory",
                endpoint_key="index_bars.list",
                symbols_count=1,
                dedup_key=dir_key,
                status="done",
                http_status=200,
                licence_id=licence,
                requested_at=dir_at,
                finished_at=dir_at,
            )
        )
        conn.execute(
            insert(raw_payloads).values(
                endpoint=LIST_PATH,
                params_hash=dir_key,
                fetched_at=dir_at,
                body=dir_body,
                body_hash=index_bars._body_hash(dir_body),
                status="ok",
                request_id=dir_req_id,
            )
        )

    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fictional")

    receipt = root / f"{bench.PREFIX}{licence}.json"
    receipt.write_text(json.dumps({
        "kind": bench.KIND, "endpoint": bench.SCOPE,
        "user_id": str(owner), "licence_id": str(licence),
        "not_before": (now - dt.timedelta(hours=2)).isoformat(),
        "expires_at": (now + dt.timedelta(hours=2)).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "fixture",
        "max_calls_per_licence_day": bench.DAILY_CAP,
    }))
    _forge_root_readonly(monkeypatch, receipt)

    # Before backfill, index_regime.read returns no MarketRegime.
    with engine.connect() as conn:
        before_regime = index_regime.read(conn, licence, end_day, now)
    assert before_regime.value is None and before_regime.gap is not None

    calls = []
    send = egress.mairui_get
    history_paths = {index_bars.HISTORY_PATH.format(code=c): c for c in bench.CODES}

    def wire(path, supplied, query="", *, decimal=False):
        assert supplied == "fictional" and decimal
        calls.append((path, query))
        if path == LIST_PATH:
            assert not query
            return 200, [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
        code = history_paths[path]
        assert query == history_query(start_day, end_day)
        return 200, [
            {"t": str(d), "dm": code, **dict.fromkeys("ohlc", str(3000 + i * 5))}
            for i, d in enumerate(open_days)
        ]

    monkeypatch.setattr(
        egress, "mairui_get",
        lambda **kw: daily_lists.daily_bars_seam(send, sender=wire, **kw),
    )

    rc = cli_main.COMMANDS["index-bars-backfill"](
        ["--start", str(start_day), "--end", str(end_day), "--apply"],
        engine=engine, settings=settings, clock=lambda: now,
    )
    out = capsys.readouterr().out.strip()
    assert rc == 0, out
    assert "mode=apply" in out and "wire_calls=1" in out and "capped=false" in out
    assert calls == [(index_bars.HISTORY_PATH.format(code=index_bars.BENCHMARK), history_query(start_day, end_day))]

    # Idempotent replay on the same window sends 0 additional calls.
    rc_replay = cli_main.COMMANDS["index-bars-backfill"](
        ["--start", str(start_day), "--end", str(end_day), "--apply"],
        engine=engine, settings=settings, clock=lambda: now,
    )
    out_replay = capsys.readouterr().out.strip()
    assert rc_replay == 0, out_replay
    assert "wire_calls=0" in out_replay
    assert len(calls) == 1

    with engine.connect() as conn:
        log = ingest_request_log.c
        req_rows = conn.execute(
            select(log.requester, log.status, log.endpoint_key).where(log.licence_id == licence)
        ).all()
        assert len(req_rows) == 2
        assert all(r.requester == bench.KIND and r.status == "done" for r in req_rows)
        projected_at = conn.scalar(
            select(func.max(raw_payloads.c.index_projected_at)).where(
                raw_payloads.c.endpoint == index_bars.HISTORY_PATH
            )
        )
        assert projected_at is not None
        cutoff = max(now, projected_at)
        regime = index_regime.read(conn, licence, end_day, cutoff)

    assert regime.gap is None
    assert regime.value == MarketRegime.UPTREND
    assert regime.sessions == 61 and regime.sessions >= index_regime.MIN_VALID
    assert regime.available_at is not None
    assert regime.received_at is not None
    assert regime.input_hash is not None


def test_index_bars_backfill_cli_codes_subset_and_cold_cache_guards(
    db, tmp_path, monkeypatch, capsys,  # noqa: F811
):
    # 会让它失败的错误实现：放行越界 --codes、放行冷目录或盘历不明日期的发包。
    from app.cli import index_bars_backfill as cli_mod

    engine, _ = db
    closed_day = FIRST + dt.timedelta(days=1)
    uncovered_day = FIRST + dt.timedelta(days=2)
    with engine.begin() as conn:
        owner, licence = seed_owner(conn)
        conn.execute(update(user_data_licences).values(tier="diamond"))
        conn.execute(insert(trading_calendar), [
            {"date": FIRST, "is_open": True},
            {"date": closed_day, "is_open": False},
        ])

    root = tmp_path / "receipts"
    root.mkdir()
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.delenv("MAIRUI_MODE", raising=False)
    settings = Settings(_env_file=None, app_env="test")
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    cache = Mock()
    cache.exists.return_value = False
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: cache)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fictional")

    calls = []
    send = egress.mairui_get
    monkeypatch.setattr(
        egress, "mairui_get",
        lambda **kw: daily_lists.daily_bars_seam(send, sender=lambda *a, **k: calls.append(a), **kw),
    )

    receipt = root / f"{bench.PREFIX}{licence}.json"
    receipt.write_text(json.dumps({
        "kind": bench.KIND, "endpoint": bench.SCOPE,
        "user_id": str(owner), "licence_id": str(licence),
        "not_before": dt.datetime.combine(FIRST, dt.time(), bench.BEIJING).isoformat(),
        "expires_at": dt.datetime.combine(FIRST + dt.timedelta(days=5), dt.time(), bench.BEIJING).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "fixture",
        "max_calls_per_licence_day": bench.DAILY_CAP,
    }))
    _forge_root_readonly(monkeypatch, receipt)
    closed_at = dt.datetime.combine(closed_day, dt.time(19, 0), bench.BEIJING)

    # 1. Cold directory cache is refused with 0 calls.
    assert cli_mod.main(
        ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
        engine=engine, settings=settings, clock=lambda: closed_at,
    ) == 1
    assert "refused=index_directory_cache_cold" in capsys.readouterr().out
    assert calls == []

    # 2. Uncovered calendar date outside protected window is refused with 0 calls.
    uncovered_at = dt.datetime.combine(uncovered_day, dt.time(19, 0), bench.BEIJING)
    assert cli_mod.main(
        ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
        engine=engine, settings=settings, clock=lambda: uncovered_at,
    ) == 1
    assert "refused=index_backfill_calendar_uncovered" in capsys.readouterr().out
    assert calls == []

    # 3. Invalid/unauthorised --codes (empty or outside approved CODES) refused with 0 calls.
    for bad_codes, expected in [(",", "index_codes_invalid"), ("999991.SH", "index_codes_not_authorised")]:
        assert cli_mod.main(
            ["--start", str(FIRST), "--end", str(FIRST), "--codes", bad_codes, "--apply"],
            engine=engine, settings=settings, clock=lambda: closed_at,
        ) == 1
        assert f"refused={expected}" in capsys.readouterr().out
    assert calls == []

    # 4. Cached directory missing requested benchmark code -> both dry-run and apply refuse with 0 calls.
    import uuid as _uuid

    def put_directory(items: list[dict[str, str]], at: dt.datetime) -> None:
        key = index_bars.request_key(licence, "initial", LIST_PATH, "")
        req_id = _uuid.uuid4()
        with engine.begin() as conn:
            conn.execute(
                insert(ingest_request_log).values(
                    id=req_id, requester=bench.KIND, priority="P2", dataset="index_directory",
                    endpoint_key="index_bars.list", symbols_count=1, dedup_key=key,
                    status="done", http_status=200, licence_id=licence,
                    requested_at=at, finished_at=at,
                )
            )
            conn.execute(
                insert(raw_payloads).values(
                    endpoint=LIST_PATH, params_hash=key, fetched_at=at,
                    body=items, body_hash=index_bars._body_hash(items),
                    status="ok", request_id=req_id,
                )
            )

    partial_dir = [
        {"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]}
        for c in bench.CODES if c != index_bars.BENCHMARK
    ]
    put_directory(partial_dir, dt.datetime.combine(FIRST, dt.time(17, 16), bench.BEIJING))
    for extra_args in ([], ["--apply"]):
        assert cli_mod.main(
            ["--start", str(FIRST), "--end", str(FIRST), *extra_args],
            engine=engine, settings=settings, clock=lambda: closed_at,
        ) == 1
        assert "refused=index_directory_cache_cold" in capsys.readouterr().out
    assert calls == []

    # 5. Midnight rollover before wire send (closed->closed, closed->open, closed->uncovered):
    #    wire_allowed() must reject (wire==0) and drop reservation without charging daily quota.
    full_dir = [{"dm": c, "mc": _SIX_NAMES[c], "jys": c[-2:]} for c in bench.CODES]
    put_directory(full_dir, dt.datetime.combine(FIRST, dt.time(17, 17), bench.BEIJING))
    sunday = closed_day + dt.timedelta(days=1)
    monday = closed_day + dt.timedelta(days=2)
    tuesday = closed_day + dt.timedelta(days=3)
    with engine.begin() as conn:
        conn.execute(insert(trading_calendar), [
            {"date": sunday, "is_open": False},
            {"date": monday, "is_open": True},
        ])
    for start_day, next_day in (
        (closed_day, sunday),    # closed -> closed
        (sunday, monday),        # closed -> open
        (tuesday - dt.timedelta(days=1), tuesday),  # open/uncovered boundary check via closed_day
    ):
        if start_day == monday:
            # Test closed -> uncovered using a fresh closed day whose next day is uncovered.
            start_day = closed_day + dt.timedelta(days=4)
            next_day = start_day + dt.timedelta(days=1)
            with engine.begin() as conn:
                conn.execute(insert(trading_calendar).values(date=start_day, is_open=False))
            receipt.write_text(json.dumps({
                "kind": bench.KIND, "endpoint": bench.SCOPE,
                "user_id": str(owner), "licence_id": str(licence),
                "not_before": dt.datetime.combine(FIRST, dt.time(), bench.BEIJING).isoformat(),
                "expires_at": dt.datetime.combine(next_day + dt.timedelta(days=2), dt.time(), bench.BEIJING).isoformat(),
                "quota_basis": "rate_only", "quota_reference": "fixture",
                "max_calls_per_licence_day": bench.DAILY_CAP,
            }))
            _forge_root_readonly(monkeypatch, receipt)
        before_mid = dt.datetime.combine(start_day, dt.time(23, 59, 59), bench.BEIJING)
        after_mid = dt.datetime.combine(next_day, dt.time(0, 0, 1), bench.BEIJING)
        ticks = iter([before_mid, before_mid, before_mid, before_mid])
        rc = cli_mod.main(
            ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
            engine=engine, settings=settings, clock=lambda: next(ticks, after_mid),
        )
        out = capsys.readouterr().out.strip()
        assert rc == 1 and "refused=" in out
        assert calls == []
        with engine.connect() as conn:
            assert bench.daily_used_endpoints(conn, bench._grant(receipt, before_mid), start_day) == []

    # 6. Direct branch coverage for _is_closed_day, _has_cached_directory hash conflict,
    #    _resolve_codes unreadable/missing-endpoint grant, and deferred_reason refusal output.
    with engine.connect() as conn:
        assert cli_mod._is_closed_day(conn, dt.datetime.combine(FIRST, dt.time(19, 0), bench.BEIJING)) is False
    bad_grant = tmp_path / "bad_grant.json"
    bad_grant.write_text("{not-json", encoding="utf-8")
    with pytest.raises(cli_mod.IndexBackfillError, match="index_grant_unavailable"):
        cli_mod._resolve_codes(None, bad_grant)
    narrow_grant = tmp_path / "narrow_grant.json"
    narrow_grant.write_text(json.dumps({"endpoint": LIST_PATH}), encoding="utf-8")
    with pytest.raises(cli_mod.IndexBackfillError, match="index_codes_not_authorised"):
        cli_mod._resolve_codes(None, narrow_grant)
    with engine.begin() as conn:
        conn.execute(update(raw_payloads).where(raw_payloads.c.endpoint == LIST_PATH).values(body_hash="0" * 64))
    assert cli_mod.main(
        ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
        engine=engine, settings=settings, clock=lambda: closed_at,
    ) == 1
    assert "refused=index_receipt_hash_conflict" in capsys.readouterr().out
    # Restore valid directory and trigger deferred_reason via higher-priority P1 pending.
    put_directory(full_dir, dt.datetime.combine(FIRST, dt.time(17, 18), bench.BEIJING))
    real_core = IngestCore(cfg=settings.business.ingest.licences, engine=engine)
    with monkeypatch.context() as mp:
        mp.setattr(runtime, "get_ingest_core", lambda: real_core)
        mp.setattr(real_core.scheduler, "has_pending_before", lambda *_: True)
        assert cli_mod.main(
            ["--start", str(FIRST), "--end", str(FIRST), "--apply"],
            engine=engine, settings=settings, clock=lambda: closed_at,
        ) == 1
    assert "refused=index_reservation_denied" in capsys.readouterr().out
    assert calls == []
