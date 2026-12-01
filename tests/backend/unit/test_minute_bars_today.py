"""Fictional 1m payloads with socket and egress calls blocked."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import inspect
import os
import socket
import uuid
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Engine

from app.cli import minute_bars_backfill as cli
from app.cli.__main__ import main as cli_main
from app.ingest import daily_bars, daily_lists, egress
from app.ingest import minute_bars_today as today
from app.ingest.scheduler import Dispatch
from app.ingest.upstream import Signal

CODE = "689999.SH"
DAY = dt.date(2026, 12, 1)
NOW = dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)
USER = uuid.UUID(int=1)
LICENCE = uuid.UUID(int=2)
COMMAND = ["minute-bars-backfill", "--code", CODE, "--date", DAY.isoformat()]
APPLY = ["--apply", "--max-calls", "1"]
FAKE_DATABASE_URL = "postgresql://127.0.0.1:55432/fictional"
_MAIRUI_GET = egress.mairui_get
ROW = {
    "t": "2026-12-01T09:31:00+08:00", "o": 11, "h": 12, "l": 10, "c": 11.5,
    "v": "12.5", "a": "140.25", "pc": 10, "sf": 0,
}


def block_live_io(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    denied = Mock(side_effect=AssertionError("unexpected socket, egress or credential access"))
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(egress, "mairui_get", denied)
    monkeypatch.setattr(daily_lists, "credential", denied)
    monkeypatch.setattr(daily_lists, "STOP", tmp_path / "STOP")
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "HALT")
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / daily_bars.HALT.name)
    monkeypatch.setattr(daily_bars, "ROUTINE_HALT", tmp_path / daily_bars.ROUTINE_HALT.name)
    monkeypatch.setattr(cli, "engine_for", denied)
    monkeypatch.setattr(cli, "Settings", denied)
    monkeypatch.delenv("DATABASE_URL", raising=False)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)


@dataclass
class FakeEgress:
    engine: Mock
    core: Mock
    lease: Mock
    credential: Mock
    admit: Mock
    get: Mock
    transport: Mock
    clock: Mock
    cfg: object


def fake_cli_egress(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> FakeEgress:
    """Run the real egress wrapper with offline dispatch and a fictional transport."""
    cfg = object()
    settings = SimpleNamespace(business=SimpleNamespace(ingest=SimpleNamespace(licences=cfg)))
    engine_for = Mock(return_value=engine)
    monkeypatch.setenv("DATABASE_URL", FAKE_DATABASE_URL)
    monkeypatch.setattr(cli, "engine_for", engine_for)
    monkeypatch.setattr(cli, "Settings", Mock(return_value=settings))
    core = Mock()
    core.cfg = SimpleNamespace(
        shared_per_minute=5000, history_full_per_minute=60, ip_limited_pause_s=120,
    )
    core.licences = {LICENCE: SimpleNamespace(bucket=SimpleNamespace(per_minute=5000))}
    core.state.return_value = SimpleNamespace(
        status="active", paused_until=None, backoff_until=None
    )
    core.complete.return_value = []

    def dispatch(now: dt.datetime) -> Dispatch[egress.Call]:
        return Dispatch(*core.submit.call_args.args)

    core.next_call.side_effect = dispatch
    core_factory = Mock(return_value=core)
    monkeypatch.setattr(cli, "IngestCore", core_factory)
    lease = egress.EgressLease(held=False)
    lease_factory = Mock(return_value=nullcontext(lease))
    monkeypatch.setattr(egress, "single_egress", lease_factory)
    monkeypatch.setattr(egress, "_lease_is_valid", lambda candidate, deadline: candidate is lease)
    ticks = count(step=3)
    monkeypatch.setattr(egress, "time", SimpleNamespace(monotonic=ticks.__next__))
    admit = Mock()
    monkeypatch.setattr(egress, "_admit", admit)
    monkeypatch.setattr(egress.pacing, "pause", lambda _engine: None)
    monkeypatch.setattr(egress, "_operator_redis", lambda *_: Mock(exists=lambda _: False))
    monkeypatch.setattr(egress.pacing, "reserve", lambda *_args, **_kwargs: egress.pacing.Slot(
        uuid.uuid4(), NOW, (),
    ))
    monkeypatch.setattr(egress.pacing, "mark_wire", lambda *_args: None)
    monkeypatch.setattr(egress.pacing, "settle", lambda *_args, **_kwargs: None)
    credential = Mock(return_value="")
    monkeypatch.setattr(daily_lists, "credential", credential)
    transport = Mock(return_value=(200, [ROW]))
    get = Mock(wraps=partial(_MAIRUI_GET, transport=transport))
    monkeypatch.setattr(egress, "mairui_get", get)
    clock = Mock(return_value=NOW)
    monkeypatch.setattr(cli, "_utc_now", clock)
    return FakeEgress(engine_for, core_factory, lease_factory, credential, admit, get, transport,
                      clock, cfg)


@pytest.mark.parametrize(
    ("code", "path"),
    [(CODE, "/hsstock/today/689999/1/"), ("302999.SZ", "/hsstock/today/302999/1/")],
)
def test_today_path_has_six_digits_and_no_lt(code: str, path: str) -> None:
    actual = today.today_path(code)
    assert actual == path
    assert "lt=" not in actual


@pytest.mark.parametrize(
    "code", ["920999.BJ", "920999.SH", "689999.SZ", "000999.SH", "999999.SH", "68999.SH",
             "６８９９９９.SH", "689999.sh", "689999.SH/extra", "689999"],
)
def test_rejects_bj_and_invalid_codes(code: str) -> None:
    with pytest.raises(ValueError, match="valid SH or SZ"):
        today.today_path(code)


def test_no_history_or_five_minute_route() -> None:
    for route in ("pro/history", "history/", "pro/latest", "latest/"):
        assert route not in inspect.getsource(today)
        assert route not in inspect.getsource(cli)
    with pytest.raises(ValueError, match="level 1 only"):
        today.today_path(CODE, level=5)


def test_parse_today_uses_beijing_sessions_and_counts_rejects() -> None:
    valid: list[object] = [
        ROW, ROW | {"t": 202612011130}, ROW | {"t": "2026-12-01 13:01"},
        ROW | {"t": "2026-12-01T07:00:00Z"},
    ]
    invalid: list[object] = [
        ROW | {"t": ts} for ts in (
            "junk", "20261201093199", "2026-11-30 09:31", "2026-12-01 09:30:59",
            "2026-12-01 11:30:01", "2026-12-01 13:00", "2026-12-01 15:00:01",
        )
    ]
    invalid.extend([ROW | {"l": "junk"}, ROW | {"v": "NaN"}, {"t": ROW["t"]}, None])
    parsed = today.parse_today(CODE, DAY, valid + invalid)
    assert parsed.rejected == len(invalid)
    assert [bar.ts.isoformat() for bar in parsed.bars] == [
        "2026-12-01T09:31:00+08:00", "2026-12-01T11:30:00+08:00",
        "2026-12-01T13:01:00+08:00", "2026-12-01T15:00:00+08:00",
    ]
    assert all(bar.code == CODE for bar in parsed.bars)
    assert parsed.bars[0].ohlcva == {
        "open": Decimal(11), "high": Decimal(12), "low": Decimal(10), "close": Decimal("11.5"),
        "volume": Decimal("12.5"), "amount": Decimal("140.25"),
    }


def test_empty_response_and_invalid_response_shape() -> None:
    assert today.parse_today(CODE, DAY, []) == today.TodayResult((), 0)
    with pytest.raises(ValueError, match="response must be a list"):
        today.parse_today(CODE, DAY, {"error": "fictional failure"})


def test_parse_today_preserves_raw_volume_and_missing_amount() -> None:
    parsed = today.parse_today(CODE, DAY, [ROW | {"v": "37.125", "a": None}])
    assert parsed.rejected == 0
    (bar,) = parsed.bars
    assert bar.ohlcva["volume"] == Decimal("37.125")
    assert bar.ohlcva["amount"] is None


def _live(engine: Engine) -> today.TodayEgress:
    return today.TodayEgress(
        engine=engine, core=Mock(), lease=egress.EgressLease(held=False),
        user_id=USER, licence_id=LICENCE, clock=lambda: NOW,
    )


def test_dry_run_parses_without_writes_or_egress() -> None:
    engine = Mock(spec=Engine)
    result = today.backfill_today(CODE, DAY, body=[ROW, {}], live=_live(engine))
    assert (len(result.bars), result.rejected, result.written) == (1, 1, 0)
    assert engine.mock_calls == []


def test_live_budget_defaults_to_zero() -> None:
    engine = Mock(spec=Engine)
    assert today.MINUTE_BARS_TODAY_BATCH_LIMIT == 0
    with pytest.raises(today.DailyHaltError, match="requires an explicit max_calls"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine))
    assert engine.mock_calls == []


def test_cli_default_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(COMMAND) == 0
    assert "dry-run" in (output := capsys.readouterr().out)
    assert "accepted=0 rejected=0 written=0" in output
    with pytest.raises(SystemExit) as help_exit:
        cli_main(["minute-bars-backfill", "--help"])
    assert help_exit.value.code == 0
    help_output = capsys.readouterr().out
    assert "--code" in help_output
    assert "--date" in help_output
    assert "--apply" in help_output
    assert "--max-calls" in help_output


def test_cli_requires_full_apply_flag() -> None:
    with pytest.raises(SystemExit) as blocked:
        cli_main([*COMMAND, "--app", "--max-calls", "1"])
    assert blocked.value.code == 2


@pytest.mark.parametrize("budget", [[], ["--max-calls", "0"], ["--max-calls", "6"],
                                    ["--max-calls", "1.5"], ["--max-calls"]])
def test_cli_refuses_invalid_budget(budget: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as blocked:
        cli_main([*COMMAND, "--apply", *budget])
    assert blocked.value.code == 2
    assert "--max-calls" in capsys.readouterr().err


@pytest.fixture
def engine() -> MagicMock:
    engine = MagicMock(spec=Engine)
    result = engine.connect.return_value.__enter__.return_value.execute.return_value
    result.all.return_value = [SimpleNamespace(id=LICENCE, user_id=USER)]
    result.first.return_value = None
    result.mappings.return_value = []
    return engine


@pytest.fixture
def live_cli(monkeypatch: pytest.MonkeyPatch, engine: MagicMock) -> FakeEgress:
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    return fake_cli_egress(monkeypatch, engine)


def test_master_upstream_halt_refuses_before_egress(engine: MagicMock) -> None:
    conn = engine.connect.return_value.__enter__.return_value
    conn.execute.return_value.first.return_value = SimpleNamespace(id=1)
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)
    egress.mairui_get.assert_not_called()


def test_unavailable_licence_refuses_before_egress(engine: MagicMock) -> None:
    with pytest.raises(egress.EgressDenied, match="licence_unavailable"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)
    egress.mairui_get.assert_not_called()


def test_routine_daily_bar_db_halt_refuses_before_egress(
    monkeypatch: pytest.MonkeyPatch, engine: MagicMock,
) -> None:
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    monkeypatch.setattr(
        today.daily_bars_consumer, "_halted", lambda conn, is_routine: is_routine
    )
    with pytest.raises(egress.EgressDenied, match="halt_present"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)
    egress.mairui_get.assert_not_called()


@pytest.mark.parametrize("listed_db_halted", [False, True], ids=["file_only", "file_and_db"])
def test_listed_daily_bar_halts_allow_minute_egress(
    monkeypatch: pytest.MonkeyPatch, engine: MagicMock, listed_db_halted: bool,
) -> None:
    listed = daily_bars.HALT
    listed.write_text("limit_103_or_429")
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    halted = Mock(side_effect=lambda conn, is_routine: listed_db_halted and not is_routine)
    monkeypatch.setattr(today.daily_bars_consumer, "_halted", halted)
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value=""))
    get = Mock(return_value=egress.EgressResult(200, [], Signal.OK, []))
    monkeypatch.setattr(egress, "mairui_get", get)

    result = today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)

    assert result == today.TodayResult((), 0)
    conn = engine.connect.return_value.__enter__.return_value
    halted.assert_called_once_with(conn, is_routine=True)
    get.assert_called_once()
    engine.begin.assert_not_called()
    assert listed.exists()


@pytest.mark.parametrize("failure", ["connect", "query"])
def test_db_state_read_failure_refuses_before_egress(engine: MagicMock, failure: str) -> None:
    if failure == "connect":
        engine.connect.side_effect = ConnectionError("fictional connection error")
    else:
        conn = engine.connect.return_value.__enter__.return_value
        conn.execute.side_effect = TimeoutError("fictional query timeout")
    with pytest.raises(today.DailyHaltError, match="cannot read database egress state"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)
    egress.mairui_get.assert_not_called()


def _refused(capsys: pytest.CaptureFixture[str], reason: str, *extra: str) -> None:
    with pytest.raises(SystemExit) as blocked:
        cli_main([*COMMAND, *APPLY, *extra])
    assert blocked.value.code == 2
    assert reason in capsys.readouterr().err


@pytest.mark.parametrize("budget", [1, 5])
def test_apply_fetches_once_and_writes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    live_cli: FakeEgress, engine: MagicMock, budget: int,
) -> None:
    write = Mock(return_value=1)
    monkeypatch.setattr(today, "_write_bars", write)
    assert cli_main([*COMMAND, "--apply", "--max-calls", str(budget)]) == 0
    assert "written=1" in capsys.readouterr().out
    live_cli.engine.assert_called_once_with(FAKE_DATABASE_URL, profile="ingest")
    live_cli.core.assert_called_once_with(cfg=live_cli.cfg, engine=engine)
    live_cli.lease.assert_called_once_with(engine)
    live_cli.credential.assert_called_once_with(engine, LICENCE)
    live_cli.get.assert_called_once()
    assert live_cli.get.call_args.kwargs["user_id"] == USER
    assert "query" not in live_cli.get.call_args.kwargs
    assert "transport" not in live_cli.get.call_args.kwargs
    live_cli.transport.assert_called_once_with("/hsstock/today/689999/1/", "", "", decimal=True)
    assert write.call_args.kwargs == {"licence_id": LICENCE, "fetched_at": NOW}


@pytest.mark.parametrize("flag", ["STOP", "HALT"])
def test_existing_stop_files_refuse_before_egress(
    live_cli: FakeEgress, capsys: pytest.CaptureFixture[str], flag: str,
) -> None:
    path = getattr(daily_lists, flag)
    path.touch()
    _refused(capsys, "halt_present")
    live_cli.engine.assert_not_called()
    live_cli.get.assert_not_called()
    assert path.exists()


def test_routine_halt_file_blocks_minute_egress(
    monkeypatch: pytest.MonkeyPatch, engine: MagicMock,
) -> None:
    # r3 红例：仅 ROUTINE_HALT 文件、无 routine 库闩时，分钟不得出网。
    daily_bars.ROUTINE_HALT.write_text("limit_103_or_429")
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    monkeypatch.setattr(
        today.daily_bars_consumer, "_halted", lambda conn, is_routine: False,
    )
    monkeypatch.setattr(daily_lists, "credential", Mock(return_value=""))
    get = Mock(return_value=egress.EgressResult(200, [], Signal.OK, []))
    monkeypatch.setattr(egress, "mairui_get", get)
    with suppress(egress.EgressDenied):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine), max_calls=1)
    assert get.call_count == 0


def test_existing_routine_halt_file_refuses_before_egress(
    live_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
) -> None:
    daily_bars.ROUTINE_HALT.touch()
    _refused(capsys, "halt_present")
    live_cli.credential.assert_not_called()
    live_cli.get.assert_not_called()
    live_cli.transport.assert_not_called()


def test_routine_halt_file_stat_failure_refuses_before_egress(
    monkeypatch: pytest.MonkeyPatch, live_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
) -> None:
    original_stat = Path.stat

    def stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if path == daily_bars.ROUTINE_HALT:
            raise PermissionError("fictional stat failure")
        return original_stat(path, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", stat)
    _refused(capsys, "halt_present")
    live_cli.credential.assert_not_called()
    live_cli.get.assert_not_called()
    live_cli.transport.assert_not_called()


def test_stop_appearing_during_admission_prevents_send(
    live_cli: FakeEgress, engine: MagicMock, capsys: pytest.CaptureFixture[str],
) -> None:
    live_cli.admit.side_effect = lambda **_: daily_lists.STOP.touch()
    _refused(capsys, "halt_present")
    live_cli.get.assert_called_once()
    live_cli.transport.assert_not_called()
    engine.begin.assert_not_called()
    assert daily_lists.STOP.exists()


@pytest.mark.parametrize("stage", ["admission", "dispatch"])
@pytest.mark.parametrize("gate", ["master_db", "routine_file"])
def test_halt_appearing_after_initial_check_prevents_send(
    live_cli: FakeEgress, engine: MagicMock, capsys: pytest.CaptureFixture[str], stage: str,
    gate: str,
) -> None:
    conn = engine.connect.return_value.__enter__.return_value
    core = live_cli.core.return_value

    def halt_upstream() -> None:
        if gate == "routine_file":
            daily_bars.ROUTINE_HALT.touch()
        else:
            conn.execute.return_value.first.return_value = SimpleNamespace(id=1)

    if stage == "admission":
        live_cli.admit.side_effect = lambda **_: halt_upstream()
    else:
        dispatch = core.next_call.side_effect

        def dispatch_after_halt(now: dt.datetime) -> Dispatch[egress.Call]:
            halt_upstream()
            return dispatch(now)

        core.next_call.side_effect = dispatch_after_halt

    _refused(capsys, "halt_present")
    live_cli.get.assert_called_once()
    if stage == "admission":
        core.submit.assert_not_called()
    else:
        core.next_call.assert_called_once()
    live_cli.transport.assert_not_called()
    engine.begin.assert_not_called()


@pytest.mark.parametrize(
    ("status", "body", "signal", "reason"),
    [(429, [ROW], Signal.IP_LIMITED, "ip_limited"),
     (200, {"code": 103}, Signal.IP_LIMITED, "ip_limited"),
     (503, None, Signal.SERVER_ERROR, "server_error"),
     (302, [ROW], Signal.OK, "unexpected HTTP status")],
)
def test_unsuccessful_response_stops_with_no_minute_write(
    monkeypatch: pytest.MonkeyPatch, live_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
    status: int, body: object, signal: Signal, reason: str,
) -> None:
    write = Mock(side_effect=AssertionError("unsuccessful response must not write minute bars"))
    monkeypatch.setattr(today, "_write_bars", write)
    live_cli.transport.return_value = (status, body)
    _refused(capsys, reason)
    live_cli.get.assert_called_once()
    live_cli.transport.assert_called_once()
    core = live_cli.core.return_value
    assert core.complete.call_args.args[1] is signal
    assert not daily_lists.HALT.exists()
    write.assert_not_called()


@pytest.mark.parametrize(("component", "reason"), [("lease", "single_egress_not_held"),
                                                  ("core", "core_unavailable")])
def test_missing_live_context_refuses(
    live_cli: FakeEgress, engine: MagicMock, capsys: pytest.CaptureFixture[str],
    component: str, reason: str,
) -> None:
    if component == "lease":
        live_cli.lease.return_value = nullcontext(None)
    else:
        live_cli.core.return_value = None
    _refused(capsys, reason)
    live_cli.credential.assert_not_called()
    live_cli.get.assert_not_called()
    engine.begin.assert_not_called()


def test_missing_database_url_refuses(
    monkeypatch: pytest.MonkeyPatch, live_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL")
    _refused(capsys, "DATABASE_URL 未设置")
    live_cli.engine.assert_not_called()
    live_cli.get.assert_not_called()


def test_crossing_beijing_midnight_before_send_refuses(
    live_cli: FakeEgress, engine: MagicMock, capsys: pytest.CaptureFixture[str],
) -> None:
    core = live_cli.core.return_value
    dispatch = core.next_call.side_effect

    def roll_over(now: dt.datetime) -> Dispatch[egress.Call]:
        live_cli.clock.return_value = dt.datetime(2026, 12, 1, 16, tzinfo=dt.UTC)
        return dispatch(now)

    core.next_call.side_effect = roll_over
    _refused(capsys, "requires the current Beijing date")
    live_cli.get.assert_called_once()
    live_cli.transport.assert_not_called()
    engine.begin.assert_not_called()


@pytest.mark.parametrize(
    ("count_active", "extra", "reason"),
    [(0, [], "没有 active 许可"), (2, [], "有多份 active 许可"),
     (0, ["--licence-id", str(uuid.UUID(int=99))], "不是有效的 active 许可")],
)
def test_licence_selection_refuses(
    live_cli: FakeEgress, engine: MagicMock, capsys: pytest.CaptureFixture[str],
    count_active: int, extra: list[str], reason: str,
) -> None:
    conn = engine.connect.return_value.__enter__.return_value
    conn.execute.return_value.all.return_value = [
        SimpleNamespace(id=uuid.UUID(int=index + 1), user_id=USER) for index in range(count_active)
    ]
    _refused(capsys, reason, *extra)
    query = conn.execute.call_args.args[0]
    assert "user_data_licences.status =" in str(query)
    assert "user_data_licences.deleted_at IS NULL" in str(query)
    assert query.compile().params["status_1"] == "active"
    if extra:
        assert query.compile().params["id_1"] == uuid.UUID(extra[1])
    live_cli.credential.assert_not_called()
    live_cli.get.assert_not_called()
    engine.begin.assert_not_called()
