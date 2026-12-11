"""One authorised security through the registered CLI and the real shared exit, then read back.

A synthetic transport stands under the shared exit; nothing leaves the disposable database. The
same bytes are followed into the pre-send ledger, the receipt ledger, the formal financials GET
and the personal daily report. Fictional users and licences, the fictitious codes 999991.SH to
999995.SH and made-up amounts.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.v1 import daily_reports as report_routes
from app.api.v1 import security_financials
from app.auth import deps
from app.auth.sessions import SESSION_COOKIE, Session
from app.cli import __main__ as cli
from app.cli import income_statement_raw as command
from app.common.errors import install_exception_handlers
from app.config import Settings
from app.db.tables.licences import mairui_egress_limits, user_data_licences
from app.db.tables.market import (
    daily_bars,
    financial_report_versions,
    reader_ingest_receipts,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.research import watchlist_items
from app.ingest import daily_lists, egress, fund_flow_raw, income_statement_raw as income
from app.marketdata.daily_finality import BEIJING
from app.marketdata import daily_snapshot, financial_report_receipts
from app.reports import service
from app.reports.models import DailyReport
from app.workers import daily, jobs
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, insert, select, text, update
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine  # noqa: F401
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner

UTC = dt.UTC
STOCK, OTHER, UNSEEDED = "999991.SH", "999992.SH", "999995.SH"
EARLY = dt.datetime(2024, 1, 1, tzinfo=UTC)
START = dt.datetime(2026, 11, 2, 14, tzinfo=UTC)
ARRIVED = START + dt.timedelta(seconds=3)  # the synthetic transport moves the clock at the wire
DAY = dt.date(2026, 11, 2)
PATH = f"/hsstock/financial/income/{STOCK}/"
ROWS = (
    {"jzrq": "2025-09-30", "plrq": "2025-10-31", "gsmgsyzzdjlr": "-13.25"},
    {"jzrq": "2026-09-30", "plrq": "2026-10-30", "gsmgsyzzdjlr": "0"},
)
# Whitespace and line breaks around the rows: the receipt keeps the bytes, not a reprint.
PAYLOAD = (" \n" + json.dumps(ROWS, indent=2) + "\n").encode()
SHA256 = hashlib.sha256(PAYLOAD).hexdigest()
FAILURE = b'{"message":"synthetic failure"}'
MISSING = "refused=income_statement_scope_missing missing=owner,licence,endpoint,security,not_before,expires_at,max_calls"
LATER = dt.timedelta(minutes=10)  # past the shared pause the exit writes after a failure
OTHER_PATH = f"/hsstock/financial/income/{OTHER}/"
ROWS_OTHER = (
    {"jzrq": "2025-09-30", "plrq": "2025-10-31", "gsmgsyzzdjlr": "80"},
    {"jzrq": "2026-09-30", "plrq": "2026-10-30", "gsmgsyzzdjlr": "100"},
)
PAYLOAD_OTHER = (" \n" + json.dumps(ROWS_OTHER, indent=2) + "\n").encode()
SHA256_OTHER = hashlib.sha256(PAYLOAD_OTHER).hexdigest()


def _fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split(" "))


def _values(body: dict[str, Any]) -> list[tuple[str, Any]]:
    return [(item["period_end"], item["net_profit"]) for item in body["items"]]


def _listed(body: dict[str, Any], code: str) -> list[tuple[str, str]]:
    stock = next(item for item in body["stocks"] if item["security_code"] == code)
    group = next(d for d in stock["dimensions"] if d["dimension"] == "fundamental")
    listed = []
    for fact in group["facts"]:
        if ":financials:" not in "".join(fact["evidence_ids"]):
            continue
        listed.append((fact["text"].split(" ")[1], fact["text"].split(" = ", 1)[1].split(" 元；", 1)[0]))
    return listed


@pytest.fixture
def world(pg_engine, monkeypatch, tmp_path, capsys) -> Iterator[SimpleNamespace]:
    w = SimpleNamespace(engine=pg_engine, now=START, calls=[], seen=[], before_wire=None, spec={},
                        clock=lambda: START)
    with pg_engine.begin() as conn:
        conn.execute(
            insert(securities),
            [
                dict(code=code, type="stock", exchange="SH", name="虚构沪股", listing_status="listed",
                     list_date=dt.date(2020, 1, 2), list_date_basis="listing", master_source="exchange",
                     master_as_of=EARLY)
                for code in ("999991.SH", "999992.SH", "999993.SH", "999994.SH")
            ],
        )
        conn.execute(
            insert(trading_calendar),
            [dict(date=EARLY.date() + dt.timedelta(days=n), is_open=(EARLY.date() + dt.timedelta(days=n)).weekday() < 5)
             for n in range((DAY - EARLY.date()).days + 1)],
        )

    def owner() -> tuple[uuid.UUID, uuid.UUID]:
        with pg_engine.begin() as conn:
            user, licence = seed_owner(conn)
            conn.execute(insert(watchlist_items).values(user_id=user, security_code=STOCK))
        return user, licence

    w.owner = owner
    path, gates = tmp_path / "scope.json", tmp_path / "halt"
    gates.mkdir()
    w.gates = SimpleNamespace(
        stop=gates / "STOP", shared=gates / "mairui-daily.HALTED",
        domain=gates / "mairui-financial-income.HALTED",
    )
    w.path = path
    monkeypatch.setattr(income, "AUTHORIZATION", path)
    monkeypatch.setattr(income, "HALT", w.gates.domain)
    # The three gates live in a private directory, so the test does not depend on the host.
    monkeypatch.setattr(daily_lists, "STOP", w.gates.stop)
    monkeypatch.setattr(daily_lists, "HALT", w.gates.shared)
    if os.getuid() != 0:
        monkeypatch.setattr(
            income.daily_bars, "_receipt_permission_ok", lambda p: p == path and path.exists()
        )

    def scope(user: uuid.UUID, licence: uuid.UUID, **changes: object) -> dict[str, object]:
        """Install this owner's authorisation; ``...`` drops a field, ``None`` writes JSON null."""
        spec: dict[str, object] = dict(
            kind=income.KIND, user_id=str(user), licence_id=str(licence),
            authorization_id=str(uuid.uuid4()), endpoint=income.ENDPOINT, code=STOCK,
            not_before=(w.now - dt.timedelta(days=1)).isoformat(),
            expires_at=(w.now + dt.timedelta(days=1)).isoformat(), max_calls=1,
        )
        spec.update(changes)
        spec = {key: value for key, value in spec.items() if value is not ...}
        raw(json.dumps(spec))
        w.spec = spec
        return spec

    def raw(text: str) -> None:
        """Put bytes on the authorisation's path the way an operator would install the file."""
        staging = path.with_suffix(".next")
        staging.write_text(text)
        staging.chmod(0o444)
        staging.replace(path)

    w.scope, w.raw = scope, raw

    def wire(
        path_, secret, query, *, decimal, at_wire, on_response, on_raw_response,
        before_connect=None,
    ) -> tuple[int, object]:
        mode, packet = w.reply(len(w.calls) + 1)
        if mode == "unreachable":
            return 0, None  # the real transport's own outcome when nothing could be sent
        if mode == "broken":
            raise RuntimeError("synthetic transport failure before the wire")
        if before_connect is not None:
            before_connect()  # the real transport's own last look before it connects
        if w.before_wire:
            w.before_wire()
        at_wire()
        # Another connection, at the wire: this attempt is already committed to the pre-send ledger.
        with pg_engine.connect() as conn:
            w.seen.append((
                conn.scalar(select(func.count()).select_from(ingest_request_log).where(
                    ingest_request_log.c.status == "queued")),
                conn.scalar(select(func.count()).select_from(raw_payloads).where(
                    raw_payloads.c.status == "attempted")),
            ))
        w.calls.append((path_, query))
        w.now += dt.timedelta(seconds=3)
        if mode == "unknown":
            raise egress.WireNetworkError("uncertain_network_result")
        on_raw_response(packet)
        decoded = json.loads(packet)
        if on_response:
            on_response(decoded)
        return (200 if mode == "ok" else 503), decoded

    w.reply = lambda number: ("ok", PAYLOAD)
    cfg = Settings(_env_file=None, redis_url=None)
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    monkeypatch.setattr(egress, "_https_get", wire)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", wire)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")

    def lines(rc: int) -> tuple[int, dict[str, str], str]:
        last = capsys.readouterr().out.strip().splitlines()[-1]
        return rc, _fields(last), last

    def run(*args: str) -> tuple[int, dict[str, str], str]:
        return lines(cli.COMMANDS["income-statement-raw"](
            list(args), engine=pg_engine, settings=cfg, clock=w.clock
        ))

    def dispatch(*args: str) -> tuple[int, dict[str, str], str]:
        """Through the dispatcher itself, with no engine or clock handed in."""
        return lines(cli.main(list(args)))

    w.run, w.dispatch = run, dispatch
    w.clock = lambda: w.now

    def run_all(*args: str) -> tuple[int, list[str]]:
        """Every line the command printed; a batch prints one line per security."""
        rc = cli.COMMANDS["income-statement-raw"](
            list(args), engine=pg_engine, settings=cfg, clock=w.clock
        )
        return rc, capsys.readouterr().out.strip().splitlines()

    w.run_all = run_all

    def ledger() -> tuple[int, int, int, int, int]:
        """Attempt rows, markers, receipts, versions and the shared provider charge."""
        counter = mairui_egress_limits.c
        charge = select(func.coalesce(func.sum(counter.http_attempts), 0)).where(counter.scope == "provider")
        with pg_engine.connect() as conn:
            return (
                conn.scalar(select(func.count()).select_from(ingest_request_log)),
                conn.scalar(select(func.count()).select_from(raw_payloads)),
                conn.scalar(select(func.count()).select_from(reader_ingest_receipts)),
                conn.scalar(select(func.count()).select_from(financial_report_versions)),
                conn.scalar(charge),
            )

    w.ledger = ledger

    # The formal reads: the financials GET and the personal daily report of the same owner.
    monkeypatch.setattr(deps, "load_user", lambda _engine, uid: SimpleNamespace(id=uid, status="approved", role="user"))
    app = FastAPI()
    install_exception_handlers(app)
    app.include_router(security_financials.router, prefix="/api/v1")
    app.dependency_overrides[deps.get_engine] = lambda: pg_engine
    app.dependency_overrides[deps.get_session_store] = lambda: SimpleNamespace(
        get=lambda token: Session("synthetic", token, "synthetic", "2026-11-30T08:00:00+00:00"),
        delete=lambda session: None, revoke_user=lambda user: None,
    )
    with TestClient(app) as client:
        def get(user: uuid.UUID, code: str = STOCK) -> dict[str, Any]:
            client.cookies.set(SESSION_COOKIE, str(user))
            response = client.get(f"/api/v1/securities/{code}/financials")
            assert response.status_code == 200, response.text
            return response.json()

        w.get = get
        yield w


def detail(w: SimpleNamespace, user: uuid.UUID) -> dict[str, Any]:
    """The personal daily report of ``DAY`` as its own GET returns it."""
    body = report_routes.detail(DAY, SimpleNamespace(user_id=user), w.engine)
    return DailyReport.model_validate(body).model_dump(mode="json")


def report(w: SimpleNamespace, user: uuid.UUID, generated: dt.datetime) -> dict[str, Any]:
    with w.engine.begin() as conn:
        service.build(conn, user, DAY, generated)
    return detail(w, user)


def test_one_authorised_request_then_the_formal_reads(world: SimpleNamespace, monkeypatch) -> None:
    w = world
    user, licence = w.owner()
    other, _ = w.owner()
    w.scope(user, licence)
    assert w.ledger() == (0, 0, 0, 0, 0)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert rc == 0, line
    assert (out["source"], out["dataset"], out["code"]) == ("mairui", "financial_report", STOCK)
    assert (out["inserted"], out["revised"], out["unchanged"], out["sha256"]) == ("2", "0", "0", SHA256)
    assert (out["requested_at"], out["received_at"]) == (START.isoformat(), ARRIVED.isoformat())
    assert w.calls == [(PATH, "")]
    # Committed by another connection at the wire, before any byte went out.
    assert w.seen == [(1, 1)]
    assert w.ledger() == (1, 1, 1, 2, 1)
    with w.engine.connect() as conn:
        log = conn.execute(select(ingest_request_log)).one()
        mark = conn.execute(select(raw_payloads)).one()
        receipt = conn.execute(select(reader_ingest_receipts)).one()
        versions = conn.execute(
            select(financial_report_versions).order_by(financial_report_versions.c.period_end)
        ).all()
    assert (log.requester, log.priority, log.dataset, log.endpoint_key, log.symbols_count) == (
        income.KIND, "P1", income.DATASET, income.KEY, 1,
    )
    assert (log.status, log.http_status, log.licence_id) == ("done", 200, licence)
    assert (log.requested_at, log.finished_at) == (START, ARRIVED)
    assert (mark.endpoint, mark.params_hash, mark.request_id, mark.status, mark.pinned) == (
        income.ENDPOINT, log.dedup_key, log.id, "ok", True,
    )
    assert mark.body["scope_id"] == w.spec["authorization_id"]
    assert mark.body["request"]["licence"] == str(licence) and mark.body["request"]["code"] == STOCK
    assert base64.b64decode(mark.body["content_base64"]) == PAYLOAD and mark.body_hash == SHA256
    assert (receipt.source_licence_id, receipt.subject, receipt.result, receipt.raw_hash) == (
        licence, STOCK, "ok", SHA256,
    )
    assert receipt.endpoint_template == financial_report_receipts.ENDPOINT_TEMPLATE
    assert (receipt.requested_at, receipt.received_at, receipt.committed_at) == (START, ARRIVED, ARRIVED)
    assert (uuid.UUID(out["batch_id"]), uuid.UUID(out["receipt_id"])) == (receipt.batch_id, receipt.receipt_id)
    assert [(str(v.period_end), v.payload["gsmgsyzzdjlr"], v.amount_unit) for v in versions] == [
        ("2025-09-30", "-13.25", "yuan"), ("2026-09-30", "0", "yuan"),
    ]
    assert all(
        (v.receipt_id, v.batch_id, v.source_licence_id, v.code)
        == (receipt.receipt_id, receipt.batch_id, licence, STOCK)
        for v in versions
    )
    # The same authorisation never sends twice, whatever it reads like now.
    rc, out, line = w.run("capture", "--code", STOCK)
    assert (rc, line) == (1, "refused=income_statement_budget_exhausted used=1 max_calls=1")
    assert len(w.calls) == 1 and w.ledger() == (1, 1, 1, 2, 1)
    # The formal GET of the same user, and of anybody else.
    assert _values(w.get(user)) == [("2026-09-30", "0"), ("2025-09-30", "-13.25")]
    assert w.get(other)["items"] == [] and w.get(user, OTHER)["items"] == []
    # The personal daily report before and after the capture. The later one is the new daily
    # report, built for this owner by the formal analysis and report tasks of that day.
    assert _listed(report(w, user, dt.datetime(2026, 11, 2, 13, tzinfo=UTC)), STOCK) == []
    settings = Settings(app_env="test", database_url=None, redis_url=None, _env_file=None)
    monkeypatch.setattr(jobs, "_engine", lambda _: w.engine)
    evening = dt.datetime.combine(DAY, dt.time(23, 30), BEIJING)
    monkeypatch.setattr(daily, "_phase_now", lambda: evening)
    assert daily.analysis_task(settings, DAY.isoformat(), str(user)) == 1
    monkeypatch.setattr(daily, "_phase_now", lambda: evening + dt.timedelta(minutes=20))
    assert daily.report_task(settings, DAY.isoformat(), str(user)) == 1
    body = detail(w, user)
    assert _listed(body, STOCK) == [("2026-09-30", "0"), ("2025-09-30", "-13.25")]
    assert _listed(report(w, other, dt.datetime(2026, 11, 2, 21, tzinfo=UTC)), STOCK) == []


def test_refusals_send_nothing(world: SimpleNamespace, capsys, monkeypatch) -> None:
    w = world
    user, licence = w.owner()
    other, other_licence = w.owner()
    # No authorisation: the missing items are named, and complete-looking arguments add nothing.
    assert w.run("capture", "--code", STOCK)[2] == MISSING
    assert w.dispatch("income-statement-raw", "capture", "--code", STOCK, "--max-calls", "9")[2] == (
        "refused=income_statement_argument_not_accepted"
    )
    # The dispatcher lists the command in its use.
    capsys.readouterr()
    assert cli.main([]) == 2
    assert "python -m app.cli income-statement-raw capture --code CODE" in capsys.readouterr().err
    w.scope(user, licence)
    assert w.run("capture", "--code", STOCK, "--licence-id", str(other_licence))[2] == (
        "refused=income_statement_argument_not_accepted"
    )
    for bad in ("999991", "920991.BJ", "999991.sh"):
        assert w.run("capture", "--code", bad)[1]["refused"] == "income_statement_code_invalid"

    def refused(changes: dict[str, object], reason: str, *args: str, code: str = STOCK) -> dict[str, str]:
        w.scope(user, licence, **changes)
        rc, out, line = w.run("capture", "--code", code, *args)
        assert (rc, out["refused"]) == (1, reason), line
        return out

    # One item of the authorisation changed at a time.
    refused({}, "income_statement_security_mismatch", code=OTHER)
    refused({"code": OTHER}, "income_statement_security_mismatch")
    refused({"user_id": str(uuid.uuid4())}, "income_statement_owner_mismatch")
    refused({"user_id": str(other)}, "income_statement_licence_mismatch")
    refused({"licence_id": str(other_licence)}, "income_statement_licence_mismatch")
    refused({"endpoint": fund_flow_raw.ENDPOINT}, "income_statement_endpoint_mismatch")
    refused({"endpoint": income.ENDPOINT.rstrip("/")}, "income_statement_endpoint_mismatch")
    refused({"code": UNSEEDED}, "income_statement_security_unknown", code=UNSEEDED)
    refused({"kind": fund_flow_raw.KIND}, "income_statement_scope_invalid")
    refused({"approval": "card"}, "income_statement_scope_invalid")
    refused({"not_before": "2026-11-02T14:00:00"}, "income_statement_scope_invalid")  # no zone
    refused({"not_before": (START + dt.timedelta(seconds=1)).isoformat()}, "income_statement_scope_not_yet_valid")
    out = refused({"expires_at": START.isoformat()}, "income_statement_scope_expired")
    assert out == {"refused": "income_statement_scope_expired", "now": START.isoformat(), "expires_at": START.isoformat()}
    # The balance is proven by the authorisation alone.
    for balance in (..., None, "1", -1, 1.5, True):
        refused({"max_calls": balance}, "income_statement_balance_unproven")
    assert refused({"max_calls": 0}, "income_statement_budget_exhausted") == {
        "refused": "income_statement_budget_exhausted", "used": "0", "max_calls": "0",
    }
    # Shapes the authorisation cannot have: not an object, too large, not a SH or SZ security.
    for document in ("[]", json.dumps(w.spec | {"note": "x" * 9000})):
        w.raw(document)
        assert w.run("capture", "--code", STOCK)[1]["refused"] == "income_statement_scope_invalid"
    refused({"code": "920991.BJ"}, "income_statement_scope_invalid")
    # The three gates: this chain's own, the shared halt and the shared stop.
    for gate in ("domain", "shared", "stop"):
        getattr(w.gates, gate).write_text("halted")
        refused({}, "income_statement_halted")
        getattr(w.gates, gate).unlink()
    # A gate that cannot be read at all is not treated as absent.
    monkeypatch.setattr(income, "HALT", w.path / "HALTED")
    refused({}, "income_statement_halted")
    monkeypatch.setattr(income, "HALT", w.gates.domain)
    # Another holder of the single egress.
    w.scope(user, licence)
    with w.engine.connect() as holder:
        assert holder.execute(text("SELECT pg_try_advisory_lock(hashtext('ingest:single-egress'))")).scalar_one()
        holder.commit()
        assert w.run("capture", "--code", STOCK)[1]["refused"] == "income_statement_shared_egress_busy"
        holder.execute(text("SELECT pg_advisory_unlock(hashtext('ingest:single-egress'))"))
        holder.commit()
    # A paused licence is not the owner's usable licence.
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == licence).values(
            paused_until=w.now + dt.timedelta(minutes=5)
        ))
    refused({}, "income_statement_licence_mismatch")
    with w.engine.begin() as conn:
        conn.execute(update(user_data_licences).where(user_data_licences.c.id == licence).values(paused_until=None))
    assert w.calls == [] and w.seen == [] and w.ledger() == (0, 0, 0, 0, 0)
    # The positive control: nothing above spent the authorisation or the lease.
    assert w.run("capture", "--code", STOCK)[0] == 0
    assert w.calls == [(PATH, "")] and w.ledger() == (1, 1, 1, 2, 1)


def test_failed_and_unknown_attempts_stay_sealed(world: SimpleNamespace, monkeypatch) -> None:
    w = world
    # An explicit error: the attempt stays as a failed one and the authorisation is spent.
    user, licence = w.owner()
    w.scope(user, licence)
    w.reply = lambda number: ("error", FAILURE)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_response_unusable"
    assert w.calls == [(PATH, "")] and w.ledger() == (1, 1, 0, 0, 1)
    with w.engine.connect() as conn:
        log = conn.execute(select(ingest_request_log)).one()
        mark = conn.execute(select(raw_payloads)).one()
        paused = conn.execute(select(user_data_licences.c.paused_until).where(
            user_data_licences.c.id == licence
        )).scalar_one()
    assert (log.status, log.http_status, log.finished_at) == ("failed", 503, ARRIVED)
    assert (mark.status, mark.body_hash, mark.fetched_at) == ("failed", None, ARRIVED)
    assert "content_base64" not in mark.body  # an unstructured upstream error is not kept
    assert paused is not None and paused > w.now  # the shared exit wrote its own pause
    spent = "refused=income_statement_budget_exhausted used=1 max_calls=1"
    assert w.run("capture", "--code", STOCK)[2] == spent
    w.now = START + LATER  # past the pause, inside the authorisation's window
    assert w.run("capture", "--code", STOCK)[2] == spent
    assert len(w.calls) == 1
    with w.engine.connect() as conn:
        kept = conn.execute(select(ingest_request_log.c.status, raw_payloads.c.status).where(
            raw_payloads.c.request_id == ingest_request_log.c.id
        )).all()
    assert kept == [("failed", "failed")]
    # Another authorisation, after the pause, sends once: the pause alone held nothing back.
    w.reply = lambda number: ("ok", PAYLOAD)
    w.scope(user, licence, max_calls=3)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert rc == 0 and len(w.calls) == 2, line
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_budget_exhausted used=1 max_calls=3"
    assert len(w.calls) == 2
    # The receipt ledger's own refusal is kept apart from the response: the bytes arrive, the
    # day's request key is already taken by another response.
    other_numbers = json.dumps([ROWS[0] | {"gsmgsyzzdjlr": "-99.5"}, ROWS[1]]).encode()
    w.reply = lambda number: ("ok", other_numbers)
    w.scope(user, licence)
    assert w.run("capture", "--code", STOCK)[2] == (
        "refused=income_statement_receipt_refused receipt=receipt_request_already_recorded"
    )
    assert len(w.calls) == 3
    with w.engine.connect() as conn:
        marks = conn.execute(select(raw_payloads).order_by(raw_payloads.c.fetched_at)).all()
        logs = conn.execute(select(ingest_request_log).order_by(ingest_request_log.c.requested_at)).all()
        seen = conn.scalar(select(func.count()).select_from(reader_ingest_receipts).where(
            reader_ingest_receipts.c.source_licence_id == licence
        ))
    assert [(m.status, m.body_hash) for m in marks] == [
        ("failed", None), ("ok", SHA256), ("failed", hashlib.sha256(other_numbers).hexdigest()),
    ]
    assert [(l.status, l.http_status) for l in logs] == [("failed", 503), ("done", 200), ("failed", 200)]
    assert base64.b64decode(marks[2].body["content_base64"]) == other_numbers and seen == 1
    assert w.run("capture", "--code", STOCK)[2] == spent
    assert len(w.calls) == 3
    # A response that carries the credential is never kept, even shaped like the statement.
    reflecting = json.dumps([ROWS[0] | {"note": "fixture-credential"}]).encode()
    w.reply = lambda number: ("ok", reflecting)
    w.scope(user, licence)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_response_unusable"
    assert len(w.calls) == 4
    with w.engine.connect() as conn:
        last = conn.execute(select(raw_payloads).order_by(raw_payloads.c.fetched_at.desc())).first()
    assert (last.status, last.body_hash) == ("failed", None) and "content_base64" not in last.body
    # A successful response that discloses no period is a complete capture with nothing to read.
    w.reply = lambda number: ("ok", b"[]")
    w.scope(user, licence)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert rc == 0 and (out["batch_id"], out["receipt_id"], out["inserted"]) == ("-", "-", "0"), line
    # An unknown result: the attempt stays undecided in the ledger and is not retried.
    stranger, stranger_licence = w.owner()
    w.scope(stranger, stranger_licence)
    w.reply = lambda number: ("unknown", b"")
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_result_unknown"
    w.now = START + 4 * LATER
    assert w.run("capture", "--code", STOCK)[2] == spent
    with w.engine.connect() as conn:
        pending = conn.execute(select(ingest_request_log.c.status, raw_payloads.c.status).where(
            raw_payloads.c.request_id == ingest_request_log.c.id,
            ingest_request_log.c.licence_id == stranger_licence,
        )).all()
        versions = conn.scalar(select(func.count()).select_from(financial_report_versions).where(
            financial_report_versions.c.source_licence_id == stranger_licence
        ))
    assert pending == [("queued", "attempted")] and versions == 0
    assert w.get(stranger)["items"] == []
    # Revoked or changed between the preflight and the wire: nothing goes out and nothing is left.
    late, late_licence = w.owner()
    w.reply = lambda number: ("ok", PAYLOAD)
    w.scope(late, late_licence)
    before = len(w.calls), w.ledger()
    w.before_wire = w.path.unlink
    assert w.run("capture", "--code", STOCK)[2] == MISSING
    w.scope(late, late_licence)
    w.before_wire = lambda: w.scope(late, late_licence, max_calls=2)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_scope_changed"
    w.before_wire = None

    def left() -> tuple[list[str], int]:
        """This licence's attempt rows by status (sorted), and every marker in the ledger."""
        with w.engine.connect() as conn:
            return (
                sorted(conn.execute(select(ingest_request_log.c.status).where(
                    ingest_request_log.c.licence_id == late_licence
                )).scalars().all()),
                conn.scalar(select(func.count()).select_from(raw_payloads)),
            )

    empty = ([], before[1][1])
    assert len(w.calls) == before[0] and w.ledger() == before[1] and left() == empty
    # The transport's own failures before any byte goes out: nothing is sent and nothing is kept.
    # A network failure makes the exit pause the licence, and that pause is kept by the next entry.
    w.reply = lambda number: ("unreachable", b"")
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_not_sent"
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_licence_mismatch"
    w.now += LATER
    w.reply = lambda number: ("broken", b"")
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_not_sent"
    assert len(w.calls) == before[0] and left() == empty
    w.reply = lambda number: ("ok", PAYLOAD)
    # The shared stop appears during the reservation, after every pre-send check has passed: the
    # exit refuses at its last gate, so the attempt row is left as dropped and its marker removed.
    looks: list[int] = []
    bind = income._bound

    def bound_then_stop(*args: object) -> None:
        bind(*args)
        looks.append(1)
        if len(looks) == 2:  # the second look is the one inside the wire gate
            w.gates.stop.write_text("halted")

    monkeypatch.setattr(income, "_bound", bound_then_stop)
    assert w.run("capture", "--code", STOCK)[2] == "refused=halt_present"
    monkeypatch.setattr(income, "_bound", bind)
    w.gates.stop.unlink()
    assert len(w.calls) == before[0] and left() == (["dropped"], before[1][1])
    # The credential is read under the licence; neither its failure nor its text is shown.
    def vault(*_: object) -> str:
        raise RuntimeError("synthetic vault detail")

    monkeypatch.setattr(daily_lists, "credential", vault)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_credential_unavailable"
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "")
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_credential_unavailable"
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    assert len(w.calls) == before[0] and left() == (["dropped"], before[1][1])
    # The ledger cannot be read at the wire gate: nothing is reserved and nothing leaves.
    count, reads = income._attempts, []

    def failing(*args: object) -> int:
        reads.append(1)
        if len(reads) == 2:  # the second read is the one inside the wire gate
            raise RuntimeError("synthetic ledger failure")
        return count(*args)

    monkeypatch.setattr(income, "_attempts", failing)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_reservation_unavailable"
    monkeypatch.setattr(income, "_attempts", count)
    assert len(w.calls) == before[0] and left() == (["dropped"], before[1][1])
    # Anything else the capture cannot name is said in one fixed word.
    capture = income.capture_income_statement

    def broken(*args: object) -> None:
        raise RuntimeError("synthetic capture failure")

    monkeypatch.setattr(income, "capture_income_statement", broken)
    assert w.run("capture", "--code", STOCK)[2] == "refused=income_statement_capture_failed"
    monkeypatch.setattr(income, "capture_income_statement", capture)
    # The window's first instant is inside it.
    w.scope(late, late_licence, not_before=w.now.isoformat())
    assert w.run("capture", "--code", STOCK)[0] == 0 and len(w.calls) == before[0] + 1
    assert left() == (["done", "dropped"], before[1][1] + 1) and w.get(late)["items"]


def test_the_command_opens_its_own_engine(world: SimpleNamespace, monkeypatch) -> None:
    """Through the dispatcher with nothing handed in: environment, guards, engine and clock."""
    w = world
    user, licence = w.owner()
    # The command's own clock runs here, so the authorisation's window is around now.
    real = dt.datetime.now(UTC)
    w.scope(user, licence, not_before=(real - dt.timedelta(hours=1)).isoformat(),
            expires_at=(real + dt.timedelta(hours=1)).isoformat())
    # A runner may already carry a database address, and the command must not see it here. The
    # stubs are in place before the first dispatch: the real network guard is an audit hook that
    # never leaves a process, so it is never installed in the test worker.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    guards: list[str] = []
    built: list[str] = []
    monkeypatch.setattr(egress, "install_guard", lambda: guards.append("guard"))
    monkeypatch.setattr(command, "engine_for", lambda url, profile: built.append(url) or w.engine)
    assert w.dispatch("income-statement-raw", "capture", "--code", STOCK)[2] == (
        "refused=ingest_environment_unavailable"
    )
    # Refused before any guard, engine or request.
    assert guards == [] and built == [] and w.calls == [] and w.ledger() == (0, 0, 0, 0, 0)
    # Only the isolated address is injected now: one guard, one engine, one request.
    isolated = w.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", isolated)
    rc, out, line = w.dispatch("income-statement-raw", "capture", "--code", STOCK)
    assert rc == 0 and out["code"] == STOCK and out["sha256"] == SHA256, line
    assert guards == ["guard"] and built == [isolated] and w.calls == [(PATH, "")]
    with w.engine.connect() as conn:
        requested = conn.scalar(select(ingest_request_log.c.requested_at))
        probe = list((w.gates.domain.parent.iterdir()))
    assert requested is not None and abs((requested - real).total_seconds()) < 600
    assert probe == []  # the halt directory was probed and left as it was
    assert _values(w.get(user)) == [("2026-09-30", "0"), ("2025-09-30", "-13.25")]


def test_a_batch_captures_each_authorised_security_once(world: SimpleNamespace) -> None:
    """``--codes``: one request and one durable attempt per authorised security, then nothing."""
    w = world
    user, licence = w.owner()
    w.scope(user, licence, code=..., codes=[STOCK, OTHER], max_calls=2)
    w.reply = lambda number: ("ok", PAYLOAD if number == 1 else PAYLOAD_OTHER)
    rc, lines = w.run_all("capture", "--codes", f"{STOCK},{OTHER}")
    assert rc == 0, lines
    assert [_fields(line)["code"] for line in lines] == [STOCK, OTHER]
    first, second = (_fields(line) for line in lines)
    assert (first["sha256"], first["inserted"], first["revised"], first["unchanged"]) == (
        SHA256, "2", "0", "0",
    )
    assert (second["sha256"], second["inserted"], second["revised"], second["unchanged"]) == (
        SHA256_OTHER, "2", "0", "0",
    )
    assert w.calls == [(PATH, ""), (OTHER_PATH, "")]
    # Each security committed its own attempt before its own request went out.
    assert w.seen == [(1, 1), (1, 1)]
    assert w.ledger() == (2, 2, 2, 4, 2)
    # The same batch again sends nothing: the per-security ledger is durable.
    rc, lines = w.run_all("capture", "--codes", f"{STOCK},{OTHER}")
    assert rc == 1 and len(lines) == 2, lines
    assert [_fields(line)["refused"] for line in lines] == [
        "income_statement_budget_exhausted", "income_statement_budget_exhausted",
    ]
    assert len(w.calls) == 2 and w.ledger() == (2, 2, 2, 4, 2)
    # Both receipts are the owner's own, one per security.
    assert _values(w.get(user)) == [("2026-09-30", "0"), ("2025-09-30", "-13.25")]
    assert _values(w.get(user, OTHER)) == [("2026-09-30", "100"), ("2025-09-30", "80")]


def test_a_batch_reports_one_security_refusal_and_goes_on(world: SimpleNamespace) -> None:
    """A refusal that concerns one security alone is reported for it; the batch goes on."""
    w = world
    user, licence = w.owner()
    w.scope(user, licence, code=..., codes=[STOCK, UNSEEDED], max_calls=2)
    rc, lines = w.run_all("capture", "--codes", f"{STOCK},{UNSEEDED}")
    assert rc == 1 and len(lines) == 2, lines
    assert _fields(lines[0])["code"] == STOCK and _fields(lines[0])["sha256"] == SHA256
    assert _fields(lines[1]) == {
        "source": "mairui", "dataset": "financial_report", "code": UNSEEDED,
        "refused": "income_statement_security_unknown",
    }
    assert len(w.calls) == 1 and w.ledger() == (1, 1, 1, 2, 1)


def test_a_batch_stops_when_the_protection_window_opens(world: SimpleNamespace) -> None:
    """The window is read again before every security, and a gate refusal stops the batch."""
    w = world
    user, licence = w.owner()
    w.now = dt.datetime.combine(DAY, dt.time(17, 9, 58), BEIJING)
    w.scope(user, licence, code=..., codes=[STOCK, OTHER], max_calls=2)
    rc, lines = w.run_all("capture", "--codes", f"{STOCK},{OTHER}")
    assert rc == 1 and len(lines) == 2, lines
    assert _fields(lines[0])["code"] == STOCK
    assert lines[1].startswith("refused=income_statement_protected_window")
    assert len(w.calls) == 1 and w.ledger() == (1, 1, 1, 2, 1)


def test_a_batch_never_starts_inside_the_closing_protection_window(world: SimpleNamespace) -> None:
    """An open day's closing window is [17:10, 17:45); the single-security command is untouched."""
    w = world
    user, licence = w.owner()

    def at(hour: int, minute: int, second: int = 0, day: dt.date = DAY) -> dt.datetime:
        return dt.datetime.combine(day, dt.time(hour, minute, second), BEIJING)

    def probe(moment: dt.datetime) -> tuple[int, list[str]]:
        w.now = moment
        w.scope(user, licence, code=..., codes=[STOCK], max_calls=1)
        return w.run_all("capture", "--codes", STOCK)

    # The window's first instant is inside it.
    rc, lines = probe(at(17, 10))
    assert rc == 1 and len(lines) == 1, lines
    assert lines[0].startswith("refused=income_statement_protected_window")
    assert w.calls == [] and w.ledger() == (0, 0, 0, 0, 0)
    # One second earlier is outside it.
    rc, lines = probe(at(17, 9, 59))
    assert rc == 0 and len(lines) == 1, lines
    assert _fields(lines[0])["code"] == STOCK and len(w.calls) == 1
    # The last instant inside it, then the first one outside.
    rc, lines = probe(at(17, 44, 59))
    assert rc == 1 and lines[0].startswith("refused=income_statement_protected_window")
    assert len(w.calls) == 1
    rc, lines = probe(at(17, 45))
    assert rc == 0 and _fields(lines[0])["code"] == STOCK and len(w.calls) == 2
    # A closed day has no closing window.
    closed = DAY - dt.timedelta(days=2)
    assert closed.weekday() >= 5
    rc, lines = probe(at(17, 20, day=closed))
    assert rc == 0 and _fields(lines[0])["code"] == STOCK and len(w.calls) == 3
    # The single-security command keeps the behaviour it always had inside the window.
    w.now = at(17, 20)
    w.scope(user, licence)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert rc == 0 and out["code"] == STOCK, line
    assert len(w.calls) == 4


def test_a_batch_authorisation_shape_is_refused(world: SimpleNamespace) -> None:
    """``codes`` names one to fifty distinct SH or SZ securities, and never more calls."""
    w = world
    user, licence = w.owner()
    # More than fifty securities: only the five fictional codes may be named here.
    listed = [STOCK] * 51
    for changes in (
        {"codes": [STOCK]},  # the security comes as one or the other, never both
        {"code": ..., "codes": []},
        {"code": ..., "codes": [STOCK, STOCK]},
        {"code": ..., "codes": ["999991.BJ"]},
        {"code": ..., "codes": STOCK},
        {"code": ..., "codes": [STOCK, OTHER], "max_calls": 3},
        {"code": ..., "codes": listed},
    ):
        w.scope(user, licence, **changes)
        rc, lines = w.run_all("capture", "--codes", STOCK)
        assert rc == 1 and lines == ["refused=income_statement_scope_invalid"], (changes, lines)
    assert w.calls == [] and w.ledger() == (0, 0, 0, 0, 0)
    # The single-security shape is exactly what it was.
    w.scope(user, licence)
    assert w.run("capture", "--code", STOCK)[0] == 0


def test_batch_arguments_name_securities_and_grant_nothing(world: SimpleNamespace) -> None:
    """The arguments ask for securities; an authorisation they do not match sends nothing."""
    w = world
    user, licence = w.owner()
    w.scope(user, licence, code=..., codes=[STOCK, OTHER], max_calls=2)
    many = ",".join([STOCK] * 51)  # more than fifty securities, from the fictional five
    for asked, reason in (
        (f"{STOCK},{UNSEEDED}", "income_statement_security_mismatch"),
        (f"{STOCK},{STOCK}", "income_statement_codes_duplicated"),
        ("", "income_statement_codes_invalid"),
        ("999991", "income_statement_code_invalid"),
        (many, "income_statement_codes_invalid"),
    ):
        rc, lines = w.run_all("capture", "--codes", asked)
        assert rc == 1 and len(lines) == 1, (asked, lines)
        assert _fields(lines[0])["refused"] == reason, (asked, lines)
    assert w.calls == [] and w.ledger() == (0, 0, 0, 0, 0)
    # One target or the other: never both, never neither.
    for argv in (("capture", "--code", STOCK, "--codes", OTHER), ("capture",)):
        with pytest.raises(SystemExit):
            w.run_all(*argv)


def test_the_owned_snapshot_reads_financials_at_the_fixed_report_cutoff(
    world: SimpleNamespace, monkeypatch
) -> None:
    """Financial point-in-time stays at 17:30, whatever the bars' own cutoff allows."""
    w = world
    user, licence = w.owner()
    item = {
        "feature_key": "f.np_yoy_latest", "key": "f.np_yoy_latest", "unit": "pct",
        "value": "25",
    }
    seen: list[tuple[uuid.UUID, uuid.UUID | None, tuple[str, ...], dt.datetime]] = []

    def scalars(conn, owner, licence_id, codes, *, as_of) -> dict[str, list[dict[str, Any]]]:
        seen.append((owner, licence_id, tuple(codes), as_of))
        return {STOCK: [item]}

    monkeypatch.setattr(daily_snapshot, "latest_np_yoy_scalars", scalars)
    with w.engine.begin() as conn:
        conn.execute(update(securities).where(securities.c.code == STOCK).values(board="main"))
        conn.execute(insert(daily_bars).values(
            code=STOCK, trade_date=DAY, adj_type="none", source="mairui",
            source_licence_id=licence, is_suspended=False,
            fetched_at=dt.datetime.combine(DAY, dt.time(17, 20), BEIJING),
            open=8, high=8, low=8, close=8, pre_close=8, volume=100, amount=800,
        ))
    evening = dt.datetime.combine(DAY, dt.time(23, 0), BEIJING)
    fixed = dt.datetime.combine(DAY, dt.time(17, 30), BEIJING)
    with w.engine.begin() as conn:
        source, issues = daily_snapshot.prepare_owned_snapshot(conn, user, DAY, now=evening)
    assert issues == () and source is not None
    assert seen == [(user, licence, (STOCK,), fixed)]
    assert source.items["instruments"][0]["scalars"] == [item]
    with w.engine.begin() as conn:
        recovered, issues = daily_snapshot.prepare_owned_snapshot(
            conn, user, DAY, now=evening, post_close_bar_recovery=True,
        )
    assert issues == () and recovered is not None
    assert seen[-1][3] == fixed


def test_a_batch_never_calls_the_exit_when_the_window_opens_before_the_wire(
    world: SimpleNamespace, monkeypatch
) -> None:
    """A crossing after the per-security check sends nothing: no request and no charge."""
    w = world
    user, licence = w.owner()

    def before() -> dt.datetime:
        return dt.datetime.combine(DAY, dt.time(17, 9, 59), BEIJING)

    def inside() -> dt.datetime:
        return dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)

    def batch() -> None:
        w.scope(user, licence, code=..., codes=[STOCK], max_calls=1)

    # The clock crosses on the way to the wire, after every check this run made.
    w.now = before()
    batch()
    w.before_wire = lambda: setattr(w, "now", inside())
    rc, lines = w.run_all("capture", "--codes", STOCK)
    assert rc == 1 and len(lines) == 1, lines
    assert lines[0].startswith("refused=income_statement_protected_window")
    assert w.calls == [] and w.seen == [] and w.ledger() == (0, 0, 0, 0, 0)
    w.before_wire = None
    # The clock crosses while the reservation rows are being written: they roll back with it.
    spent = income._attempts_for
    looks: list[int] = []

    def crossing(*args: object) -> int:
        used = spent(*args)
        looks.append(1)
        if len(looks) == 2:  # the second read is the one inside the wire gate
            w.now = inside()
        return used

    w.now = before()
    batch()
    monkeypatch.setattr(income, "_attempts_for", crossing)
    rc, lines = w.run_all("capture", "--codes", STOCK)
    assert rc == 1 and len(lines) == 1, lines
    assert lines[0].startswith("refused=income_statement_protected_window")
    assert w.calls == [] and w.seen == [] and w.ledger() == (0, 0, 0, 0, 0)
    monkeypatch.setattr(income, "_attempts_for", spent)
    # The clock crosses after this run's own last look: the exit's wire deadline refuses, and the
    # reservation it had already committed is dropped.
    count = income._attempts
    look = income._refuse_protected_window
    reads: list[int] = []
    crossed: list[int] = []

    def counting(*args: object) -> int:
        reads.append(1)
        return count(*args)

    def looking(conn: object, now: dt.datetime) -> None:
        look(conn, now)
        if len(reads) == 2 and not crossed:  # the look that follows the wire gate's own rows
            crossed.append(1)
            w.now = inside()

    w.now = before()
    batch()
    monkeypatch.setattr(income, "_attempts", counting)
    monkeypatch.setattr(income, "_refuse_protected_window", looking)
    rc, lines = w.run_all("capture", "--codes", STOCK)
    assert rc == 1 and len(lines) == 1, lines
    assert lines[0].startswith("refused=income_statement_protected_window")
    assert w.calls == [] and w.seen == []
    assert w.ledger() == (1, 0, 0, 0, 0)  # the attempt row is dropped, and nothing is charged
    with w.engine.connect() as conn:
        assert conn.execute(select(ingest_request_log.c.status)).scalars().all() == ["dropped"]
    monkeypatch.setattr(income, "_attempts", count)
    monkeypatch.setattr(income, "_refuse_protected_window", look)
    # Nothing above spent the authorisation or the lease: the same batch sends once.
    w.now = before()
    batch()
    rc, lines = w.run_all("capture", "--codes", STOCK)
    assert rc == 0 and len(lines) == 1, lines
    assert _fields(lines[0])["code"] == STOCK and len(w.calls) == 1
    # The dropped attempt of the crossing stays in the log beside this one: nothing was rewritten.
    assert w.ledger() == (2, 1, 1, 2, 1)
    with w.engine.connect() as conn:
        assert sorted(conn.execute(select(ingest_request_log.c.status)).scalars().all()) == [
            "done", "dropped",
        ]


def test_a_batch_authorisation_never_calls_the_exit_through_the_single_entry(
    world: SimpleNamespace,
) -> None:
    """The installed shape decides the rule: ``codes`` never rides the single-security entry."""
    w = world
    user, licence = w.owner()
    inside = dt.datetime.combine(DAY, dt.time(17, 20), BEIJING)
    # A batch authorisation naming this one security, inside the closing window.
    w.now = inside
    w.scope(user, licence, code=..., codes=[STOCK], max_calls=1)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert (rc, out["refused"]) == (1, "income_statement_batch_shape_single_entry"), line
    assert w.calls == [] and w.seen == [] and w.ledger() == (0, 0, 0, 0, 0)
    # The same security at the same instant under the shape this entry has always had.
    w.now = inside
    w.scope(user, licence)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert rc == 0 and out["code"] == STOCK, line
    assert len(w.calls) == 1 and w.ledger() == (1, 1, 1, 2, 1)
    # Outside the window as well: the batch shape belongs to the batch entry, never to this one.
    w.now = dt.datetime.combine(DAY, dt.time(9, 30), BEIJING)
    w.scope(user, licence, code=..., codes=[STOCK], max_calls=1)
    rc, out, line = w.run("capture", "--code", STOCK)
    assert (rc, out["refused"]) == (1, "income_statement_batch_shape_single_entry"), line
    assert len(w.calls) == 1
    rc, lines = w.run_all("capture", "--codes", STOCK)
    assert rc == 0 and len(lines) == 1 and _fields(lines[0])["code"] == STOCK, lines
    assert len(w.calls) == 2
