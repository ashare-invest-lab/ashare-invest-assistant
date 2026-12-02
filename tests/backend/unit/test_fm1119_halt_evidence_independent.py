"""Independent red case from ai.2 (G-INCIDENT-FM1119-HALT-EVIDENCE); copied as acceptance evidence."""

from __future__ import annotations

import datetime as dt

import pytest
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars as bars
from app.ingest import daily_bars_consumer as consumer
from app.ingest import egress, runtime
from app.ingest.upstream import Signal
from sqlalchemy import func, select

from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit.test_daily_bars_recover_552_halt import wire_world  # noqa: F401

c2_world = c2.world


def test_network_classification_survives_two_segments(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    with world.engine.begin() as conn:
        ingest_request_log.create(conn)
    calls = []

    def fake_egress(**kwargs):
        calls.append(kwargs["path"])
        if len(calls) == 1:
            kwargs["before_send"]()
            row = {
                "t": c2.DAY.isoformat(), "o": 10, "h": 11, "l": 9, "c": 10,
                "pc": 10, "v": 312, "a": 3120, "sf": 0,
            }
            return egress.EgressResult(200, [row], Signal.OK, [])
        if len(calls) == 2:
            return egress.EgressResult(0, None, Signal.NETWORK, [])
        kwargs["before_send"]()
        raise egress.WireNetworkError("uncertain_network_result")

    monkeypatch.setattr(egress, "mairui_get", fake_egress)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: world.core)
    monkeypatch.setattr(bars, "history_path", lambda code: f"/synthetic/{code}/")
    source = bars.MairuiDailyBarsSource(secret_loader=lambda *_: "synthetic")
    first = c2.queue(world, seq=0, kind="backfill")
    first_outcome = c2.process(world, first, transport=source)
    first_saved = consumer.ITEMS.where(consumer.outbox.c.id == first)
    with world.engine.connect() as conn:
        first_row = conn.execute(first_saved).mappings().one()
    assert first_outcome == "failed"
    assert first_row["stats"]["response"] == {
        "http_status": None,
        "business_code": None,
        "classification": "network",
        "recognized_at": first_row["stats"]["response"]["recognized_at"],
    }
    assert first_row["stats"]["reserved"] == 1
    assert first_row["stats"]["settled"] == 1
    assert first_row["stats"]["inserted"] == 1

    monkeypatch.setattr(c2, "NOW", c2.NOW + dt.timedelta(seconds=60))
    assert consumer._resume(
        world.engine,
        grant_reader=lambda _: world.grant,
        clock=lambda: c2.NOW,
        stop=world.root / "STOP",
        halt=world.root / "HALTED",
    )
    resumed = next(row.id for row in c2.facts(world)[0] if row.batch_seq == 1)
    assert c2.process(world, resumed, transport=source) == "halted"
    resumed_saved = consumer.ITEMS.where(consumer.outbox.c.id == resumed)
    with world.engine.connect() as conn:
        resumed_row = conn.execute(resumed_saved).mappings().one()
        logged = conn.scalar(select(func.count()).select_from(ingest_request_log))
    assert calls == ["/synthetic/999991.SH/", "/synthetic/999992.SH/", "/synthetic/999992.SH/"]
    assert logged == 0
    assert resumed_row["stats"]["reserved"] == 1
    assert resumed_row["stats"]["settled"] == 0
    assert (
        resumed_row["error_code"],
        resumed_row["stats"].get("response", {}).get("classification"),
    ) == ("daily_bars_network", "network")


def _run_first_page(world, monkeypatch, fake):
    monkeypatch.setattr(egress, "mairui_get", fake)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: world.core)
    monkeypatch.setattr(bars, "history_path", lambda code: f"/synthetic/{code}/")
    source = bars.MairuiDailyBarsSource(secret_loader=lambda *_: "synthetic")
    item = c2.queue(world, seq=0, kind="backfill")
    outcome = c2.process(world, item, transport=source)
    with world.engine.connect() as conn:
        row = conn.execute(consumer.ITEMS.where(consumer.outbox.c.id == item)).mappings().one()
    return outcome, row


def test_pre_send_network_is_not_uncertain(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    def fake_egress(**_kwargs):
        return egress.EgressResult(0, None, Signal.NETWORK, [])
    outcome, row = _run_first_page(world, monkeypatch, fake_egress)
    assert outcome == "delayed"
    assert "network_result" not in row["stats"]


@pytest.mark.parametrize("token", ["uncertain_network_result", "transport_or_response_failed_no_retry"])
def test_wire_network_tokens_are_preserved(wire_world, monkeypatch, token):  # noqa: F811
    world = wire_world
    calls = []
    def fake_egress(**kwargs):
        calls.append(1)
        kwargs["before_send"]()
        raise egress.WireNetworkError(token)
    outcome, row = _run_first_page(world, monkeypatch, fake_egress)
    assert outcome == "halted"
    assert (row["error_code"], row["stats"]["response"]["classification"]) == (
        "daily_bars_network", "network"
    )
    assert row["stats"]["response"]["network_result"] == token
    assert calls == [1]


def test_halted_resumed_page_does_not_send_again(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    calls = []
    def fake_egress(**kwargs):
        calls.append(1)
        kwargs["before_send"]()
        raise egress.WireNetworkError("uncertain_network_result")
    outcome, row = _run_first_page(world, monkeypatch, fake_egress)
    assert outcome == "halted"
    assert (world.root / "HALTED").exists()
    assert len(calls) == 1
    again = c2.process(world, row["id"], transport=bars.MairuiDailyBarsSource(
        secret_loader=lambda *_: "synthetic"))
    assert len(calls) == 1 and again in {"halted", "noop"}


def test_unknown_wire_text_is_normalized(wire_world, monkeypatch):  # noqa: F811
    world = wire_world
    def fake_egress(**kwargs):
        kwargs["before_send"]()
        raise egress.WireNetworkError("arbitrary transport text")
    outcome, row = _run_first_page(world, monkeypatch, fake_egress)
    assert outcome == "halted"
    assert row["stats"]["response"]["network_result"] == "uncertain_network_result"
    assert "arbitrary" not in str(row["stats"])
