"""Offline BJ planning and batching with fictional SH codes and fake responses."""

from __future__ import annotations

import datetime as dt
import json
import socket
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, call, sentinel

import pytest
from app.cli import daily_bars_bj as cli
from app.cli.__main__ import COMMANDS
from app.common.errors import AppError, ErrorCode
from app.config import Settings
from app.ingest import daily_bars, daily_lists, egress
from app.ingest import daily_bars_bj as bj
from app.ingest.daily_bars import DailyBarsGrant
from app.ingest.daily_lists import DailyHaltError
from app.ingest.egress import EgressDenied, EgressResult
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import UpsertStats
from sqlalchemy import Connection, Engine

CODES = [f"{number}.SH" for number in range(999991, 999996)]
START = dt.date(2026, 11, 23)
END = dt.date(2026, 11, 25)
NOW = dt.datetime(2026, 11, 26, 10, tzinfo=dt.UTC)
ARGS = ["--start", START.isoformat(), "--end", END.isoformat()]
APPLY = ["--apply", "--max-calls", "5"]


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    denied = Mock(side_effect=lambda *args, **kwargs: pytest.fail("unexpected network call"))
    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)


def ok() -> EgressResult:
    return EgressResult(200, [
        {"t": str(day), "o": 10, "h": 12, "l": 9, "c": 11,
         "pc": 10, "v": Decimal("12.34"), "a": 12340, "sf": 0}
        for day in (START, END)
    ], Signal.OK, [])


@dataclass
class Batch:
    ledger: bj.AttemptLedger
    halt: Path
    send: Mock
    write: Mock
    preflight: Mock

    def run(self) -> bj.BjRunResult:
        return bj.run_batch(
            codes=CODES, start=START, end=END, route=lambda code: f"/fake/{code}/",
            send=self.send, write=self.write, ledger=self.ledger, preflight=self.preflight,
            clock=lambda: NOW, halt=self.halt,
        )


@pytest.fixture
def batch(tmp_path: Path) -> Batch:
    return Batch(
        bj.AttemptLedger(tmp_path / "attempts.jsonl"), tmp_path / "HALT",
        Mock(return_value=ok()),
        Mock(return_value=UpsertStats(1, 0, 0, (), blocked_bj_unconfirmed=1)),
        Mock(),
    )


@pytest.mark.parametrize("code", [CODES[0], "999991", "abc"])
def test_bj_route_rejects_other_codes(code: str) -> None:
    with pytest.raises(DailyHaltError, match=r"^daily_bars_code_invalid$"):
        bj.bj_history_path(code)


def test_serial_multi_day_batch_reserves_before_send_and_converts_lots(batch: Batch) -> None:
    def send(path: str, query: str) -> EgressResult:
        records = batch.ledger.path.read_text(encoding="utf-8").splitlines()
        assert json.loads(records[-1]) == [path.split("/")[2], str(START), str(END)]
        return ok()

    batch.send.side_effect = send
    assert batch.run() == bj.BjRunResult(planned=5, sent=5, responses=5, inserted=5, blocked_bj=5)
    assert batch.send.call_args_list == [
        call(f"/fake/{code}/", "?st=20261123&et=20261125") for code in CODES
    ]
    assert batch.write.call_count == 5
    for code, write_call in zip(CODES, batch.write.call_args_list, strict=True):
        bars, fetched_at = write_call.args
        assert fetched_at == NOW
        assert [(bar.code, bar.trade_date, bar.volume) for bar in bars.bars] == [
            (code, day, Decimal(1234)) for day in (START, END)
        ]


@pytest.mark.parametrize(
    ("status", "signal"), [(103, Signal.IP_LIMITED), (429, Signal.IP_LIMITED), (101, Signal.QUOTA)],
)
def test_limit_stops_batch(batch: Batch, status: int, signal: Signal) -> None:
    batch.send.side_effect = [ok(), EgressResult(status, None, signal, [])]
    result = batch.run()
    assert (result.sent, result.responses) == (2, 1)
    assert result.stop_reason == f"daily_bars_{signal.value}"
    assert batch.send.call_count == 2
    assert batch.write.call_count == 1
    assert batch.halt.is_file()


def test_data_missing_continues(batch: Batch) -> None:
    missing = EgressResult(503, None, Signal.DATA_MISSING, [])
    batch.send.side_effect = [ok(), missing, ok(), ok(), ok()]
    result = batch.run()
    assert result == bj.BjRunResult(
        planned=5, sent=5, responses=4, missing=1, inserted=4, blocked_bj=4,
    )
    assert not batch.halt.exists()


def test_preflight_stop_aborts_before_reservation(batch: Batch) -> None:
    batch.preflight.side_effect = [None, None, bj.BjRefusedError("halt_present")]
    result = batch.run()
    assert (result.sent, result.stop_reason) == (2, "halt_present")
    assert batch.send.call_count == 2
    assert len(batch.ledger.path.read_text(encoding="utf-8").splitlines()) == 2


def test_ledger_prevents_replay_in_memory_and_after_reopening(batch: Batch) -> None:
    assert batch.run().sent == 5
    batch.send.reset_mock()
    expected = bj.BjRunResult(planned=5, skipped_ledger=5)
    assert batch.run() == expected
    batch.ledger = bj.AttemptLedger(batch.ledger.path)
    assert batch.run() == expected
    batch.send.assert_not_called()


def test_egress_denial_keeps_reservation_and_does_not_retry(batch: Batch) -> None:
    batch.send.side_effect = EgressDenied("core_denied")
    result = batch.run()
    assert (result.sent, result.stop_reason) == (0, "core_denied")
    batch.send.assert_called_once()
    batch.write.assert_not_called()
    assert not bj.AttemptLedger(batch.ledger.path).reserve(CODES[0], START, END)
    assert not batch.halt.exists()


def test_send_halt_error_persists_halt(batch: Batch) -> None:
    batch.send.side_effect = DailyHaltError("response_too_large")
    assert batch.run().stop_reason == "response_too_large"
    batch.send.assert_called_once()
    batch.write.assert_not_called()
    assert batch.halt.is_file()


def test_parse_failure_stops_before_write(batch: Batch) -> None:
    batch.send.return_value = EgressResult(200, [None], Signal.OK, [])
    result = batch.run()
    assert (result.sent, result.responses) == (1, 1)
    assert result.stop_reason == "daily_bars_payload_invalid"
    batch.send.assert_called_once()
    batch.write.assert_not_called()
    assert batch.halt.is_file()


@dataclass
class CliPlan:
    engine: Mock
    conn: Mock
    settings: Settings
    stops: cli.StopPaths
    grant: DailyBarsGrant
    ledger: Path
    transport: Mock

    def run(self, args: list[str], now: dt.datetime = NOW) -> int:
        return cli.main(
            ["--ledger", str(self.ledger), *args], engine=self.engine, settings=self.settings,
            clock=lambda: now, stops=self.stops,
        )


@pytest.fixture
def plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliPlan:
    engine, conn = Mock(spec=Engine), Mock(spec=Connection)
    engine.connect.side_effect = lambda: nullcontext(conn)
    grant = DailyBarsGrant(
        uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), NOW - dt.timedelta(days=1),
        NOW + dt.timedelta(days=1), "digest",
    )
    monkeypatch.setattr(cli, "covered", Mock(side_effect=lambda conn, day: day.day != 24))
    monkeypatch.setattr(cli, "listed_bj_plan", Mock(return_value=(CODES.copy(), [])))
    monkeypatch.setattr(cli, "_approved_owners", Mock(return_value=[grant.user_id]))
    monkeypatch.setattr(daily_bars, "read_daily_bars_grant", Mock(return_value=grant))
    monkeypatch.setattr(cli, "ready_codes", Mock(return_value=set()))
    monkeypatch.setattr(cli, "bj_write_gate_open", Mock(return_value=False))
    transport = Mock(side_effect=pytest.fail)
    monkeypatch.setattr(egress, "mairui_get", transport)
    return CliPlan(
        engine, conn, Settings(_env_file=None, daily_bars_source="mairui"),
        cli.StopPaths(tmp_path / "STOP", tmp_path / "SHARED", tmp_path / "HALT"),
        grant, tmp_path / "attempts.jsonl", transport,
    )


def test_cli_registered_and_closed_gate_sends_nothing(
    plan: CliPlan, capsys: pytest.CaptureFixture[str],
) -> None:
    assert COMMANDS["daily-bars-bj"] is cli.main
    assert plan.run(ARGS + APPLY) == 1
    output = capsys.readouterr().out.splitlines()
    assert "bj_write_gate=closed" in output
    assert "refused: bj_write_gate_closed sent=0" in output
    plan.transport.assert_not_called()
    assert not plan.ledger.exists()


def test_cli_dry_run_reuses_ready_codes(
    plan: CliPlan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    ready = Mock(return_value={CODES[0]})
    monkeypatch.setattr(cli, "ready_codes", ready)
    assert plan.run([*ARGS, "--codes", f"{CODES[0]},{CODES[1]},{CODES[1]}"]) == 0
    ready.assert_called_once_with(
        plan.conn, CODES[:2], [START, END], plan.grant.licence_id, NOW, plan.grant.user_id,
    )
    output = capsys.readouterr().out.splitlines()
    assert {"open_days=2", "listed_bj=5", "ready_reused=1", "estimated_calls=1", "estimated_rows=2",
            "pacing_s>=2", "dry-run sent=0"} <= set(output)
    plan.transport.assert_not_called()


def test_cli_dry_run_plans_without_grant_but_apply_refuses(
    plan: CliPlan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(daily_bars, "read_daily_bars_grant", Mock(return_value=None))
    assert plan.run(ARGS) == 0
    assert {"grant=unavailable", "estimated_calls=5", "dry-run sent=0"} <= set(
        capsys.readouterr().out.splitlines()
    )
    assert plan.run(ARGS + APPLY) == 1
    assert "refused: data_licence_unavailable sent=0" in capsys.readouterr().out
    plan.transport.assert_not_called()


@pytest.mark.parametrize(
    ("args", "now", "reason"), [
        (["--start", str(START)], NOW, "arguments_invalid"),
        (["--sta", str(START), "--end", str(END)], NOW, "arguments_invalid"),
        (["--start", "20261123", "--end", str(END)], NOW, "date_range_invalid"),
        (["--start", str(END), "--end", str(START)], NOW, "date_range_invalid"),
        (["--start", str(START), "--end", "2026-11-27"], NOW, "date_range_invalid"),
        ([*ARGS, "--end", "2026-11-26"], NOW.replace(hour=9), "trade_date_not_final"),
        ([*ARGS, "--apply"], NOW, "max_calls_invalid"),
        ([*APPLY, *ARGS, "--max-calls", "0"], NOW, "max_calls_invalid"),
        ([*APPLY, *ARGS, "--max-calls", "2001"], NOW, "max_calls_invalid"),
        ([*ARGS, *APPLY], NOW.replace(hour=14, minute=45), "backfill_start_blocked"),
        ([*ARGS, *APPLY], NOW.replace(hour=9), "backfill_lock_window"),
        ([*ARGS, "--codes", "abc"], NOW, "--codes not in listed BJ universe"),
    ],
)
def test_cli_refuses_invalid_parameters(
    plan: CliPlan, capsys: pytest.CaptureFixture[str], args: list[str],
    now: dt.datetime, reason: str,
) -> None:
    assert plan.run(args, now) == 1
    assert f"refused: {reason} sent=0" in capsys.readouterr().out
    plan.transport.assert_not_called()


def test_cli_requires_calendar_coverage(
    plan: CliPlan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    missing = AppError(ErrorCode.MAINTENANCE, details={"issue": "CALENDAR_NOT_COVERED"})
    monkeypatch.setattr(cli, "covered", Mock(side_effect=[True, missing]))
    assert plan.run(ARGS) == 1
    assert capsys.readouterr().out.strip() == "calendar_not_covered"


@pytest.mark.parametrize("reason", ["max_calls_exceeded", "halt_present", "db_halt_present"])
def test_cli_apply_refuses_before_egress(
    plan: CliPlan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reason: str,
) -> None:
    monkeypatch.setattr(cli, "bj_write_gate_open", Mock(return_value=True))
    monkeypatch.setattr(cli, "_halted", Mock(return_value=True))
    args = ARGS + APPLY
    if reason == "max_calls_exceeded":
        args += ["--max-calls", "4"]
    elif reason == "halt_present":
        plan.stops.stop.touch()
    lease = Mock(side_effect=pytest.fail)
    monkeypatch.setattr(egress, "single_egress", lease)
    assert plan.run(args) == 1
    assert f"refused: {reason} sent=0" in capsys.readouterr().out.splitlines()
    lease.assert_not_called()
    plan.transport.assert_not_called()


def test_cli_rechecks_shared_halt_at_wire(
    plan: CliPlan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "bj_write_gate_open", Mock(return_value=True))
    monkeypatch.setattr(cli, "_halted", Mock(return_value=False))
    monkeypatch.setattr(cli, "_pause", Mock(return_value=None))
    monkeypatch.setattr(cli, "_authorized", Mock(return_value=True))
    monkeypatch.setattr(cli, "bj_history_path", lambda code: f"/fake/{code}/")
    lease = Mock(return_value=nullcontext(sentinel.lease))
    monkeypatch.setattr(egress, "single_egress", lease)
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value=sentinel.credential))
    write = Mock(side_effect=pytest.fail)
    monkeypatch.setattr(cli, "upsert_daily_bars", write)

    def fake_egress(**kwargs: object) -> EgressResult:
        plan.stops.shared.touch()
        before_send = kwargs["before_send"]
        assert callable(before_send)
        before_send()
        pytest.fail("wire callback accepted HALT")

    transport = Mock(side_effect=fake_egress)
    monkeypatch.setattr(egress, "mairui_get", transport)
    assert plan.run(ARGS + APPLY) == 1
    assert {"sent=0", "stop_reason=halt_present"} <= set(capsys.readouterr().out.splitlines())
    lease.assert_called_once_with(plan.engine)
    transport.assert_called_once()
    write.assert_not_called()
