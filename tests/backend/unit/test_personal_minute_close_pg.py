"""Exercise a regular ingest heartbeat with a disposable database and a fictional wire."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Engine, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from tests.backend.unit.test_minute_bars_today import (
    _MAIRUI_GET,
    DAY,
    LICENCE,
    ROW,
    USER,
    block_live_io,
)
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

from app.config import Settings
from app.db.tables.accounts import accounts, holdings, opening_positions
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    minute_bars,
    minute_opening_auctions,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.ingest import daily_lists, egress, runtime, verify_licence
from app.ingest import minute_bars_today as today
from app.ingest import personal_minute_close as close
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.minute_bars_history import expected_slots
from app.ingest.rate_grant import Grant
from app.workers import ingest

from .test_daily_bars_grant_and_trade_date_t_t73b import _forge_root_readonly

NOW = dt.datetime.combine(DAY, dt.time(17, 51), BEIJING)
PUBLIC, OWNED, PENDING = ("600001.SH", "600002.SH", "600003.SH")


def seed(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=USER,
                username="minute_fixture",
                password_hash="unused",
                role="user",
                status="approved",
            )
        )
        conn.execute(
            insert(user_data_licences).values(
                id=LICENCE,
                user_id=USER,
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=LICENCE.bytes,
            )
        )
        conn.execute(insert(trading_calendar).values(date=DAY, is_open=True))
        account = conn.scalar(
            insert(accounts)
            .values(user_id=USER, name="fixture")
            .returning(accounts.c.id)
        )
        conn.execute(
            insert(opening_positions).values(
                account_id=account, security_code=PUBLIC, quantity=1, as_of_date=DAY
            )
        )
        conn.execute(
            insert(holdings).values(
                account_id=account, security_code=PUBLIC, quantity=1
            )
        )
        for code in (PUBLIC, OWNED, PENDING):
            conn.execute(
                insert(securities).values(
                    code=code,
                    type="stock",
                    name="fixture",
                    exchange="SH",
                    listing_status="listed",
                )
            )
            if code != PUBLIC:
                conn.execute(
                    insert(watchlist_items).values(user_id=USER, security_code=code)
                )
        for code, source, licence in (
            (PUBLIC, "tdx_local", None),
            (OWNED, "mairui", LICENCE),
        ):
            conn.execute(
                insert(minute_bars),
                [
                    {
                        "code": code,
                        "source": source,
                        "source_licence_id": licence,
                        "ts": ts,
                        "fetched_at": NOW,
                        "is_final": False,
                        "revision": 0,
                        "open": 10,
                        "low": 9,
                        "high": 11,
                        "close": 10,
                        "amount": 100,
                        "volume": 10,
                    }
                    for ts in expected_slots(DAY)
                ],
            )


def heartbeat(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    *,
    authorized=True,
    at=NOW,
    cap=2,
    before_wire=None,
    receipt_path=None,
    listed=False,
    partial: bool = False,
) -> list[str]:
    block_live_io(monkeypatch, tmp_path)
    grant = Grant(USER, LICENCE, cap, "synthetic-proof")
    if receipt_path is None:
        monkeypatch.setattr(close, "_listed_grant" if listed else "_grant",
                            lambda now: grant if authorized else None)
    else:
        monkeypatch.setattr(close, "LISTED_RECEIPT" if listed else "RECEIPT", receipt_path)
    monkeypatch.setattr(close, "verification_is_offline", lambda: False)
    core = IngestCore(cfg=Settings().business.ingest.licences, engine=engine)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: core)
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(verify_licence, "tick", Mock())
    monkeypatch.setattr(daily_lists, "tick", Mock())
    monkeypatch.setattr(daily_lists, "credential", lambda *args: "")
    if listed:
        monkeypatch.setattr(close, "_history_grant", lambda _: None)
        # Leave any synthetic daily work for the real pre-wire dispatch check.
        monkeypatch.setattr(daily_lists, "daily_bars_seam", Mock())
    redis = Mock()
    redis.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *a, **kw: redis)
    monkeypatch.setattr(
        ingest,
        "dt",
        SimpleNamespace(
            UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: at.astimezone(tz))
        ),
    )
    sends = []

    monkeypatch.setattr(egress, "_operator_redis", lambda *args: redis)

    def fake_wire(path, _secret, _query, *, decimal):
        assert decimal
        sends.append(path)
        if path == today.today_path(PENDING):
            raise egress.WireNetworkError("simulated_lost_response")
        slots = expected_slots(DAY)
        rows = [dict(ROW, t=ts.isoformat()) for ts in (slots[:-1] if partial else slots)]
        rows.append(
            dict(ROW, t=dt.datetime.combine(DAY, dt.time(9, 30), BEIJING).isoformat())
        )
        return 200, rows

    def send(**kw):
        assert (
            kw["priority"].name == ("P2" if listed else "P1")
            and kw["licence_id"] == LICENCE
            and kw["user_id"] == USER
        )
        assert kw["core"] is core and kw["lease"].held
        if before_wire:
            before_wire()
        return _MAIRUI_GET(**kw, transport=fake_wire)

    monkeypatch.setattr(egress, "mairui_get", send)
    settings = SimpleNamespace(
        redis_url="redis://fixture",
        ingest_heartbeat_key="hb",
        ingest_paused_key="pause",
        health_check_timeout_s=1,
        daily_bars_source="mairui" if listed else "off",
        business=SimpleNamespace(
            ingest=SimpleNamespace(heartbeat=SimpleNamespace(ttl_s=60))
        ),
    )
    ingest.write_heartbeat(settings, maintenance=not listed)
    return sends


def verify(engine: Engine) -> None:
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                ingest_request_log.c.status,
                ingest_request_log.c.http_status,
                ingest_request_log.c.finished_at,
            ).where(ingest_request_log.c.requester == close.REQUESTER)
        ).all()
        assert sorted(
            (r.status, r.http_status or 0, bool(r.finished_at)) for r in rows
        ) == [("done", 200, True), ("queued", 0, False)]
        for code, expected in ((PUBLIC, 240), (OWNED, 240), (PENDING, 0)):
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(minute_bars)
                    .where(
                        minute_bars.c.code == code,
                        minute_bars.c.source == "mairui",
                        minute_bars.c.source_licence_id == LICENCE,
                        minute_bars.c.is_final.is_(False),
                        minute_bars.c.fetched_at == NOW,
                    )
                )
                == expected
            )
        assert (
            conn.scalar(select(func.count()).select_from(minute_opening_auctions)) == 1
        )


def test_natural_and_reentry(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    for params in (
        {"authorized": False},
        {"at": NOW.replace(hour=17, minute=30)},
        {"at": NOW.replace(hour=18, minute=0)},
    ):
        assert heartbeat(engine, monkeypatch, tmp_path, **params) == []

    with engine.begin() as conn:
        run = conn.scalar(insert(pipeline_runs).values(kind="daily_batch", run_date=DAY,
            status="running", stats={}).returning(pipeline_runs.c.id))
        item = conn.scalar(insert(outbox).values(pipeline_run_id=run, kind="mairui_daily_bars",
            user_id=USER, trade_date=DAY, batch_kind="daily", batch_seq=0, created_at=NOW,
            source_licence_id=LICENCE, receipt_id=LICENCE, receipt_digest="0"*64, status="pending",
            idempotency_key=f"{USER}:{DAY}:None:daily:0").returning(outbox.c.id))
    assert heartbeat(engine, monkeypatch, tmp_path) == []
    with engine.begin() as conn:
        row = update(outbox).where(outbox.c.id == item)
        conn.execute(row.values(status="running", attempted_at=NOW))
        assert close._routine_due(conn, DAY)
        conn.execute(row.values(status="done", finished_at=NOW))
        assert not close._routine_due(conn, DAY)
        req = conn.scalar(insert(ingest_request_log).values(requester="ingest", priority="P1",
            endpoint_key="daily_bars.history", dedup_key=f"transport:{item}:0:test", licence_id=LICENCE,
            status="failed", requested_at=NOW, finished_at=NOW).returning(ingest_request_log.c.id))
        assert close._routine_due(conn, DAY)
        conn.execute(update(ingest_request_log).where(ingest_request_log.c.id==req)
                     .values(status="done", http_status=200))
        assert not close._routine_due(conn, DAY)
    # The only membership for PUBLIC is its holding. Revoke it after selection
    # and before the shared sender's final gate, then restore the test fixture.
    def position(quantity: int) -> None:
        with engine.begin() as conn:
            conn.execute(
                update(holdings)
                .where(holdings.c.security_code == PUBLIC)
                .values(quantity=quantity)
            )

    assert (
        heartbeat(engine, monkeypatch, tmp_path, before_wire=lambda: position(0)) == []
    )
    position(1)
    assert heartbeat(engine, monkeypatch, tmp_path) == [today.today_path(PUBLIC)]
    assert heartbeat(engine, monkeypatch, tmp_path, cap=1) == []
    assert heartbeat(engine, monkeypatch, tmp_path) == [today.today_path(PENDING)]
    for _ in range(2):
        assert heartbeat(engine, monkeypatch, tmp_path) == []
    verify(engine)


def test_close_grid_quarantines_conflicts_and_preserves_auction() -> None:
    stamp = expected_slots(DAY)[0]
    base = dict(ROW, t=stamp.isoformat())
    auction = dict(ROW, t=stamp.replace(hour=9, minute=30).isoformat())
    bars, rejected = close._strict(
        PUBLIC,
        DAY,
        [
            base,
            base,
            auction,
            dict(base, c=11),
            dict(base, t=stamp.replace(second=1).isoformat()),
        ],
    )
    assert [b.ts.time() for b in bars] == [dt.time(9, 30)]
    assert rejected == 2


def test_heartbeat_requires_current_quota_receipt(request, monkeypatch, tmp_path) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    receipt = tmp_path / "personal-minute-close.json"
    grant = {
        "kind": close.REQUESTER,
        "endpoint": close.ENDPOINT,
        "user_id": str(USER),
        "licence_id": str(LICENCE),
        "not_before": NOW.isoformat(),
        "expires_at": NOW.isoformat(),
        "quota_basis": "rate_only",
        "quota_reference": "fictional-budget",
        "max_calls_per_licence_day": 1,
    }

    def run() -> list[str]:
        return heartbeat(engine, monkeypatch, tmp_path, receipt_path=receipt)

    receipt.write_text(json.dumps(grant))
    _forge_root_readonly(monkeypatch, receipt)
    assert run() == []  # Exclusive expiry is the heartbeat instant.
    grant["expires_at"] = (NOW + dt.timedelta(minutes=1)).isoformat()
    receipt.write_text(json.dumps(grant))
    assert run() == [today.today_path(PUBLIC)]
    assert run() == []  # The same licence-day budget is spent after restart.


def test_listed_idle_heartbeat_yields_at_wire_and_remembers_attempts(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    at = NOW.replace(hour=19)

    def run(**kwargs):
        return heartbeat(engine, monkeypatch, tmp_path, listed=True, at=at, **kwargs)

    # This listed symbol is outside the personal pool; retain the original complete symbol.
    with engine.begin() as conn:
        conn.execute(holdings.delete())
        conn.execute(opening_positions.delete())
        conn.execute(watchlist_items.delete())
        conn.execute(update(securities).where(securities.c.code == PENDING).values(listing_status="delisted"))
    assert run(authorized=False) == []

    def queue_daily():
        with engine.begin() as conn:
            rid = conn.scalar(insert(pipeline_runs).values(kind="daily_batch", run_date=DAY,
                status="running", stats={}).returning(pipeline_runs.c.id))
            conn.execute(insert(outbox).values(pipeline_run_id=rid, kind="mairui_daily_bars",
                user_id=USER, trade_date=DAY, batch_kind="backfill", batch_seq=0, created_at=at,
                source_licence_id=LICENCE, receipt_id=LICENCE, receipt_digest="0"*64,
                status="pending", idempotency_key="fixture-listed-history"))

    assert run(before_wire=queue_daily) == []
    with engine.begin() as conn:
        assert conn.scalar(select(func.count()).select_from(ingest_request_log)) == 0
        conn.execute(update(outbox).values(status="done", finished_at=at))
    assert run() == [today.today_path(PUBLIC)]
    assert run() == []
    with engine.begin() as conn:
        assert close._complete(conn, PUBLIC, LICENCE, expected_slots(DAY), at)
        conn.execute(update(securities).where(securities.c.code == PENDING).values(listing_status="listed"))
    assert run() == [today.today_path(PENDING)]
    assert run() == []
    with engine.connect() as conn:
        assert sorted(conn.execute(select(ingest_request_log.c.status, ingest_request_log.c.priority,
                    ingest_request_log.c.requester))) == [
            ("done", "P2", close.LISTED_REQUESTER), ("queued", "P2", close.LISTED_REQUESTER)]


def test_listed_rate_receipt_leaves_personal_window_intact(request, monkeypatch, tmp_path) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    at = NOW.replace(hour=16)
    receipt = tmp_path / "listed-minute-close.json"
    grant = {
        "kind": close.LISTED_REQUESTER,
        "endpoint": close.ENDPOINT,
        "user_id": str(USER),
        "licence_id": str(LICENCE),
        "not_before": at.isoformat(),
        "expires_at": (NOW + dt.timedelta(hours=4)).isoformat(),
        "quota_basis": "rate_only",
        "quota_reference": "synthetic-rate-only",
        "max_calls_per_licence_day": 1,
    }
    receipt.write_text(json.dumps(grant))
    _forge_root_readonly(monkeypatch, receipt)

    def run():
        return heartbeat(engine, monkeypatch, tmp_path, listed=True, at=at, receipt_path=receipt)

    assert run() == []  # Each remaining gap belongs to the personal scope.
    with engine.begin() as conn:
        conn.execute(holdings.delete())
        conn.execute(opening_positions.delete())
    assert run() == [today.today_path(PUBLIC)]
    assert run() == []
    # The original P1 budget and window still admit its own pending member.
    assert heartbeat(engine, monkeypatch, tmp_path) == [today.today_path(PENDING)]


def test_listed_heartbeat_yields_before_selection_and_resumes_at_next_gap(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    monkeypatch.setattr(close, "_last_logged_yield", {})
    with engine.begin() as conn:
        conn.execute(holdings.delete())
        conn.execute(opening_positions.delete())
        conn.execute(watchlist_items.delete())

    def run(at: dt.time, *, partial: bool = False) -> list[str]:
        return heartbeat(
            engine,
            monkeypatch,
            tmp_path,
            at=dt.datetime.combine(DAY, at, BEIJING),
            listed=True,
            partial=partial,
        )

    assert run(dt.time(16, 59, 59), partial=True) == [today.today_path(PUBLIC)]
    claim = close._claim_id(USER, DAY, PUBLIC)
    until = dt.datetime.combine(DAY, dt.time(17, 45), BEIJING)
    matching = Mock(wraps=close._matching)
    monkeypatch.setattr(close, "_matching", matching)
    log = ingest_request_log.c
    with caplog.at_level(logging.INFO):
        for at in (dt.time(17), dt.time(17, 44, 59)):
            assert run(at) == []
            matching.assert_not_called()
            with engine.connect() as conn:
                assert conn.execute(select(log.id, log.mairui_code)).all() == [
                    (claim, "partial_or_invalid"),
                ]
    assert [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.INFO and close.LISTED_REQUESTER in record.getMessage()
    ] == [f"{close.LISTED_REQUESTER} yielding until {until.isoformat()}"]

    with engine.connect() as conn:
        assert not close._complete(conn, PUBLIC, LICENCE, expected_slots(DAY), until)
    assert run(until.time()) == [today.today_path(OWNED)]
    assert run(until.time()) == []
    with engine.connect() as conn:
        assert set(conn.scalars(select(log.id))) == {claim, close._claim_id(USER, DAY, OWNED)}


def test_matching_interleaves_listed_markets_and_preserves_personal_order(
    request: pytest.FixtureRequest,
) -> None:
    engine = request.getfixturevalue("isolated_pg")
    seed(engine)
    sz_first, sz_second = "000001.SZ", "000002.SZ"
    grant = Grant(USER, LICENCE, 2, "synthetic-proof")
    at = NOW.replace(hour=18)
    with engine.begin() as conn:
        for code in (sz_second, sz_first):
            conn.execute(
                insert(securities).values(
                    code=code, type="stock", name="fixture", exchange="SZ", listing_status="listed"
                )
            )
            conn.execute(insert(watchlist_items).values(user_id=USER, security_code=code))
        listed = (PUBLIC, sz_first, OWNED, sz_second, PENDING)
        personal = (sz_first, sz_second, PUBLIC, OWNED, PENDING)
        assert close._matching(conn, grant, DAY, at, listed=True) == listed
        assert close._matching(conn, grant, DAY, at) == personal


def test_listed_yield_log_extends_and_resets_and_check_failure_stops_tick(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine, core = MagicMock(spec=Engine), Mock()
    core.scheduler.has_pending_before.return_value = False
    grant = Grant(USER, LICENCE, 2, "synthetic-proof")
    monkeypatch.setattr(close, "_listed_grant", Mock(return_value=grant))
    monkeypatch.setattr(close, "_history_grant", Mock(return_value=None))
    monkeypatch.setattr(close, "verification_is_offline", Mock(return_value=False))
    monkeypatch.setattr(close, "_spent", Mock(return_value=(set(), grant.cap)))
    monkeypatch.setattr(close, "_last_logged_yield", {})
    until = NOW + dt.timedelta(seconds=1)
    extended = until + dt.timedelta(minutes=1)
    check = Mock(side_effect=[until, extended - dt.timedelta(seconds=1), extended, None, until])
    monkeypatch.setattr(egress, "_history_yield", check)

    with caplog.at_level(logging.INFO):
        for _ in range(5):
            close.tick(engine, core, clock=lambda: NOW, listed=True)
            check.assert_called_with(engine, NOW)
    assert caplog.messages == [
        f"{close.LISTED_REQUESTER} yielding until {deadline.isoformat()}"
        for deadline in (until, extended, until)
    ]
    engine.connect.assert_called_once()

    check.side_effect = SQLAlchemyError
    with pytest.raises(SQLAlchemyError):
        close.tick(engine, core, clock=lambda: NOW, listed=True)
    engine.connect.assert_called_once()
