"""Transport evidence rows are fixed, deduplicated and never affect delivery."""
from __future__ import annotations

import uuid

from app.db.tables.ops import ingest_request_log
from app.ingest import egress as _egress
from app.ingest.daily_bars_consumer import _transport_evidence
from app.ingest.state import Priority
from sqlalchemy import select

_REAL_GET = _egress.mairui_get

from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_daily_bars_recover_552_halt import wire_world  # noqa: F401


def test_evidence_rows_are_fixed_and_deduplicated(c2_world):  # noqa: F811
    engine = c2_world.engine
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    item_id = uuid.uuid4()
    item = {"priority": "P1", "source_licence_id": uuid.uuid4()}
    audit = {"reserved": 1}
    observe = _transport_evidence(engine, item_id, item, audit, Priority.P1)
    base = {"path": "/synthetic/999991.SH/", "code": "999991.SH", "start": "2026-11-19",
            "end": "2026-11-19", "attempt_id": "a1"}
    observe("pre_send", {**base, "reason": "rejected"})
    observe("wire", {**base, "http_status": None})
    observe("response", {**base, "http_status": 200, "classification": "ok", "latency_ms": 5})
    observe("settled", {**base})
    with engine.connect() as conn:
        first_finished = conn.scalar(select(ingest_request_log.c.finished_at).where(
            ingest_request_log.c.status == "done"))
    observe("settled", {**base})
    observe("response", {**base, "http_status": 200, "classification": "ok", "latency_ms": 5})
    observe("wire", {**base, "http_status": None})
    observe("error", {**base, "token": "uncertain_network_result"})
    with engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log).order_by(ingest_request_log.c.requested_at)).mappings().all()
        late_finished = conn.scalar(select(ingest_request_log.c.finished_at).where(
            ingest_request_log.c.status == "done"))
    assert len(rows) == 2
    assert [row["status"] for row in rows] == ["dropped", "done"]
    assert first_finished is not None and late_finished == first_finished
    assert all(row["endpoint_key"] == "daily_bars.history" for row in rows)
    assert all("999991.SH" in row["dedup_key"] for row in rows)


def test_evidence_write_failure_is_swallowed(c2_world, monkeypatch):  # noqa: F811
    engine = c2_world.engine
    item = {"priority": "P1", "source_licence_id": uuid.uuid4()}
    audit = {"reserved": 1}
    observe = _transport_evidence(engine, uuid.uuid4(), item, audit, Priority.P1)
    def boom():
        raise RuntimeError("write failed")
    monkeypatch.setattr(engine, "begin", boom)
    observe("wire", {"path": "/synthetic/999991.SH/", "code": "999991.SH",
                     "start": "2026-11-19", "end": "2026-11-19"})
    assert audit["transport_evidence_write_failed"] is True


def test_three_readers_see_lifecycle_without_pollution(c2_world):  # noqa: F811
    from datetime import UTC, datetime

    from app.licences.ingest_status import _errors_24h, _oldest_queued
    from app.licences.service import call_counts

    engine = c2_world.engine
    licence_id = uuid.uuid4()
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    item = {"priority": "P1", "source_licence_id": licence_id}
    now = datetime.now(UTC)
    observe = _transport_evidence(engine, uuid.uuid4(), item, {"reserved": 1}, Priority.P1)
    base = {"path": "/synthetic/999991.SH/", "code": "999991.SH",
            "start": "2026-11-19", "end": "2026-11-19"}
    observe("pre_send", {**base, "reason": "rejected"})
    observe("wire", {**base, "http_status": None})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {"P1": 0}
        assert call_counts(conn, [licence_id]) == {}
    observe("response", {**base, "http_status": 200, "classification": "ok", "latency_ms": 3})
    observe("settled", {**base})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {}
        assert call_counts(conn, [licence_id]) == {licence_id: (1, 1)}
    audit = {"reserved": 2}
    observe2 = _transport_evidence(engine, uuid.uuid4(), item, audit, Priority.P1)
    observe2("wire", {**base, "attempt_id": "a2", "http_status": None})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {"P1": 0}
    observe2("error", {**base, "attempt_id": "a2", "token": "uncertain_network_result"})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {}
        assert _errors_24h(conn, now) == [{"upstream_code": "uncertain_network_result",
                                           "count": 1}]
        first = conn.execute(select(ingest_request_log).where(
            ingest_request_log.c.status == "done")).mappings().one()
        assert (first["status"], first["http_status"]) == ("done", 200)


def _run_real(world, monkeypatch, transport, item=None):
    from app.ingest import daily_bars as bars
    from app.ingest import egress, runtime

    from tests.backend.unit import test_daily_bars_consumer_c2 as c2

    real_get = _REAL_GET
    def wrapped(**kwargs):
        return real_get(**kwargs, transport=transport)
    monkeypatch.setattr(egress, "mairui_get", wrapped)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: world.core)
    monkeypatch.setattr(bars, "history_path", lambda code: f"/synthetic/{code}/")
    source = bars.MairuiDailyBarsSource(secret_loader=lambda *_: "synthetic")
    if item is None:
        item = c2.queue(world, seq=0, kind="backfill")
    outcome = c2.process(world, item, transport=source)
    return outcome, item


def test_normal_process_lifecycle(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    def transport(path, secret, query="", decimal=False):
        day = query.split("st=")[1].split("&")[0]
        return 200, [{"t": day, "o": 10, "h": 11, "l": 9, "c": 10, "pc": 10,
                      "v": 1, "a": 10, "sf": 0}]
    outcome, _item = _run_real(world, monkeypatch, transport)
    assert outcome in {"done", "failed", "halted", "pending", "yielded"}
    with world.engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log).order_by(
            ingest_request_log.c.requested_at)).mappings().all()
    assert rows and any(row["status"] == "done" for row in rows)
    done = [row for row in rows if row["status"] == "done"]
    assert all(row["http_status"] == 200 and row["latency_ms"] is not None for row in done)


def test_connect_failure_marks_unknown(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    def transport(path, secret, query="", decimal=False):
        raise OSError("fictional connect failure")
    outcome, _ = _run_real(world, monkeypatch, transport)
    assert outcome in {"halted", "failed"}
    with world.engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log)).mappings().all()
    assert len(rows) == 1
    assert (rows[0]["status"], rows[0]["http_status"]) == ("failed", None)
    assert rows[0]["mairui_code"] == "unknown_network_result"


def test_presend_shared_reject_is_dropped_without_transport(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    called = []
    def transport(*_args, **_kwargs):
        called.append(1)
        return 200, []
    def reject(*_args, **_kwargs):
        raise _egress.EgressDenied("shared_pause")
    monkeypatch.setattr(_egress, "_check_operator_pause", reject)
    outcome, _ = _run_real(world, monkeypatch, transport)
    assert outcome in {"delayed", "failed"}
    assert called == []
    with world.engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log)).mappings().all()
    assert [row["status"] for row in rows] == ["dropped"]


def test_explicit_limit_is_failed(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    def transport(*_args, **_kwargs):
        return 429, None
    outcome, _ = _run_real(world, monkeypatch, transport)
    assert outcome in {"halted", "failed"}
    with world.engine.connect() as conn:
        row = conn.execute(select(ingest_request_log)).mappings().one()
    assert row["status"] == "failed"
    assert row["http_status"] == 429


def test_settle_failure_keeps_response_row(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    def transport(path, secret, query="", decimal=False):
        day = query.split("st=")[1].split("&")[0]
        return 200, [{"t": day, "o": 10, "h": 11, "l": 9, "c": 10, "pc": 10,
                      "v": 1, "a": 10, "sf": 0}]
    def boom(*_args, **_kwargs):
        raise RuntimeError("fictional settle failure")
    monkeypatch.setattr(_egress.pacing, "settle", boom)
    outcome, _item = _run_real(world, monkeypatch, transport)
    assert outcome in {"failed", "halted", "pending", "delayed"}
    with world.engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log)).mappings().all()
    assert len(rows) == 1
    assert rows[0]["status"] == "done" and rows[0]["http_status"] == 200
    assert rows[0]["finished_at"] is None


def test_repeated_process_adds_no_evidence(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    def transport(path, secret, query="", decimal=False):
        day = query.split("st=")[1].split("&")[0]
        return 200, [{"t": day, "o": 10, "h": 11, "l": 9, "c": 10, "pc": 10,
                      "v": 1, "a": 10, "sf": 0}]
    _outcome, item = _run_real(world, monkeypatch, transport)
    _run_real(world, monkeypatch, transport, item=item)
    with world.engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log)).mappings().all()
    assert len(rows) == 2
