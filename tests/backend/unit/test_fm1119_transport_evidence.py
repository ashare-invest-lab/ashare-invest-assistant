"""Transport evidence rows are fixed, deduplicated and never affect delivery."""
from __future__ import annotations

import uuid

from app.db.tables.ops import ingest_request_log
from app.ingest.daily_bars_consumer import _transport_evidence
from app.ingest.state import Priority
from sqlalchemy import select

from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401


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
            "end": "2026-11-19"}
    observe("pre_send", {**base, "reason": "rejected"})
    observe("wire", {**base, "http_status": None})
    observe("response", {**base, "http_status": 200, "classification": "ok", "latency_ms": 5})
    observe("settled", {**base})
    observe("response", {**base, "http_status": 200, "classification": "ok", "latency_ms": 5})
    observe("wire", {**base, "http_status": None})
    observe("error", {**base, "token": "uncertain_network_result"})
    with engine.connect() as conn:
        rows = conn.execute(select(ingest_request_log).order_by(ingest_request_log.c.requested_at)).mappings().all()
    assert len(rows) == 2
    assert [row["status"] for row in rows] == ["dropped", "done"]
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
    observe2("wire", {**base, "http_status": None})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {"P1": 0}
    observe2("error", {**base, "token": "uncertain_network_result"})
    with engine.connect() as conn:
        assert _oldest_queued(conn, now) == {}
        assert _errors_24h(conn, now) == [{"upstream_code": "uncertain_network_result",
                                           "count": 1}]
        first = conn.execute(select(ingest_request_log).where(
            ingest_request_log.c.dedup_key.like("%:1"))).mappings().one()
        assert (first["status"], first["http_status"]) == ("done", 200)
