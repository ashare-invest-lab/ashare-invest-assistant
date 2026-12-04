"""Two open sessions, the registered worker, and synthetic upstream traffic only."""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace
from unittest.mock import Mock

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
                return 200, [dict(dm=BENCHMARK, mc="虚构基准", jys="SH")]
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
