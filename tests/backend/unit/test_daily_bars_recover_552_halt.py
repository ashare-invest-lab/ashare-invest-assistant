"""HALT row matching and wire exceptions with disposable PG and fake HTTP."""

import http.client
from unittest.mock import Mock

import pytest
import yaml
from app.config_files import IngestConfig
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import data_licence_events, mairui_egress_limits
from app.db.tables.realtime import pipeline_runs
from app.ingest import egress
from app.ingest.core import IngestCore
from app.ingest.daily_lists import DailyHaltError
from app.ingest.egress import mairui_get as isolated_egress
from app.ingest.state import Priority
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit import test_daily_bars_routine_1130_rec as routine
from tests.backend.unit.test_daily_bars_routine_1130_rec import (
    CREATED,
    LEGACY_ERROR,
    _enqueue,
    _inspect,
)

c2_world = c2.world
halt_world = routine.halt_world

CLEARED_ERROR = "daily_bars_halt_cleared"
SOFT_ERROR = "fictional_stop"
HARD_MARKER = {"recovery_hard_halt": True}
PATH = "/fictional/999991.SH/"


def test_halt_clear_finds_no_failed_rows_without_hard_marker(halt_world, capsys):
    world = halt_world
    item_id = _enqueue(world, 0, listed=True)
    with world.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.id == item_id)
            .values(status="failed", error_code=SOFT_ERROR)
        )
    before = c2.facts(world)
    assert all("recovery_hard_halt" not in run.stats for run in before[1])

    assert _inspect(world, "listed") == 5
    assert _inspect(world, "listed", item_id) == 6
    assert capsys.readouterr().out == ""
    assert c2.facts(world) == before


def test_halt_clear_excludes_already_cleared_rows(halt_world, capsys):
    world = halt_world
    hard, cleared = (_enqueue(world, seq, listed=True) for seq in range(2))
    with world.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.id.in_([hard, cleared]))
            .values(status="failed", error_code=SOFT_ERROR)
        )
        conn.execute(
            update(outbox).where(outbox.c.id == cleared).values(error_code=CLEARED_ERROR)
        )
        marked_runs = select(outbox.c.pipeline_run_id).where(outbox.c.id.in_([hard, cleared]))
        conn.execute(
            update(pipeline_runs).where(pipeline_runs.c.id.in_(marked_runs))
            .values(stats=pipeline_runs.c.stats.concat(HARD_MARKER))
        )
    before = c2.facts(world)

    assert _inspect(world, "listed") == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == [str(hard)]
    assert _inspect(world, "listed", cleared) == 6
    assert c2.facts(world) == before


def test_hard_halt_update_joins_each_row_to_its_own_run(halt_world):
    world = halt_world
    c2.install_halt_clear(world.engine)
    legacy, hard, soft, other = (_enqueue(world, seq, listed=True) for seq in range(4))
    with world.engine.begin() as conn:
        conn.execute(
            update(outbox).where(outbox.c.id.in_([hard, soft, other]))
            .values(status="failed", error_code=SOFT_ERROR)
        )
        conn.execute(
            update(outbox).where(outbox.c.id == legacy)
            .values(status="halted", error_code=LEGACY_ERROR)
        )
        marked_runs = select(outbox.c.pipeline_run_id).where(outbox.c.id.in_([hard, other]))
        conn.execute(
            update(pipeline_runs).where(pipeline_runs.c.id.in_(marked_runs))
            .values(stats=pipeline_runs.c.stats.concat(HARD_MARKER))
        )

    before = c2.facts(world)
    expected = {row.id: dict(row._mapping) for row in before[0]}
    assert len({row["pipeline_run_id"] for row in expected.values()}) == 4
    for target in (legacy, hard):
        expected[target].update(status="failed", error_code=CLEARED_ERROR)

    # Exercise the production function against the isolated synthetic rows, then roll back.
    # The unmarked candidate has the same status and error as the marked runs.
    with world.engine.connect() as conn, conn.begin() as tx:
        clear = text("SELECT ops.daily_bars_halt_clear('synthetic-approval', :id, 0)")
        for target in (legacy, hard):
            assert conn.scalar(clear, {"id": target}) == "cleared"
        with pytest.raises(DBAPIError) as denied, conn.begin_nested():
            conn.scalar(clear, {"id": soft})
        assert denied.value.orig.sqlstate == "P0460"
        assert {row["id"]: dict(row) for row in conn.execute(select(outbox)).mappings()} == expected
        tx.rollback()
    assert c2.facts(world) == before


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OSError, "uncertain_network_result"),
        (http.client.HTTPException, "transport_or_response_failed_no_retry"),
    ],
)
def test_https_get_preserves_daily_halt_catch(monkeypatch, error, code):
    address = (egress.socket.AF_INET, egress.socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))
    monkeypatch.setattr(egress.socket, "getaddrinfo", Mock(return_value=[address]))
    monkeypatch.setattr(egress.ng, "register_resolved_ip", Mock())
    monkeypatch.setattr(egress.socket, "socket", Mock())
    monkeypatch.setattr(egress.ssl, "create_default_context", Mock())
    wire = Mock()
    wire.request.side_effect = error("fictional wire failure")
    monkeypatch.setattr(egress.http.client, "HTTPSConnection", Mock(return_value=wire))

    with pytest.raises(DailyHaltError, match=f"^{code}$") as caught:
        egress._https_get(PATH, "")
    assert caught.type is egress.WireNetworkError
    wire.request.assert_called_once_with("GET", PATH)


@pytest.fixture
def wire_world(c2_world, repo_root, monkeypatch):
    world = c2_world
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: Mock(exists=lambda _: False))
    with world.engine.begin() as conn:
        # Synthetic licence state in the disposable database, without credential columns.
        conn.exec_driver_sql(
            "ALTER TABLE app.user_data_licence_status RENAME TO user_data_licences"
        )
        conn.exec_driver_sql(
            "ALTER TABLE app.user_data_licences ADD PRIMARY KEY (id), "
            "ADD COLUMN tier text NOT NULL DEFAULT 'trial', "
            "ADD COLUMN per_minute_limit_override integer"
        )
        conn.exec_driver_sql(
            "CREATE VIEW app.user_data_licence_status AS SELECT * FROM app.user_data_licences"
        )
        conn.exec_driver_sql("CREATE SCHEMA ops")
        data_licence_events.create(conn)
        mairui_egress_limits.create(conn)
    config = yaml.safe_load((repo_root / "config/ingest.yaml").read_text(encoding="utf-8"))
    world.core = IngestCore(IngestConfig.model_validate(config).licences, engine=world.engine)
    return world


@pytest.mark.parametrize("error", [OSError, http.client.HTTPException])
def test_mairui_get_preserves_daily_halt_catch(wire_world, error):
    world = wire_world
    wire = Mock(side_effect=error("fictional wire failure"))
    with (
        egress.single_egress(world.engine) as lease,
        pytest.raises(DailyHaltError, match="^transport_or_response_failed_no_retry$") as caught,
    ):
        # The C2 fixture guards the module entry point; this alias injects fake transport.
        isolated_egress(
            lease=lease,
            core=world.core,
            engine=world.engine,
            licence_id=world.grant.licence_id,
            user_id=world.grant.user_id,
            path=PATH,
            secret="",
            priority=Priority.P1,
            clock=lambda: CREATED,
            transport=wire,
            stop=world.root / "STOP",
            halt=world.root / "HALTED",
        )
    assert caught.type is egress.WireNetworkError
    wire.assert_called_once_with(PATH, "")


def test_mairui_get_hands_the_answered_status_to_the_caller_and_keeps_its_own_evidence(
    wire_world, monkeypatch
):
    # QUOTES-FAIL-RULE-1210, 4.2. The upstream answered and the egress's own wrap-up failed:
    # the status of that answer travels on the error to the caller. The egress's "error"
    # observation is written before that and stays without a status, as before: the transport
    # evidence of the other endpoints (the daily-bars consumer writes it) does not change.
    world = wire_world
    phases = []

    def fail(*_args, **_kwargs):
        raise RuntimeError("fictional wrap-up failure")

    monkeypatch.setattr(egress.pacing, "settle", fail)
    wire = Mock(return_value=(200, [{"d": "2026-12-09", "o": 1}]))
    with (
        egress.single_egress(world.engine) as lease,
        pytest.raises(DailyHaltError, match="^transport_or_response_failed_no_retry$") as caught,
    ):
        isolated_egress(
            lease=lease,
            core=world.core,
            engine=world.engine,
            licence_id=world.grant.licence_id,
            user_id=world.grant.user_id,
            path=PATH,
            secret="",
            priority=Priority.P1,
            clock=lambda: CREATED,
            transport=wire,
            stop=world.root / "STOP",
            halt=world.root / "HALTED",
            on_transport=lambda phase, data: phases.append((phase, data["http_status"])),
        )
    wire.assert_called_once_with(PATH, "")
    assert caught.value.http_status == 200
    assert phases == [("wire", None), ("response", 200), ("error", None)]
