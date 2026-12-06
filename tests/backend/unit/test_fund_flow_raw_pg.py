"""One authorised range through the registered CLI and the real shared exit, with a synthetic transport."""

import datetime as dt
import hashlib
import json
import os
import uuid

from app.cli import __main__ as cli
from app.config import Settings
from app.db.tables.licences import mairui_egress_limits
from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_lists, egress, fund_flow_raw as flow
from sqlalchemy import func, insert, select
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine
from tests.backend.unit.test_gbe_gap_582_market_overview_pg import seed_owner


def test_fund_flow_capture_and_scoped_replay(pg_engine, monkeypatch, tmp_path):
    end = dt.date(2026, 12, 4)
    start = dt.date(2026, 11, 9)
    now = dt.datetime.combine(end, dt.time(14), dt.UTC)
    days = [start + dt.timedelta(days=n) for n in range((end - start).days + 1)]
    with pg_engine.begin() as conn:
        conn.execute(
            insert(securities),
            [
                dict(code="600001.SH", exchange="SH", type="stock", name="合成沪股"),
                dict(code="000002.SZ", exchange="SZ", type="stock", name="合成深股"),
            ],
        )
        owner, licence = seed_owner(conn)
        _, foreign = seed_owner(conn)
        conn.execute(
            insert(trading_calendar), [dict(date=d, is_open=d.weekday() < 5) for d in days]
        )
    path = tmp_path / "scope.json"
    monkeypatch.setattr(flow, "AUTHORIZATION", path)
    if os.getuid() != 0:
        monkeypatch.setattr(flow.daily_bars, "_receipt_permission_ok", lambda p: p == path)
    doc = dict(
        kind=flow.KIND,
        user_id=str(owner),
        licence_id=str(licence),
        receipt_id=str(uuid.uuid4()),
        start=str(start),
        end=str(end),
        codes=["600001.SH", "000002.SZ"],
        max_calls=1,
        not_before=(now - dt.timedelta(days=1)).isoformat(),
        expires_at=(now + dt.timedelta(days=1)).isoformat(),
    )

    def install(spec):
        staging = path.with_suffix(".next")
        staging.write_text(json.dumps(spec))
        staging.chmod(0o444)
        staging.replace(path)

    install(doc)
    code = doc["codes"][0]
    payload = json.dumps(
        [
            dict(t=str(d), zmbtdcje="123456789012345.1234", zmbddcje=0, zmstdcje=None, zmsddcje=1)
            for d in days
            if d.weekday() < 5
        ],
        indent=1,
    ).encode()
    calls = []
    revoke = False

    def fake(path_, secret, query, *, decimal, at_wire, on_response, on_raw_response):
        nonlocal now
        if revoke:
            install(doc | {"max_calls": 2})
        at_wire()
        calls.append((path_, query))
        now += dt.timedelta(seconds=3)
        on_raw_response(payload)
        return 200, json.loads(payload)

    cfg = Settings(_env_file=None, redis_url=None)
    monkeypatch.setattr(egress, "get_settings", lambda: cfg)
    monkeypatch.setattr(egress, "_https_get", fake)
    monkeypatch.setitem(egress.mairui_get.__kwdefaults__, "transport", fake)
    monkeypatch.setattr(daily_lists, "credential", lambda *_: "fixture-credential")
    command = cli.COMMANDS["fund-flow-raw"]

    def run(*args):
        return command(list(args), engine=pg_engine, settings=cfg, clock=lambda: now)

    install(doc | {"codes": ["600001.SZ"]})
    assert run("capture", "--code", "600001.SZ") == 1 and calls == []
    install(doc)
    revoke = True
    assert run("capture", "--code", code) == 1 and calls == []
    install(doc)
    revoke = False
    assert run("capture", "--code", code) == 0
    assert run("capture", "--code", code) == 0
    target = tmp_path / "raw.json"
    assert run("read", "--code", code, "--output", str(target)) == 0
    assert target.read_bytes() == payload
    counter = mairui_egress_limits.c
    shared = select(counter.http_attempts, counter.quota_units).where(counter.scope == "provider")
    with pg_engine.connect() as conn:
        charged = conn.execute(shared).one()
    assert run("capture", "--code", doc["codes"][1]) == 1
    with pg_engine.connect() as conn:
        assert conn.execute(shared).one() == charged
    install(doc | {"licence_id": str(foreign)})
    assert run("read", "--code", code) == run("capture", "--code", code) == 1
    assert calls == [("/hsstock/history/transaction/600001/", "?st=20261109&et=20261204")]
    with pg_engine.connect() as conn:
        r = conn.execute(select(raw_payloads).where(raw_payloads.c.endpoint == flow.ENDPOINT)).one()
        log = conn.execute(
            select(ingest_request_log).where(ingest_request_log.c.id == r.request_id)
        ).one()
        assert log.status == "done" and log.http_status == 200 and log.licence_id == licence
        assert log.requested_at == now - dt.timedelta(seconds=3)
        assert r.fetched_at == log.finished_at == now and log.dataset == flow.DATASET
        assert log.priority == "P2" and log.dedup_key == r.params_hash
        assert (
            r.body_hash == hashlib.sha256(payload).hexdigest() and r.body["request"]["code"] == code
        )
        assert (
            conn.scalar(select(func.count()).where(ingest_request_log.c.dataset == flow.DATASET))
            == 1
        )
    install(doc)
    for bad, original in [
        ({"status": "failed", "http_status": 503}, {"status": "done", "http_status": 200}),
        ({"licence_id": foreign}, {"licence_id": licence}),
        ({"dedup_key": "another-stock-window"}, {"dedup_key": log.dedup_key}),
        ({"finished_at": None}, {"finished_at": now}),
    ]:
        wire = ingest_request_log.update().where(ingest_request_log.c.id == r.request_id)
        with pg_engine.begin() as conn:
            conn.execute(wire.values(**bad))
        rejected = tmp_path / "unqualified.json"
        assert run("read", "--code", code, "--output", str(rejected)) == 1
        assert run("capture", "--code", code) == 1
        assert not rejected.exists() and len(calls) == 1
        with pg_engine.begin() as conn:
            conn.execute(wire.values(**original))
    row = json.loads(payload)[0] | {"code": code, "symbol": doc["codes"][1]}
    assert not flow._matches([row], code, tuple(days))
