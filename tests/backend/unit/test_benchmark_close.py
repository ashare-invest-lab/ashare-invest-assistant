"""Two open sessions, the registered worker, and synthetic upstream traffic only."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.aggregates.models import MarketClock
from app.config import Settings
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    index_daily_bar_versions,
    raw_payloads,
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
from app.schemas.enums import MarketSession
from app.workers import ingest
from sqlalchemy import insert, select, update

from tests.backend.unit.test_daily_bars_grant_and_trade_date_t_t73b import (
    _forge_root_readonly,
)
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import (
    read_three_entries,
    seed_owner,
)
from tests.backend.unit.test_index_bars import db  # noqa: F401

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
                    max_calls_per_licence_day=2,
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
    monkeypatch.setattr(bench, "ROOT", root)
    monkeypatch.setattr(bench, "BENCHMARK", target)
    monkeypatch.setattr(bench, "SCOPE", f"{LIST_PATH},{history_path}")
    monkeypatch.setattr(index_bars, "APPROVED", (target,))
    receipt = root / f"{bench.PREFIX}{licence}.json"
    receipt.write_text(json.dumps({
        "kind": bench.KIND, "endpoint": bench.SCOPE, "user_id": str(owner), "licence_id": str(licence),
        "not_before": (now - dt.timedelta(hours=1)).isoformat(),
        "expires_at": (now + dt.timedelta(hours=1)).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "fixture", "max_calls_per_licence_day": 2,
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
