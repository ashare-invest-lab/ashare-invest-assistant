"""Independent B red cases from ai.2; copied as acceptance evidence."""
from __future__ import annotations

import http.client
from unittest.mock import Mock

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.ops import ingest_request_log
from app.ingest import egress
from app.ingest.daily_bars_consumer import _transport_evidence
from app.ingest.egress import mairui_get as isolated_egress
from app.ingest.state import Priority
from sqlalchemy import select

from tests.backend.unit.test_daily_bars_consumer_c2 import world as c2_world  # noqa: F401
from tests.backend.unit.test_daily_bars_recover_552_halt import wire_world  # noqa: F401

PATH = "/synthetic/999991.SH/"


def observer_for(world):
    with world.engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS ops")
        ingest_request_log.create(conn, checkfirst=True)
    item = {"source_licence_id": world.grant.licence_id}
    return _transport_evidence(world.engine, __import__("uuid").uuid4(), item, {}, Priority.P1)


def call_real(world, observer):
    with egress.single_egress(world.engine) as lease:
        return isolated_egress(
            lease=lease, core=world.core, engine=world.engine,
            licence_id=world.grant.licence_id, user_id=world.grant.user_id,
            path=PATH, secret="synthetic", priority=Priority.P1,
            clock=lambda: world.grant.start, stop=world.root / "STOP",
            halt=world.root / "HALTED", on_transport=observer,
            persist_network_backoff=True,
        )


def test_before_wire_network_failure_leaves_dropped_evidence(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    observe = observer_for(world)
    address = (egress.socket.AF_INET, egress.socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))
    monkeypatch.setattr(egress.socket, "getaddrinfo", Mock(return_value=[address]))
    raw = Mock()
    raw.connect.side_effect = OSError("synthetic connect refusal")
    monkeypatch.setattr(egress.socket, "socket", Mock(return_value=raw))
    result = call_real(world, observe)
    assert (result.status, result.signal.value) == (0, "network")
    assert raw.connect.call_count == 1
    with world.engine.connect() as conn:
        paused = conn.scalar(select(user_data_licences.c.paused_until))
        rows = conn.execute(select(ingest_request_log)).mappings().all()
    assert paused is not None
    assert len(rows) == 1
    assert rows[0]["status"] == "dropped"
    assert rows[0]["http_status"] is None


def test_http_200_header_survives_body_read_failure(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    observe = observer_for(world)
    address = (egress.socket.AF_INET, egress.socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))
    monkeypatch.setattr(egress.socket, "getaddrinfo", Mock(return_value=[address]))
    monkeypatch.setattr(egress.ng, "register_resolved_ip", Mock())
    monkeypatch.setattr(egress.socket, "socket", Mock())
    monkeypatch.setattr(egress.ssl, "create_default_context", Mock())
    response = Mock(status=200)
    response.read.side_effect = http.client.HTTPException("incomplete_response")
    wire = Mock()
    wire.getresponse.return_value = response
    monkeypatch.setattr(egress.http.client, "HTTPSConnection", Mock(return_value=wire))
    with pytest.raises(egress.WireNetworkError, match="transport_or_response_failed_no_retry"):
        call_real(world, observe)
    wire.request.assert_called_once_with("GET", PATH + "synthetic")
    response.read.assert_called_once()
    with world.engine.connect() as conn:
        row = conn.execute(select(ingest_request_log)).mappings().one()
    assert (row["status"], row["http_status"], row["mairui_code"]) == (
        "failed", 200, "incomplete_response"
    )
