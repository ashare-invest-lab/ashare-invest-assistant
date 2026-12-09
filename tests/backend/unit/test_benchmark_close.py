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
    w.stamp = w.stamp.replace(minute=20)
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
    w.stamp = w.stamp.replace(minute=20)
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
    w.stamp = w.stamp.replace(minute=29, second=59)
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
    w.stamp = w.stamp.replace(minute=20)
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
    w.stamp = w.stamp.replace(minute=29, second=59)
    w.issue_index()
    w.before_index_reply = lambda: setattr(w, "stamp", w.stamp + dt.timedelta(seconds=2))
    w.heartbeat()
    assert len(w.index_hits) == 2 and w.index_hits[-1][1].time() == dt.time(17, 29, 59)
    cutoff = w.stamp.replace(second=0)
    assert w.price(cutoff) is None and w.price(w.stamp) == "12"
    with w.engine.connect() as c:
        assert c.scalar(select(index_daily_bar_versions.c.seen_at)) == w.stamp
