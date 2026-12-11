"""Offline CLI to disposable PG. The income probe substitutes only the vault and HTTP wire."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
from app.cli import __main__ as cli
from app.config import Settings
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import daily_bars, ex_rights_events, raw_payloads
from app.db.tables.ops import ingest_request_log
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars as fetcher
from app.ingest.adjusted_jnfh_package import (
    latest_verified_jnfh_package,
    reconcile_bars,
)
from app.ingest.rate_grant import Grant
from sqlalchemy import event, insert, select, update

from tests.backend.unit.test_income_statement_raw_pg import (
    DAY,
    OTHER,
    START,
    STOCK,
    pg_engine,  # noqa: F401
    world,  # noqa: F401
)

PREV = dt.date(2026, 10, 30)
BARS = [
    {"t": d.isoformat(), "o": 10, "h": 10, "l": 10, "c": 10, "v": 1, "a": 1000, "sf": 0}
    for d in (PREV, DAY)
]
EVENT = {"dm": STOCK[:6], "line": "实施", "sdate": "2026-10-29", "cdate": "2026-11-02",
             "give": 0, "change": 0, "send": 10}
WINDOW = ["--start", str(PREV), "--end", str(DAY)]


@pytest.fixture
def case(world, monkeypatch, capsys):  # noqa: F811
    w = world
    assert "adjusted-raw" in cli.COMMANDS
    from app.ingest import adjusted_raw as raw

    w.owner_id, w.licence = w.owner()
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).values(tier="diamond"))
        for day, price in ((PREV, 10), (DAY, 9)):
            conn.execute(insert(daily_bars).values(
                code=STOCK, trade_date=day, adj_type="none", source="mairui",
                source_licence_id=w.licence, fetched_at=START - dt.timedelta(minutes=1),
                open=price, close=price, low=price, high=price, volume=100, amount=1000,
                is_suspended=False,
            ))
    monkeypatch.setattr(raw, "RECEIPT", w.path)
    monkeypatch.setattr(fetcher, "HALT", w.gates.domain)
    monkeypatch.setattr(fetcher, "ROUTINE_HALT", w.path.parent / "routine.HALTED")
    monkeypatch.setenv("MAIRUI_MODE", "live")  # synthetic transport installed by world
    monkeypatch.setenv("DAILY_BARS_SOURCE", "mairui")
    spec = {"kind": raw.REQUESTER, "endpoint": raw.SCOPE, "user_id": str(w.owner_id),
                "licence_id": str(w.licence), "quota_basis": "rate_only", "quota_reference": "fixture",
                "max_calls_per_licence_day": 2, "not_before": (START - dt.timedelta(days=1)).isoformat(),
                "expires_at": (START + dt.timedelta(days=3)).isoformat()}
    w.raw(json.dumps(spec))
    if os.getuid() != 0:
        # Only root can own the protected fixture. Keep revocation observable on nonroot CI.
        monkeypatch.setattr(raw, "read_rate_grant", lambda *a, **kw: (
            Grant(w.owner_id, w.licence, 2, hashlib.sha256(w.path.read_bytes()).hexdigest(),
                  expires_at=dt.datetime.fromisoformat(json.loads(w.path.read_bytes())["expires_at"]))
            if w.path.exists() and a[0] < dt.datetime.fromisoformat(
                json.loads(w.path.read_bytes())["expires_at"]
            ) else None
        ))

    def run(kind, code=STOCK, window=None):
        args = [kind, "--code", code]
        args.extend(WINDOW if kind == "hfq" and window is None else window or [])
        rc = cli.COMMANDS["adjusted-raw"](
            args, engine=w.engine, settings=Settings(_env_file=None, redis_url=None), clock=w.clock,
        )
        w.output = capsys.readouterr().out.strip()
        return rc

    w.run = run
    return w


def test_one_page_then_verified_package(case: SimpleNamespace) -> None:
    w = case
    packets = [json.dumps(BARS).encode(), (" \n" + json.dumps([EVENT]) + "\n").encode()]
    w.reply = lambda n: ("ok", packets[n - 1])
    assert w.run("hfq") == 0, w.output
    assert w.run("jnfh") == 0, w.output
    assert w.calls == [(f"/hsstock/history/{STOCK}/d/b/", "?st=20261030&et=20261102"),
                       (f"/hscp/jnfh/{STOCK[:6]}/", "")]
    assert w.seen == [(1, 1), (1, 1)]
    assert w.ledger()[-1] == 2
    with w.engine.connect() as conn:
        pkg = latest_verified_jnfh_package(conn, code=STOCK, licence_id=w.licence, seen=w.now)
        assert pkg is not None and len(pkg.events) == 1
        span = reconcile_bars(conn, code=STOCK, licence_id=w.licence, pkg=pkg, seen=w.now)
        assert span is not None and span.trade_dates == (PREV, DAY)
        assert span.paired[DAY][:2] == (9, 10)
        assert conn.scalar(select(ex_rights_events.c.raw_payload_id)) == pkg.receipt_id
        logs = conn.execute(select(ingest_request_log)).all()
        assert len(logs) == 2 and all(
            (r.priority, r.status, r.licence_id) == ("P2", "done", w.licence) for r in logs
        )
        receipts = conn.execute(select(raw_payloads).where(raw_payloads.c.status == "ok")).all()
        assert len(receipts) == 2 and {r.request_id for r in receipts} == {r.id for r in logs}
        for row in receipts:
            packet = base64.b64decode(row.body["content_base64"])
            assert packet in packets and hashlib.sha256(packet).hexdigest() == row.body_hash
    for kind in ("hfq", "jnfh"):
        assert w.run(kind) == 1
    assert len(w.calls) == 2


def test_refuse_outside_scope_and_pre_wire_revocation(case, monkeypatch):
    w = case
    for gate in (w.gates.shared, w.gates.domain, w.gates.stop, fetcher.ROUTINE_HALT):
        gate.touch()
        assert w.run("jnfh") == 1 and "halt_present" in w.output
        gate.unlink()
    assert w.run("hfq", OTHER) == 1
    assert w.run("jnfh", OTHER) == 1
    assert w.run("jnfh", window=WINDOW) == 1
    assert w.run("hfq", window=["--start", "2026-10-01", "--end", str(DAY)]) == 1
    monkeypatch.setenv("MAIRUI_MODE", "replay")
    assert w.run("hfq") == 1 and "offline" in w.output
    monkeypatch.setenv("MAIRUI_MODE", "live")
    with w.engine.begin() as conn:
        conn.execute(update(daily_bars).values(fetched_at=START - dt.timedelta(hours=6)))
    assert w.run("hfq") == 1 and "final_raw_missing" in w.output
    _, other_licence = w.owner()
    with w.engine.begin() as conn:
        conn.execute(update(daily_bars).values(source_licence_id=other_licence, fetched_at=START))
    assert w.run("hfq") == 1 and "final_raw_missing" in w.output
    assert w.run("jnfh") == 1 and "final_raw_missing" in w.output
    with w.engine.begin() as conn:
        conn.execute(update(daily_bars).values(source_licence_id=w.licence))
        conn.execute(update(watchlist_items).where(
            watchlist_items.c.user_id == w.owner_id).values(removed_at=START))
    assert w.run("jnfh") == 1 and "scope_changed" in w.output
    with w.engine.begin() as conn:
        conn.execute(update(watchlist_items).where(
            watchlist_items.c.user_id == w.owner_id).values(removed_at=None))
    w.before_wire = w.path.unlink
    assert w.run("hfq") == 1 and "wire_authorization_denied" in w.output
    assert w.run("jnfh") == 1 and "scope_unavailable" in w.output
    assert not w.calls and w.ledger() == (0, 0, 0, 0, 0)


def test_bad_whole_pages_leave_no_projection(case):
    w = case
    packets = [json.dumps([BARS[0]]).encode(), json.dumps([EVENT, EVENT | {"send": 23}]).encode()]
    w.reply = lambda n: ("ok", packets[n - 1])
    for kind in ("hfq", "jnfh"):
        assert w.run(kind) == 1
        assert w.run(kind) == 1 and "already_attempted" in w.output
    with w.engine.connect() as conn:
        assert conn.scalar(select(ex_rights_events.c.code)) is None
        assert conn.scalar(select(daily_bars.c.code).where(daily_bars.c.adj_type == "hfq")) is None
        markers = conn.execute(select(raw_payloads)).all()
        assert len(markers) == 2 and all(m.pinned and m.status == "failed" for m in markers)
        assert {base64.b64decode(m.body["content_base64"]) for m in markers} == set(packets)
    assert len(w.calls) == 2


def test_unknown_and_reflected_credential_stay_sealed(case):
    w = case
    w.reply = lambda n: ("unknown", b"")
    assert w.run("hfq") == 1
    with w.engine.connect() as conn:
        buckets = conn.execute(select(mairui_egress_limits)).all()
        assert len(buckets) == 3 and all(r.http_attempts == r.quota_units == 1 for r in buckets)
    w.now += dt.timedelta(minutes=10)
    assert w.run("hfq") == 1 and "already_attempted" in w.output
    assert w.run("hfq", window=["--start", str(DAY), "--end", str(DAY)]) == 1
    assert "already_attempted" in w.output
    w.reply = lambda n: ("ok", json.dumps([EVENT | {"msg": "fixture-credential"}]).encode())
    assert w.run("jnfh") == 1 and "fixture-credential" not in w.output
    with w.engine.connect() as conn:
        rows = conn.execute(select(raw_payloads, ingest_request_log.c.status.label("result"))
                            .join(ingest_request_log, ingest_request_log.c.id == raw_payloads.c.request_id)
                            .order_by(raw_payloads.c.fetched_at)).all()
        assert [(r.status, r.result) for r in rows] == [("attempted", "queued"), ("failed", "failed")]
        assert all("content_base64" not in row.body and row.body_hash is None for row in rows)
    assert len(w.calls) == 2


@pytest.mark.parametrize(("http", "body"), [(200, 103), (429, None)])
def test_limit_is_persisted_and_never_retried(case, monkeypatch, http, body):
    from app.ingest import egress

    w = case
    wire = egress._https_get

    def limited(*args, **kwargs):
        wire(*args, **kwargs)
        return http, body

    w.reply = lambda n: ("ok", json.dumps(body).encode())
    monkeypatch.setattr(egress, "_https_get", limited)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", limited)
    assert w.run("jnfh") == 1
    with w.engine.connect() as conn:
        assert conn.scalar(select(user_data_licences.c.paused_until)) > w.now
        assert conn.scalar(select(ingest_request_log.c.http_status)) == http
        assert conn.scalar(select(raw_payloads.c.status)) == "failed"
    assert w.run("hfq") == 1
    w.now += dt.timedelta(minutes=15)
    assert w.run("jnfh") == 1
    assert len(w.calls) == 1 and w.ledger()[-1] == 1


def test_dispatch_uses_ingest_engine_and_shared_daily_cap(case, monkeypatch):
    from app.cli import adjusted_raw as command
    from app.ingest import egress

    w = case
    monkeypatch.setenv("DATABASE_URL", w.engine.url.render_as_string(hide_password=False))
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    guards = []
    monkeypatch.setattr(egress, "install_guard", lambda: guards.append(True))
    monkeypatch.setattr(command, "_clock", w.clock)
    w.reply = lambda n: ("ok", json.dumps(BARS).encode())
    assert cli.main(["adjusted-raw", "hfq", "--code", STOCK, *WINDOW]) == 0
    assert guards == [True] and len(w.calls) == 1
    with w.engine.begin() as conn:
        # A prior, unsettled operation in this same daily allowance still consumes a call.
        row = conn.execute(select(ingest_request_log)).mappings().one()
        conn.execute(insert(ingest_request_log).values(
            requester=row["requester"], priority="P2", endpoint_key=row["endpoint_key"],
            requested_at=START, licence_id=w.licence, status="queued",
        ))
    assert w.run("jnfh") == 1 and "budget_exhausted" in w.output
    assert len(w.calls) == 1


def test_revoke_after_send_blocks_projection(case):
    w = case
    w.reply = lambda n: ("ok", json.dumps([EVENT]).encode())

    def clock():
        if w.calls and w.path.exists():
            w.path.unlink()
        return w.now

    w.clock = clock
    assert w.run("jnfh") == 1 and "scope_unavailable" in w.output
    assert len(w.calls) == 1
    with w.engine.connect() as conn:
        assert conn.scalar(select(ex_rights_events.c.code)) is None
        assert conn.execute(select(raw_payloads.c.status)).all() == [("failed",)]
        assert conn.scalar(select(ingest_request_log.c.status)) == "failed"


def test_refund_after_reservation_and_allow_clean_reentry(case, monkeypatch):
    """All reservations commit. None of the vetoes may spend a call or block re-entry."""
    from app.ingest import egress

    w = case
    original = w.path.read_text()
    shared = egress._history_yield
    fired = []
    w.reply = lambda n: ("ok", json.dumps(BARS if n == 1 else [EVENT]).encode())

    def interrupt_after_insert(_conn, _cur, sql, *_args):
        if fault == "last_window" and fired == ["insert", "shared"] and "FROM market.daily_bars" in sql:
            fired.append("last_select")
            w.now += dt.timedelta(milliseconds=1)
        if "INSERT INTO market.raw_payloads" not in sql or fired:
            return
        fired.append("insert")
        if fault == "revoke":
            w.path.unlink()
        if fault == "expire":
            w.now += dt.timedelta(days=3)
        if fault == "routine":
            fetcher.ROUTINE_HALT.touch()
        if fault == "stop":
            w.gates.stop.touch()

    def final_yield(*args, **kwargs):
        wait = shared(*args, **kwargs)
        if fired == ["insert"]:
            fired.append("shared")
            assert w.ledger()[1] == 1  # A separate connection sees the committed marker.
            if fault == "p2":
                return w.now + dt.timedelta(seconds=1)
            if fault == "last_ms":
                w.now += dt.timedelta(milliseconds=1)
            if fault == "last_revoke":
                w.path.unlink()
            if fault == "last_removed":
                with w.engine.begin() as conn:
                    conn.execute(update(watchlist_items).values(removed_at=w.now))
        return wait

    faults = ("revoke", "expire", "routine", "stop", "p2", "last_ms", "last_revoke", "last_removed")
    faults += ("last_window",)
    with monkeypatch.context() as patch:
        patch.setattr(egress, "_history_yield", final_yield)
        event.listen(w.engine, "after_cursor_execute", interrupt_after_insert)
        try:
            for index, fault in enumerate(faults, start=1):
                fired.clear()
                if fault == "last_window":
                    w.now = START - dt.timedelta(hours=5, milliseconds=1)
                    with w.engine.begin() as conn:
                        conn.execute(update(daily_bars).values(fetched_at=w.now - dt.timedelta(seconds=1)))
                if fault == "last_ms":
                    end = (w.now + dt.timedelta(milliseconds=1)).isoformat()
                    w.raw(json.dumps(json.loads(original) | {"expires_at": end}))
                assert w.run("jnfh" if fault.startswith("last_") else "hfq") == 1, fault
                assert fired and not w.calls, fault
                if fault == "last_window":
                    assert fired == ["insert", "shared", "last_select"]
                    assert "higher_priority_pending" in w.output
                elif fault.startswith("last_"):
                    assert fired == ["insert", "shared"]
                with w.engine.begin() as conn:
                    assert conn.scalar(select(raw_payloads.c.id)) is None
                    assert list(conn.scalars(select(ingest_request_log.c.status))) == ["dropped"] * index
                    buckets = conn.execute(select(mairui_egress_limits)).all()
                    assert {r.scope for r in buckets} == {"provider", "history", f"licence:{w.licence}"}
                    assert all(r.http_attempts == r.quota_units == 0 and not r.wire_charged
                               and r.token is None for r in buckets), fault
                    if fault == "last_window":
                        conn.execute(update(daily_bars).values(fetched_at=START - dt.timedelta(minutes=1)))
                    if fault == "last_removed":
                        conn.execute(update(watchlist_items).values(removed_at=None))
                fetcher.ROUTINE_HALT.unlink(missing_ok=True)
                w.gates.stop.unlink(missing_ok=True)
                w.raw(original)
                w.now = START
        finally:
            event.remove(w.engine, "after_cursor_execute", interrupt_after_insert)
    for kind in ("hfq", "jnfh"):
        assert w.run(kind) == 0, w.output
    assert len(w.calls) == 2 and w.ledger()[-1] == 2
