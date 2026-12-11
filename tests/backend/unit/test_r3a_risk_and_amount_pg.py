"""R3-A contracts over disposable PostgreSQL and a fictional Mairui boundary."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import socket
import threading
import time
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine, insert, select, update

from app.aggregates.market_limits import close_limit_counts
from app.db.tables.daily_bars import outbox
from app.db.tables.market import (
    daily_bars,
    master_runs,
    master_snapshots,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.vendor import master_vendor_batches as batches
from app.ingest import daily_lists, egress, runtime
from app.ingest.upstream import Signal
from app.marketdata import daily_amount_unit, daily_snapshot
from app.master import daily_delivery, mairui_snapshot
from app.reports import dimensions, service
from app.workers import jobs

from tests.backend.unit.test_gbe_gap_582_market_overview_pg import pg_engine as pg_engine
from tests.backend.unit.test_report_close_limits import CODE, DAY, SETTINGS, seed

PARSER_SHA = "0820c6ee037b02ffa4c691a6974516b8d6cd96866b896ad47193c1309edbe623"


def at(hour, minute, second=0, *, day=DAY):
    return dt.datetime.combine(day, dt.time(hour, minute, second), daily_delivery.BEIJING)


def receipt_document(verified_at):
    return dict(
        source="mairui", endpoint=daily_amount_unit.ENDPOINT, field="a", unit="CNY",
        multiplier=1, markets=["SH", "SZ"], received_from=at(17, 0).isoformat(),
        verified_at=verified_at.isoformat(), evidence_sha256="1" * 64, parser_sha256=PARSER_SHA,
    )


def test_amount_unit_registry_is_pinned_to_the_ingest_parser(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DAILY_AMOUNT_UNIT_EVIDENCE", raising=False)
    registry = tmp_path / "daily-amount-unit.json"
    doc = receipt_document(at(17, 29))
    registry.write_text(json.dumps(doc), encoding="utf-8")
    assert doc["parser_sha256"] == daily_amount_unit.parser_sha256()
    assert daily_amount_unit.load_amount_unit(at(17, 30)) is not None
    registry.write_text(json.dumps({**doc, "parser_sha256": "2" * 64}), encoding="utf-8")
    assert daily_amount_unit.load_amount_unit(at(17, 30)) is None


@pytest.fixture
def world(pg_engine, tmp_path, monkeypatch):
    with pg_engine.begin() as conn:
        owner, licence = seed(conn)
    grant = daily_delivery.Grant(owner, licence, uuid.uuid4(), at(17, 0), at(20, 0), "fixture")
    monkeypatch.setattr(daily_lists, "read_grant", lambda: grant)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    return SimpleNamespace(
        engine=pg_engine, owner=owner, licence=licence, grant=grant,
        path=tmp_path, stamp=at(17, 10),
    )


def request(world, when):
    with world.engine.begin() as conn:
        return daily_delivery.request(conn, world.grant, when)


def process(world, bid, pause, secret_loader=None):
    return daily_lists.process(
        world.engine, bid, world.grant, clock=lambda: world.stamp, pause=pause,
        secret_loader=secret_loader or Mock(return_value="fixture-access"),
        stop=world.path / "STOP", halt=world.path / "HALTED", temp=world.path / "daily.tmp",
    )


def fake_lists(world, monkeypatch, on_wire: Callable):
    def synthetic_get(*, path, wire_deadline, read_deadline, **kwargs):
        assert wire_deadline == at(17, 14, 15)
        assert read_deadline == at(17, 14, 50)
        kwargs["before_send"]()
        with egress.single_egress(world.engine) as other:
            assert other is None
        on_wire(path)
        return SimpleNamespace(status=200, body=[{"dm": CODE, "mc": "合成"}], signal=Signal.OK)

    monkeypatch.setattr(egress, "mairui_get", synthetic_get)


def assert_lease_released(engine: Engine):
    with egress.single_egress(engine) as lease:
        assert lease is not None


def rows(world, bid):
    with world.engine.connect() as conn:
        batch = conn.execute(select(batches).where(batches.c.id == bid)).one()
        parent = conn.execute(select(master_runs).where(master_runs.c.id == batch.master_run_id)).one()
    return batch, parent


def assert_expired(world, bid, attempted):
    batch, parent = rows(world, bid)
    assert (batch.status, batch.error_code) == ("expired", "deadline_exceeded")
    assert parent.stats["attempted"] == attempted
    assert_lease_released(world.engine)
    assert not (world.path / "HALTED").exists()
    with world.engine.begin() as conn:
        for _ in range(2):
            assert daily_delivery.apply_batch(
                conn, bid, now=world.stamp, cfg=SETTINGS.business.securities.master, root=world.path,
            ) == parent.id
    batch, parent = rows(world, bid)
    assert (batch.status, parent.status, parent.finished_at) == ("expired", "failed", world.stamp)


def test_request_window_and_late_worker_zero_send(world, monkeypatch):
    monkeypatch.setattr(jobs, "_engine", lambda _: world.engine)
    for now, allowed in (
        (at(17, 9, 59), False), (at(17, 10), True), (at(17, 11, 44), True),
        (at(17, 11, 45), False), (at(17, 16), False),
    ):
        scheduled = {task for task, _, _ in jobs.slot_jobs(SETTINGS, now)}
        assert (jobs.MAIRUI_SNAPSHOT in scheduled) is allowed
    assert request(world, at(17, 9, 59)) is None
    assert request(world, at(17, 11, 45)) is None
    bid = request(world, at(17, 11, 44))
    assert bid is not None
    assert request(world, at(17, 12)) == bid
    batch, parent = rows(world, bid)
    assert batch.deadline_at == at(17, 14, 15)
    assert (parent.trigger, parent.stats["scheduled_slot"]) == ("beat_1800", "beat_1710")
    world.stamp = at(17, 11, 45)
    pause, wire, loader = Mock(), Mock(), Mock()
    fake_lists(world, monkeypatch, wire)
    assert process(world, bid, pause, loader) == "expired"
    pause.assert_not_called()
    wire.assert_not_called()
    loader.assert_not_called()
    assert_expired(world, bid, [])


def test_read_deadline_is_forwarded_to_a_generic_transport_mock(world, monkeypatch):
    bid = request(world, world.stamp)
    transport = Mock(return_value=SimpleNamespace(
        status=200, body=[{"dm": CODE, "mc": "合成"}], signal=Signal.OK,
    ))
    monkeypatch.setattr(egress, "mairui_get", transport)
    pause = Mock()
    assert process(world, bid, pause) == "fetched"
    assert transport.call_count == 3 and pause.call_count == 2
    for call in transport.call_args_list:
        assert call.kwargs["wire_deadline"] == at(17, 14, 15)
        assert call.kwargs["read_deadline"] == at(17, 14, 50)
    assert_lease_released(world.engine)


@pytest.mark.parametrize("successful_calls", [1, 2])
def test_deadline_expires_before_the_next_pause(world, monkeypatch, successful_calls):
    bid = request(world, world.stamp)
    calls, waits = [], []

    def on_wire(path):
        calls.append(path)
        if len(calls) == successful_calls:
            world.stamp = at(17, 13, 15)

    def pause(seconds):
        waits.append(seconds)
        world.stamp += dt.timedelta(seconds=seconds)

    fake_lists(world, monkeypatch, on_wire)
    assert process(world, bid, pause) == "expired"
    assert calls == list(daily_lists.PATHS.values())[:successful_calls]
    assert waits == [60] * (successful_calls - 1)
    assert_expired(world, bid, list(daily_delivery.LISTS[:successful_calls]))


@pytest.mark.parametrize("phase", ["connect", "header", "body"])
def test_wire_cutoff_keeps_at_most_one_attempt_and_releases_lease(world, monkeypatch, phase):
    bid = request(world, world.stamp)
    wire, pause = Mock(), Mock()

    def on_wire(path):
        if phase == "connect":
            world.stamp = at(17, 14, 15)
            raise egress.EgressDenied("wire_authorization_denied")
        wire(path)
        world.stamp = at(17, 14, 50)
        if phase == "header":
            raise egress.WireNetworkError("uncertain_network_result")
        raise egress.IncompleteResponseError()

    fake_lists(world, monkeypatch, on_wire)
    if phase == "connect":
        assert process(world, bid, pause) == "expired"
        wire.assert_not_called()
        assert_expired(world, bid, [daily_delivery.LISTS[0]])
    else:
        assert process(world, bid, pause) == "failed"
        wire.assert_called_once_with(daily_lists.PATHS[daily_delivery.LISTS[0]])
        batch, parent = rows(world, bid)
        assert batch.error_code == "daily_collection_failed_no_retry"
        assert parent.stats["attempted"] == [daily_delivery.LISTS[0]]
        assert not (world.path / "HALTED").exists()
    world.stamp = at(17, 15)
    assert_lease_released(world.engine)
    assert process(world, bid, pause) == "noop"
    pause.assert_not_called()



def test_transport_rechecks_wire_deadline_after_slow_dns(monkeypatch):
    now = at(17, 14, 14)

    def resolve(*_args, **_kwargs):
        nonlocal now
        now = at(17, 14, 15)
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]

    def before_connect():
        if now >= at(17, 14, 15):
            raise egress._BeforeRequestError from egress.EgressDenied("wire_authorization_denied")

    socket_factory = Mock()
    monkeypatch.setattr(egress.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(egress.socket, "socket", socket_factory)
    monkeypatch.setattr(egress.ng, "register_resolved_ip", Mock())
    with pytest.raises(egress._BeforeRequestError) as denied:
        egress._https_get("/hslt/list/", "fixture-access", before_connect=before_connect)
    assert isinstance(denied.value.__cause__, egress.EgressDenied)
    assert denied.value.__cause__.code == "wire_authorization_denied"
    socket_factory.assert_not_called()


@pytest.mark.parametrize("phase", ["header", "body"])
def test_slow_socketpair_read_releases_daily_lease_at_handoff(world, monkeypatch, phase):
    if "read_remaining" not in inspect.signature(egress._https_get).parameters:
        pytest.skip("R3-B transport must be integrated for this socketpair test")
    bid = request(world, world.stamp)
    wire = Mock()
    pause = Mock()

    def on_wire(path):
        world.stamp = at(17, 14, 14)
        wire(path)
        client, server = socket.socketpair()

        def respond():
            try:
                with server:
                    server.recv(4096)
                    if phase == "body":
                        server.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 45\r\n\r\n")
                    for byte in b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]":
                        server.sendall(bytes([byte]))
                        time.sleep(0.018)
            except OSError:
                return

        with client, monkeypatch.context() as transport:
            worker = threading.Thread(target=respond, daemon=True)
            worker.start()
            try:
                transport.setattr(egress.socket, "getaddrinfo", lambda *a, **k: [
                    (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
                ])
                transport.setattr(egress.socket, "socket", Mock())
                transport.setattr(egress.ng, "register_resolved_ip", Mock())
                tls = Mock()
                tls.wrap_socket.return_value = client
                transport.setattr(egress.ssl, "create_default_context", lambda: tls)
                started = time.monotonic()
                with pytest.raises(
                    egress.IncompleteResponseError if phase == "body" else egress.WireNetworkError,
                ) as raised:
                    egress._https_get(
                        path, "fixture-access",
                        read_remaining=lambda: started + 0.16 - time.monotonic(),
                    )
                assert time.monotonic() - started < 0.60
                world.stamp = at(17, 14, 50)
                raise raised.value
            finally:
                client.close()
                worker.join(timeout=1)
                assert not worker.is_alive()

    fake_lists(world, monkeypatch, on_wire)
    assert process(world, bid, pause) == "failed"
    wire.assert_called_once()
    pause.assert_not_called()
    assert not (world.path / "HALTED").exists()
    batch, parent = rows(world, bid)
    assert batch.error_code == "daily_collection_failed_no_retry"
    assert parent.stats["attempted"] == [daily_delivery.LISTS[0]]
    world.stamp = at(17, 15)
    assert_lease_released(world.engine)


def test_mairui_risk_preserves_official_listing_for_both_readers(world):
    with world.engine.begin() as conn:
        before, = conn.execute(select(security_listing_status_history)).all()
        conn.execute(insert(trading_calendar).values(date=DAY + dt.timedelta(days=1), is_open=False))
        run_id = mairui_snapshot.apply_delivery(
            conn, mairui_snapshot.DailyNames({CODE: "ST虚构"}, at(17, 13), mairui_snapshot.DATASETS),
            now=at(17, 14), cfg=SETTINGS.business.securities.master, root=world.path,
        )
        run = conn.execute(select(master_runs).where(master_runs.c.id == run_id)).one()
        assert (run.status, run.trigger, run.stats["scheduled_slot"]) == ("ok", "beat_1800", "beat_1710")
        assert conn.execute(select(security_listing_status_history)).all() == [before]
        stock = dict(conn.execute(select(securities).where(securities.c.code == CODE)).mappings().one())
        assert stock["listing_status"] == "listed"
        assert stock["field_sources"] == {"list_date": "exchange", "risk_flag": "mairui_list"}
        assert conn.scalar(
            select(master_snapshots.c.source)
            .join(security_risk_flag_history, security_risk_flag_history.c.snapshot_id == master_snapshots.c.id)
            .where(security_risk_flag_history.c.valid_until.is_(None))
        ) == "mairui_list"
        bar = conn.execute(select(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY,
        )).mappings().one()
        counts = close_limit_counts(conn, [stock], {CODE: bar}, DAY, at(17, 30), licence=world.licence)
        assert counts.verified == 1
        flags = mairui_snapshot.latest_visible_flags(
            conn, CODE, as_of=at(9, 30, day=DAY + dt.timedelta(days=1)),
        )
        assert (flags["f.is_st"], flags["f.is_delisting_period"]) == (True, False)
        assert flags["data_as_of"] == at(17, 10)
        conn.execute(update(security_listing_status_history).values(reason="missing_from_list"))
        assert mairui_snapshot.latest_visible_flags(
            conn, CODE, as_of=at(10, 0, day=DAY + dt.timedelta(days=1)),
        )["f.is_st"] is None


def seed_receipt(conn, world, received, sequence):
    ob_id, run_id = uuid.uuid4(), uuid.uuid4()
    started = received - dt.timedelta(seconds=1)
    conn.execute(insert(pipeline_runs).values(
        id=run_id, kind="daily_batch", run_date=DAY, step="daily_bars.fetch",
        status="ok", started_at=started, finished_at=received,
        stats={
            "inserted": 1, "fetched_at": received.astimezone(dt.UTC).isoformat(),
            "amount_parser_sha256": PARSER_SHA,
        },
    ))
    conn.execute(insert(outbox).values(
        id=ob_id, pipeline_run_id=run_id, user_id=world.owner, source_licence_id=world.licence,
        receipt_id=uuid.uuid4(), receipt_digest="1" * 64, kind="mairui_daily_bars",
        idempotency_key=str(ob_id), trade_date=DAY, batch_kind="daily", batch_seq=sequence,
        status="done", finished_at=received,
    ))
    conn.execute(insert(ingest_request_log).values(
        id=uuid.uuid4(), priority="P1", requester="ingest", licence_id=world.licence,
        dataset="daily_bars", endpoint_key="daily_bars.history", symbols_count=1,
        dedup_key=f"transport:{ob_id}:{CODE}:{DAY}:{DAY}:{uuid.uuid4()}",
        status="done", http_status=200, requested_at=started, finished_at=received,
    ))


def amount_evidence(report):
    return next(e for e in report.body["evidence"] if e["id"] == CODE + ":dimension:f.amount")


def test_regular_and_recovery_amount_use_their_own_pit_receipts(world, monkeypatch):
    registry = world.path / "daily-amount-unit.json"
    registry.write_text(json.dumps(receipt_document(at(17, 29))), encoding="utf-8")
    monkeypatch.setenv("DAILY_AMOUNT_UNIT_EVIDENCE", str(registry))
    with world.engine.begin() as conn:
        seed_receipt(conn, world, at(17, 20), 0)
        first, _ = daily_snapshot.build_owned_snapshot(conn, world.owner, DAY, now=at(17, 30))
        assert first is not None
        service.build(conn, world.owner, DAY, at(17, 30))
        original = service.latest(conn, world.owner, DAY)
        proof = amount_evidence(original)
        assert (proof["epistemic_type"], proof["unit"]) == ("fact", "CNY")

        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY,
        ).values(fetched_at=at(18, 56), amount=2000))
        older = DAY - dt.timedelta(days=1)
        conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == older,
        ).values(fetched_at=at(18, 56)))
        seed_receipt(conn, world, at(18, 56), 1)
        recovered, _ = daily_snapshot.build_owned_snapshot(
            conn, world.owner, DAY, now=at(19, 0), post_close_bar_recovery=True,
        )
        assert recovered is not None and recovered != first
        data = dimensions.load_inputs(
            conn, world.owner, CODE, DAY, at(19, 0), post_close_bar_recovery=True,
        )
        assert data["cutoff"] == at(17, 30)
        assert all(row["trade_date"] != older.isoformat() for row in data["raw"]["bars"])
        ordinary = dimensions.load_inputs(conn, world.owner, CODE, DAY, at(19, 0))
        assert ordinary["frame"]["features"]["f.amount"] is None
        service.build(conn, world.owner, DAY, at(19, 0), post_close_bar_recovery=True)
        final = service.latest(conn, world.owner, DAY)
        proof = amount_evidence(final)
        assert final.revision > original.revision
        assert (proof["epistemic_type"], proof["unit"], proof["value"]) == ("fact", "CNY", "2000.0000")
        assert dt.datetime.fromisoformat(proof["fetched_at"]) == at(18, 56)
