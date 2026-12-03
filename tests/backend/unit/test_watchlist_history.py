"""POST, maintenance poll, shared wire and owned readers on an isolated PG and Redis."""

import datetime as dt
import json
import socket
from functools import partial
from types import SimpleNamespace

import pytest
from app.api.v1 import quotes, securities as security_api, watchlist
from app.auth.deps import current_auth, get_engine, get_redis
from app.common.errors import install_exception_handlers
from app.config import Settings, get_settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits as limits, user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars as fetcher, daily_bars_consumer as consumer, egress
from app.ingest import watchlist_history as history
from app.marketdata import owned_daily_read, quotes_read
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit.test_daily_bars_gapfill import (
    CODES,
    LICENCE,
    NOW,
    OWNER,
    RID,
    world,
)  # noqa: F401
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

CALENDAR = tuple(NOW.date() - dt.timedelta(days=i) for i in range(35))
DAYS = sorted(d for d in CALENDAR if d.weekday() < 5)[-20:]


@pytest.fixture
def service(world, monkeypatch):  # noqa: F811
    w = world
    connect = socket.socket.connect

    def loopback_only(sock, address):
        if isinstance(address, tuple):
            assert address[0] in ("127.0.0.1", "::1")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    with w.engine.begin() as conn:
        conn.execute(delete(watchlist_items))
        conn.execute(
            update(user_data_licences).values(
                tier="diamond",
                last_verified_at=NOW - dt.timedelta(days=2),
                expires_on=None,
            )
        )
        conn.execute(update(securities).values(list_date=min(CALENDAR)))
        conn.execute(
            pg_insert(trading_calendar).on_conflict_do_nothing(),
            [{"date": d, "is_open": d.weekday() < 5} for d in CALENDAR],
        )

    receipt = w.root / "authorization.json"
    receipt.write_text(
        json.dumps(
            dict(
                kind=fetcher.KIND,
                user_id=str(OWNER),
                licence_id=str(LICENCE),
                receipt_id=str(RID),
                not_before=w.grant.start.isoformat(),
                expires_at=w.grant.end.isoformat(),
            )
        )
    )
    w.term = w.root / "package-term.json"
    w.package = {
        "licence_id": str(LICENCE),
        "tier": "diamond",
        "verified_at": (NOW - dt.timedelta(days=2)).isoformat(),
        "reference": "synthetic package confirmation",
        "not_before": w.grant.start.isoformat(),
        "expires_at": w.grant.end.isoformat(),
    }
    w.term.write_text(json.dumps(w.package))
    monkeypatch.setattr(history, "PACKAGE_TERM", w.term)
    w.proof = w.root / "quota.json"
    monkeypatch.setattr(history, "QUOTA_RECEIPT", w.proof)
    # Only the privilege check is injected. Parse and validate the real grant on every use.
    monkeypatch.setattr(
        fetcher,
        "_receipt_permission_ok",
        lambda path: path in (receipt, w.proof, w.term) and path.is_file(),
    )
    monkeypatch.setattr(
        fetcher,
        "read_daily_bars_grant",
        partial(fetcher.read_daily_bars_grant, receipt),
    )
    w.receipt = receipt
    original = egress.mairui_get.func

    def wire(path, secret, query, *, decimal):
        assert decimal and path == fetcher.history_path(CODES[0])
        start, end = [
            dt.date.fromisoformat(x.split("=")[1]) for x in query[1:].split("&")
        ]
        w.calls.append((start, end))
        return 200, [
            {
                "t": day.isoformat(),
                "o": 8,
                "h": 8,
                "l": 8,
                "c": 8,
                "pc": 8,
                "v": 1,
                "a": 8,
                "sf": 0,
            }
            for day in reversed(DAYS)
            if start <= day <= end
        ]

    monkeypatch.setattr(egress, "mairui_get", partial(original, transport=wire))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: NOW)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(watchlist, "dt", SimpleNamespace(datetime=Clock, UTC=dt.UTC))
    monkeypatch.setattr(
        quotes_read,
        "dt",
        SimpleNamespace(
            datetime=Clock, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC
        ),
    )
    app = FastAPI()
    for module in (watchlist, quotes, security_api):
        app.include_router(module.router)
    install_exception_handlers(app)
    app.dependency_overrides.update(
        {
            current_auth: lambda: SimpleNamespace(user_id=OWNER),
            get_engine: lambda: w.engine,
            get_redis: lambda: w.client,
            get_settings: lambda: Settings(_env_file=None),
        }
    )
    with TestClient(app) as w.api:
        yield w


def tick(w, scan=True):
    return consumer.tick(
        w.engine,
        clock=lambda: w.stamp,
        stop=w.root / "STOP",
        halt=w.root / "listed-halt",
        paused_check=lambda: bool(w.client.exists(w.key)),
        scan_watchlist=scan,
        yield_history=True,
        transport=fetcher.MairuiDailyBarsSource(secret_loader=lambda *_: ""),
    )


def scan(w):
    with w.engine.begin() as conn:
        return history.scan(
            conn,
            w.stamp,
            grant_reader=None,
            stop=w.root / "STOP",
            halt=w.root / "listed-halt",
            paused=lambda: bool(w.client.exists(w.key)),
        )


def add(w):
    return w.api.post("/watchlist", json={"security_code": CODES[0]}).status_code


def bars(w):
    return w.api.get(f"/securities/{CODES[0]}/bars?freq=d&adjust=none").json()["items"]


def test_later_post_readd_restart_and_readback(service):
    w = service
    assert tick(w) == 0 and not bars(w)
    assert add(w) == 201 and add(w) == 409
    with w.engine.connect() as conn:
        assert conn.scalar(select(watchlist_items.c.added_at)) == NOW
        assert conn.scalar(select(func.count()).select_from(outbox)) == 0
    assert scan(w) == 1
    # Without an explicit scan request the shared-queue tick leaves a pending watchlist intent alone.
    assert tick(w, scan=False) == 0 and w.calls == [] and scan(w) == 0
    w.client.set(w.key, "1")
    assert tick(w) == 0 and w.calls == []
    w.client.delete(w.key)
    assert w.api.delete(f"/watchlist/{CODES[0]}").status_code == 204
    assert scan(w) == tick(w) == 0 and w.calls == []
    assert add(w) == 201
    w.engine.dispose()
    assert scan(w) == 0 and tick(w) == 1
    assert w.calls == [(DAYS[-8], DAYS[-1])]
    assert len(bars(w)) == 8
    quote = w.api.get("/quotes", params={"codes": CODES[0]}).json()["items"][0]
    assert float(quote["price"]) == 8 and quote["t"].startswith(str(DAYS[-1]))
    assert tick(w) == tick(w) == 1 and tick(w) == 0
    assert len(bars(w)) == 20 and len(w.calls) == 3
    with w.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(outbox)) == 3
        assert set(conn.scalars(select(daily_bars.c.code))) == {CODES[0]}


def test_diamond_requires_current_grant_and_its_own_confirmed_package(service):
    w = service
    assert add(w) == 201
    w.term.unlink()
    assert scan(w) == 0
    for invalid in (
        {"licence_id": str(RID)},
        {"tier": "free"},
        {"reference": " "},
        {"verified_at": (NOW + dt.timedelta(seconds=1)).isoformat()},
        {"not_before": (NOW + dt.timedelta(seconds=1)).isoformat()},
        {"expires_at": NOW.isoformat()},
        {"expires_at": NOW.replace(tzinfo=None).isoformat()},
    ):
        w.term.write_text(json.dumps(w.package | invalid))
        assert scan(w) == 0
    w.term.write_text(json.dumps(w.package))
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(expires_on=NOW.date()-dt.timedelta(days=1)))
    assert scan(w) == 0
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(expires_on=None))
    assert scan(w) == 1
    w.term.write_text(json.dumps(w.package | {"expires_at": NOW.isoformat()}))
    assert tick(w) == 0 and not w.calls
    w.term.write_text(json.dumps(w.package))
    previous = w.receipt.read_text()
    w.receipt.write_text("{}")
    assert tick(w) == 0 and not w.calls
    w.receipt.write_text(previous)
    assert tick(w) == 1 and len(w.calls) == 1


def test_quota_missing_or_consumed_by_another_job_blocks_pending_work(service):
    w = service
    assert add(w) == 201
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(tier="free"))
        conn.execute(insert(limits).values(scope=f"licence:{LICENCE}", quota_units=10))
    assert tick(w) == 0 and not w.calls
    grant = fetcher.read_daily_bars_grant(now=NOW, user_id=OWNER)
    evidence = {
        "grant_digest": grant.digest,
        "tier": "free",
        "reference": "synthetic",
        "remaining": 1,
        "quota_units": 10,
        "observed_at": NOW.isoformat(),
    }
    for invalid in (
        {"tier": "diamond"},
        {"remaining": True},
        {"grant_digest": "other"},
        {"observed_at": (NOW - dt.timedelta(days=1)).isoformat()},
        {"quota_units": 12},
    ):
        w.proof.write_text(json.dumps(evidence | invalid))
        assert scan(w) == 0
    w.proof.write_text(json.dumps(evidence))
    assert scan(w) == 1
    with w.engine.begin() as conn:
        conn.execute(update(limits).values(quota_units=11))
    assert tick(w) == 0 and w.calls == []
    w.proof.write_text(json.dumps(evidence | {"quota_units": 11}))
    assert tick(w) == 1 and tick(w) == 0 and len(w.calls) == 1


def test_unknown_prior_request_and_verified_suspension(service):
    from app.marketdata.daily_bars_outbox import enqueue

    w = service
    assert add(w) == 201
    with w.engine.begin() as conn:
        assert enqueue(
            conn,
            user_id=OWNER,
            trade_date=DAYS[-1],
            codes=CODES[:1],
            batch_kind="backfill",
            window_trading_days=1,
            now=NOW,
        )
        conn.execute(
            update(outbox).values(
                status="done", attempted_at=NOW, idempotency_key="old-unknown"
            )
        )
        conn.execute(update(pipeline_runs).values(stats={"reserved": 1}))
        conn.execute(
            insert(daily_bars).values(
                code=CODES[0],
                trade_date=DAYS[-2],
                adj_type="none",
                source="mairui",
                source_licence_id=LICENCE,
                is_suspended=True,
                fetched_at=NOW,
            )
        )
    assert tick(w) == 1 and w.calls == [(DAYS[-10], DAYS[-3])]
    assert tick(w) == tick(w) == 1 and tick(w) == 0
    assert len(w.calls) == 3 and all(end < DAYS[-2] for _, end in w.calls)


def test_concurrent_discovery_and_withdrawal_after_reservation(service, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    w = service
    assert add(w) == 201
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(scan, [w, w])) == [0, 1]
    original = consumer.multi.held
    withdrew = []

    def withdraw_after_reservation(conn, now, halt, paused):
        if not withdrew and conn.scalar(select(outbox.c.attempted_at)) is not None:
            assert w.api.delete(f"/watchlist/{CODES[0]}").status_code == 204
            withdrew.append(True)
        return original(conn, now, halt, paused)

    monkeypatch.setattr(consumer.multi, "held", withdraw_after_reservation)
    tick(w)
    assert withdrew == [True] and w.calls == []
    with w.engine.connect() as conn:
        row = conn.execute(
            select(
                outbox.c.status, outbox.c.attempted_at, pipeline_runs.c.stats
            ).join_from(outbox, pipeline_runs)
        ).one()
        assert (
            row.status == "pending"
            and row.attempted_at is None
            and row.stats["reserved"] == 0
        )
        assert not conn.scalar(select(func.sum(limits.c.http_attempts)))
    assert add(w) == 201 and tick(w) == 1 and len(w.calls) == 1


def test_calendar_hole_priority_and_revoked_grant(service):
    from app.ingest import runtime
    from app.ingest.state import Priority

    w = service
    assert add(w) == 201
    with w.engine.begin() as conn:
        assert history.sessions(conn, NOW.replace(hour=17, minute=44))[-1] == DAYS[-2]
        weekend = next(d for d in CALENDAR if d.weekday() == 5)
        conn.execute(delete(trading_calendar).where(trading_calendar.c.date == weekend))
    assert scan(w) == 0
    with w.engine.begin() as conn:
        conn.execute(insert(trading_calendar).values(date=weekend, is_open=False))
    core = runtime.get_ingest_core()
    core.scheduler.submit(LICENCE, Priority.P0, object())
    assert tick(w) == 0
    core.scheduler.drop_licence(LICENCE)
    assert scan(w) == 1
    original = w.receipt.read_bytes()
    w.receipt.write_text("{}")
    assert tick(w) == 0 and not w.calls
    w.receipt.write_bytes(original)
    assert tick(w) == 1 and len(w.calls) == 1


def test_delisting_after_enqueue_and_other_owners_authorization(service):
    w = service
    assert add(w) == 201
    raw = json.loads(w.receipt.read_bytes())
    w.receipt.write_text(json.dumps(raw | {"user_id": str(RID)}))
    assert tick(w) == 0 and w.calls == []
    w.receipt.write_text(json.dumps(raw))
    assert scan(w) == 1
    with w.engine.begin() as conn:
        conn.execute(
            update(securities)
            .where(securities.c.code == CODES[0])
            .values(listing_status="delisted")
        )
    assert scan(w) == tick(w) == 0 and w.calls == []


@pytest.mark.parametrize("maintenance", [False, True])
def test_worker_leaves_watchlist_discovery_unwired(monkeypatch, maintenance):
    from unittest.mock import Mock

    from app.ingest import daily_lists, runtime, verify_licence
    from app.workers import ingest as worker

    engine, client, poll = Mock(), Mock(), Mock()
    settings = Mock(daily_bars_source="mairui", realtime_quotes_source="off")
    client.exists.return_value = False
    monkeypatch.setattr(worker.redis.Redis, "from_url", lambda *a, **kw: client)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=engine))
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    monkeypatch.setattr(verify_licence, "tick", Mock())
    monkeypatch.setattr(consumer, "wake_delayed", Mock())
    monkeypatch.setattr(consumer, "tick", poll)
    worker.write_heartbeat(settings, maintenance=maintenance)
    poll.assert_called_once()
    # Alone this draft must not enable watchlist discovery on the shared-queue heartbeat.
    assert "scan_watchlist" not in poll.call_args.kwargs
    assert isinstance(poll.call_args.kwargs["transport"], fetcher.MairuiDailyBarsSource)
