"""One historical wire from the existing heartbeat, using synthetic rows and a local ledger."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.config import Settings
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import (
    daily_bars,
    master_runs,
    minute_bars,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log as calls
from app.db.tables.users import users
from app.ingest import daily_lists, egress, runtime
from app.ingest import minute_bars_history as history
from app.ingest import minute_bars_today as today
from app.ingest import personal_minute_close as close
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.state import Priority
from app.marketdata import owned_daily_read
from app.marketdata.bars_read import BarsQuery
from app.workers import ingest
from sqlalchemy import insert, select, update

from tests.backend.unit.test_daily_bars_grant_and_trade_date_t_t73b import (
    _forge_root_readonly,
)
from tests.backend.unit.test_minute_bars_today import _MAIRUI_GET, LICENCE, ROW, USER
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

DAY = dt.date(2026, 12, 4)
FRIDAY = dt.datetime.combine(DAY, dt.time(23, 59, 50), BEIJING)
SATURDAY = FRIDAY + dt.timedelta(seconds=11)
SUNDAY = SATURDAY + dt.timedelta(days=1)
MONDAY = SATURDAY + dt.timedelta(days=2)
GRID = history.expected_slots(DAY)
CODES = tuple(f"68999{i}.SH" for i in range(7))
FULL, SUSPENDED, PAID, UNKNOWN, MANUAL, GAP, NEXT = CODES
OTHER, OTHER_LICENCE = uuid.UUID(int=21), uuid.UUID(int=22)


@pytest.fixture
def case(request, monkeypatch, tmp_path):
    engine = request.getfixturevalue("isolated_pg")
    core = IngestCore(cfg=Settings().business.ingest.licences, engine=engine)
    state = SimpleNamespace(now=SATURDAY, wires=[], before=None, reply=None)
    state.core = core
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: state.core)
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(ingest, "dt", SimpleNamespace(
        UTC=dt.UTC, datetime=SimpleNamespace(now=lambda tz: state.now.astimezone(tz)),
    ))
    monkeypatch.setattr(owned_daily_read, "_now", lambda: state.now)
    for module, name in ((daily_lists, "STOP"), (daily_lists, "HALT"),
                         (today.daily_bars, "ROUTINE_HALT")):
        monkeypatch.setattr(module, name, tmp_path / name)
    monkeypatch.setattr(daily_lists, "credential", lambda *args: "fixture")
    monkeypatch.setattr(close, "verification_is_offline", lambda: False)
    monkeypatch.setattr(close, "LISTED_RECEIPT", tmp_path / "absent-today")
    receipt = tmp_path / "listed-minute-history.json"
    monkeypatch.setattr(close, "LISTED_HISTORY_RECEIPT", receipt)
    state.scope = {
        "kind": close.HISTORY_REQUESTER, "endpoint": close.HISTORY_ENDPOINT,
        "user_id": str(USER), "licence_id": str(LICENCE),
        "not_before": FRIDAY.isoformat(), "expires_at": (MONDAY + dt.timedelta(days=1)).isoformat(),
        "quota_basis": "rate_only", "quota_reference": "synthetic-pro-history",
        "max_calls_per_licence_day": 1, "trade_date": DAY.isoformat(), "max_calls_total": 1,
        "listed_codes_sha256": hashlib.sha256(json.dumps(CODES, separators=(",", ":")).encode()).hexdigest(),
        "manual_attempts": [MANUAL],
    }
    def install(**fields):
        receipt.write_text(json.dumps({**state.scope, **fields}))

    install()
    _forge_root_readonly(monkeypatch, receipt)
    settings = SimpleNamespace(
        redis_url=os.environ.get("AIA_TEST_REDIS_URL", "redis://fixture"),
        ingest_heartbeat_key="hb", ingest_paused_key="pause", health_check_timeout_s=2,
        daily_bars_source="mairui",
        business=SimpleNamespace(ingest=SimpleNamespace(heartbeat=SimpleNamespace(ttl_s=60))),
    )
    if "AIA_TEST_REDIS_URL" not in os.environ:
        client = Mock()
        client.exists.return_value = False
        backoffs = {}
        client.get.side_effect = backoffs.get
        def save_backoff(key, value, **kwargs):
            backoffs[key] = str(value).encode()
            return True

        client.set.side_effect = save_backoff
        monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *args, **kwargs: client)
        monkeypatch.setattr(egress, "_operator_redis", lambda *args: client)
    monkeypatch.setattr(egress, "get_settings", lambda: settings)
    with engine.begin() as conn:
        for owner, lic in ((USER, LICENCE), (OTHER, OTHER_LICENCE)):
            conn.execute(insert(users).values(id=owner, username=f"fixture_{owner.int}",
                                              password_hash="unused", role="user", status="approved"))
            conn.execute(insert(user_data_licences).values(id=lic, user_id=owner, status="active",
                         tier="diamond", seal_key_version=1, ciphertext=b"", licence_hmac=lic.bytes))
        conn.execute(insert(trading_calendar), [
            {"date": at.date(), "is_open": at in (FRIDAY, MONDAY)}
            for at in (FRIDAY, SATURDAY, SUNDAY, MONDAY)
        ])
        conn.execute(insert(securities).values(type="stock", name="synthetic", exchange="SH",
                     listing_status="listed", list_date=DAY), [{"code": code} for code in CODES])
        for code, lic in ((FULL, LICENCE), (GAP, LICENCE), (GAP, OTHER_LICENCE)):
            grid = GRID[:-1] if (code, lic) == (GAP, LICENCE) else GRID
            conn.execute(insert(minute_bars).values(code=code, source="mairui", source_licence_id=lic,
                         fetched_at=FRIDAY, is_final=False, revision=0, open=10, high=11, low=9,
                         close=10, amount=100, volume=10), [{"ts": ts} for ts in grid])
        for code, lic in ((SUSPENDED, LICENCE), (GAP, OTHER_LICENCE)):
            conn.execute(insert(daily_bars).values(code=code, source="mairui", source_licence_id=lic,
                         trade_date=DAY, fetched_at=FRIDAY, is_suspended=True))
        for code, status, http, requester in ((PAID, "failed", 200, close.LISTED_REQUESTER),
                                              (UNKNOWN, "queued", None, close.REQUESTER)):
            conn.execute(insert(calls).values(id=close._claim_id(USER, DAY, code), status=status,
                         endpoint_key=close.ENDPOINT, priority="P1", http_status=http,
                         requester=requester, licence_id=LICENCE, requested_at=FRIDAY,
                         finished_at=FRIDAY if http else None,
                         mairui_code="partial_or_invalid" if http else None))

    def wire(path, _secret, query, *, decimal):
        assert decimal
        state.wires.append((path, query))
        if state.reply is not None:
            return state.reply()
        return 200, [dict(ROW, t=ts.isoformat()) for ts in GRID]

    def send(**kwargs):
        assert kwargs["lease"].held and kwargs["priority"] == Priority.P2
        if state.before:
            state.before()
        return _MAIRUI_GET(**kwargs, transport=wire)

    monkeypatch.setattr(egress, "mairui_get", send)
    reader = owned_daily_read.OwnedDailyBarsReader(engine, market_rules=Settings().business.market_rules)
    state.read = lambda owner, code: reader.read(owner, code, BarsQuery("1m", "none", DAY, DAY, None, 500))["items"]
    state.run = lambda: ingest.write_heartbeat(settings, maintenance=False)
    def ledger():
        with engine.connect() as conn:
            return conn.execute(select(calls.c.id, calls.c.status, calls.c.mairui_code, calls.c.http_status,
                                       calls.c.priority).where(calls.c.requester == close.HISTORY_REQUESTER)).all()

    state.ledger, state.engine, state.core = ledger, engine, core
    state.install, state.receipt = install, receipt
    state.redis_client = ingest.redis.Redis.from_url(settings.redis_url)
    return state


def test_weekend_heartbeat_read_and_spend(case):
    case.now = FRIDAY
    case.run()
    assert not case.wires
    assert len(case.read(USER, GAP)) == 239
    case.now = SATURDAY
    for _ in range(2):
        case.run()
    assert case.wires == [(history.history_path(GAP), "?st=20261204093001&et=20261204150000")]
    assert case.ledger() == [(close._claim_id(USER, DAY, GAP), "done", "complete", 200, "P2")]
    assert len(case.read(USER, GAP)) == len(case.read(USER, FULL)) == 240
    with case.engine.connect() as conn:
        assert list(conn.scalars(select(minute_bars.c.ts).where(
            minute_bars.c.source_licence_id == LICENCE, minute_bars.c.fetched_at == SATURDAY,
        ))) == [GRID[-1]]
    case.now = FRIDAY
    assert len(case.read(USER, GAP)) == 239
    case.now = SUNDAY
    case.run()
    assert len(case.wires) == 1  # Absolute cap survives midnight, unlike the daily cap.
    case.install(max_calls_total=2)
    case.run()
    assert case.wires[-1][0] == history.history_path(NEXT)
    assert len(case.read(USER, NEXT)) == 240 and case.read(OTHER, NEXT) == []


@pytest.mark.parametrize("result", ["empty", "unknown", "incomplete", "revoked", "upstream_103", "http_429"])
def test_history_spent_outcomes_survive_reentry(case, result):
    def reply():
        if result == "unknown":
            return 0, None
        if result == "incomplete":
            raise egress.IncompleteResponseError()
        if result == "upstream_103":
            return 200, {"code": 103}
        if result == "http_429":
            return 429, None
        if result == "revoked":
            case.receipt.unlink()
            return 200, [dict(ROW, t=GRID[-1].isoformat())]
        return 200, []

    case.reply = reply
    case.run()
    case.install(max_calls_total=2)
    case.run()
    case.now = SUNDAY
    case.run()
    assert case.wires.count((history.history_path(GAP), "?st=20261204093001&et=20261204150000")) == 1
    assert len(case.read(USER, GAP)) == 239
    expected = {
        "empty": ("failed", "partial_or_invalid", 200),
        "unknown": ("queued", None, None),
        "incomplete": ("queued", None, None),
        "revoked": ("failed", "scope_changed", 200),
        "upstream_103": ("failed", "ip_limited", 200),
        "http_429": ("failed", "ip_limited", 429),
    }
    row = next(row for row in case.ledger() if row.id == close._claim_id(USER, DAY, GAP))
    assert (row.status, row.mairui_code, row.http_status) == expected[result]
    if result != "empty":
        assert len(case.wires) == 1


def test_history_network_exit_retains_debit_but_next_code_can_continue(case):
    case.install(max_calls_per_licence_day=2, max_calls_total=2)

    def lose_reply():
        raise egress.WireNetworkError("uncertain_network_result")

    case.reply = lose_reply
    case.run()
    with case.engine.connect() as conn:
        failed = conn.execute(select(calls.c.status, calls.c.mairui_code, calls.c.http_status,
                                     calls.c.finished_at).where(calls.c.id == close._claim_id(USER, DAY, GAP))).one()
        assert failed[:3] == ("failed", "network_result_unconfirmed", None)
        assert failed.finished_at == SATURDAY
        assert conn.scalar(select(user_data_licences.c.paused_until).where(
            user_data_licences.c.id == LICENCE,
        )) is None
        assert conn.scalar(select(mairui_egress_limits.c.paused_until).where(
            mairui_egress_limits.c.scope == "provider",
        )) is None

    case.reply = None
    until = case.core.state(LICENCE).backoff_until
    assert until is not None
    case.core = IngestCore(cfg=case.core.cfg, engine=case.engine)
    case.now = SATURDAY + dt.timedelta(milliseconds=20)
    case.run()
    assert len(case.wires) == 1
    case.now = until
    case.run()
    assert len(case.wires) == 2
    case.now = SUNDAY
    case.run()
    case.run()
    assert [path for path, _ in case.wires] == [
        history.history_path(GAP), history.history_path(NEXT),
    ]
    assert len(case.read(USER, GAP)) == 239
    assert len(case.read(USER, NEXT)) == 240
    with case.engine.connect() as conn:
        assert conn.execute(select(mairui_egress_limits.c.http_attempts, mairui_egress_limits.c.quota_units)
                            .where(mairui_egress_limits.c.scope == "provider")).one() == (2, 2)


def test_history_network_exit_with_failed_backoff_write_keeps_original_stop(case, monkeypatch):
    case.install(max_calls_per_licence_day=2, max_calls_total=2)

    def lose_reply():
        raise egress.WireNetworkError("uncertain_network_result")

    if "AIA_TEST_REDIS_URL" in os.environ:
        redis_type = type(case.redis_client)
        set_value = redis_type.set

        def reject_backoff(client, key, *args, **kwargs):
            if key.startswith(f"ingest:{close.HISTORY_REQUESTER}:backoff:"):
                return False
            return set_value(client, key, *args, **kwargs)

        monkeypatch.setattr(redis_type, "set", reject_backoff)
    else:
        case.redis_client.set.side_effect = None
        case.redis_client.set.return_value = False
    case.reply = lose_reply
    case.run()
    case.reply = None
    case.now = SUNDAY
    case.run()
    assert case.ledger() == [(close._claim_id(USER, DAY, GAP), "queued", None, None, "P2")]
    assert len(case.wires) == 1


def test_history_network_terminal_from_previous_run_with_expired_backoff(case):
    case.install(max_calls_per_licence_day=2, max_calls_total=2)
    with case.engine.begin() as conn:
        conn.execute(calls.insert().values(
            id=close._claim_id(USER, DAY, GAP), requested_at=SATURDAY,
            finished_at=SATURDAY, requester=close.HISTORY_REQUESTER,
            endpoint_key=close.HISTORY_ENDPOINT, priority="P2", licence_id=LICENCE,
            dedup_key=DAY.isoformat(), status="failed", mairui_code="network_result_unconfirmed",
        ))
    case.now = SUNDAY
    case.run()
    case.run()
    assert [path for path, _ in case.wires] == [history.history_path(NEXT)]
    assert len(case.read(USER, GAP)) == 239


def test_gates_before_paid_wire(case):
    for fields in ({"endpoint": close.ENDPOINT}, {"licence_id": str(OTHER_LICENCE)},
                   {"listed_codes_sha256": "0" * 64}, {"trade_date": SATURDAY.date().isoformat()},
                   {"manual_attempts": [MANUAL, GAP, NEXT]}, {"expires_at": SATURDAY.isoformat()}):
        case.install(**fields)
        case.run()
    case.install()
    for priority in (Priority.P0, Priority.P1):
        case.core.scheduler.submit(LICENCE, priority, object())
        case.run()
        case.core.scheduler.drop_licence(LICENCE)
    for gate in (daily_lists.STOP, today.daily_bars.ROUTINE_HALT):
        gate.touch()
        case.run()
        gate.unlink()
    with case.engine.begin() as conn:
        stop = conn.scalar(insert(master_runs).values(
            trigger="manual", stats={"task": today.daily_delivery.KIND, "upstream_halted": True},
        ).returning(master_runs.c.id))
    case.run()
    with case.engine.begin() as conn:
        conn.execute(master_runs.delete().where(master_runs.c.id == stop))
    case.before = case.receipt.unlink
    case.run()
    case.before = None
    case.install()
    case.now = MONDAY.replace(hour=15)
    case.run()
    case.now = SUNDAY
    with case.engine.begin() as conn:
        conn.execute(trading_calendar.delete().where(trading_calendar.c.date == SATURDAY.date()))
    case.run()
    assert case.wires == [] and case.ledger() == []


@pytest.mark.parametrize("change", ["remove", "expire", "licence"])
def test_history_authorization_at_last_wire_boundary(case, monkeypatch, change):
    original = egress.pacing.mark_wire
    expiry = SATURDAY + dt.timedelta(seconds=5)
    case.install(expires_at=expiry.isoformat())
    reserved = []

    def mark_then_revoke(engine, slot):
        original(engine, slot)
        reserved.append((case.ledger()[0].status, len(case.wires)))
        if change == "remove":
            case.receipt.unlink()
        elif change == "expire":
            case.now = expiry
        else:
            with engine.begin() as conn:
                conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                             .values(status="paused_by_admin"))

    with monkeypatch.context() as temporary:
        temporary.setattr(egress.pacing, "mark_wire", mark_then_revoke)
        case.run()
    assert reserved == [("queued", 0)] and case.wires == []
    assert case.ledger() == [
        (close._claim_id(USER, DAY, GAP), "dropped", "wire_authorization_denied", None, "P2")
    ]
    with case.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == LICENCE)
                     .values(status="active"))
    case.now = expiry + dt.timedelta(seconds=5)
    case.install()
    _forge_root_readonly(monkeypatch, case.receipt)
    assert len(case.read(USER, GAP)) == 239
    case.run()
    assert case.wires == [(history.history_path(GAP), "?st=20261204093001&et=20261204150000")]
    assert len(case.read(USER, GAP)) == 240


def test_opening_auction_starts_after_reservation(case, monkeypatch):
    case.now = MONDAY.replace(hour=9, minute=14, second=59)
    mark = egress.pacing.mark_wire
    reserved = []

    def opening(engine, slot):
        mark(engine, slot)
        reserved.append(case.ledger()[0].status)
        case.now = MONDAY.replace(hour=9, minute=15, second=0)

    monkeypatch.setattr(egress.pacing, "mark_wire", opening)
    case.run()
    assert reserved == ["queued"] and case.wires == []
    assert case.ledger()[0].status == "dropped"


def test_optional_amount_preserves_observed_price_and_volume(case):
    case.install(manual_attempts=[MANUAL, GAP])
    case.reply = lambda: (200, [
        {"t": ts.isoformat(), "o": 11, "h": 12, "l": 10, "c": 11, "v": 12345} for ts in GRID
    ])
    case.run()
    assert case.ledger() == [
        (close._claim_id(USER, DAY, NEXT), "done", "complete_amount_missing", 200, "P2")
    ]
    rows = case.read(USER, NEXT)
    assert len(rows) == 240 and all(row["amount"] is None for row in rows)
    with case.engine.begin() as conn:
        b = minute_bars.c
        assert len(conn.scalars(select(b.ts).where(
            b.code == NEXT, b.source_licence_id == LICENCE, b.volume == 12345, b.amount.is_(None),
        )).all()) == 240
        # Independently arrived OHLCV without amounts also consumes no history call.
        conn.execute(update(minute_bars).where(b.code == FULL, b.source_licence_id == LICENCE)
                     .values(amount=None))
    case.install(manual_attempts=[MANUAL, GAP], max_calls_total=2, max_calls_per_licence_day=2)
    case.run()
    assert len(case.wires) == 1
