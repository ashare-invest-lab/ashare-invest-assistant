"""Exercise the registered CLI with fictional database rows and an offline transport."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy.exc import ArgumentError

from app.cli import minute_bars_backfill as today_cli
from app.cli import minute_bars_history as cli
from app.cli.__main__ import main as cli_main
from app.ingest import daily_lists
from app.ingest import minute_bars_history as history
from app.ingest import minute_bars_today as today
from tests.backend.unit.test_minute_bars_history import (
    FAKE_SECRET,
    fake_history_egress,
    response_row,
)
from tests.backend.unit.test_minute_bars_history import no_network as no_network
from tests.backend.unit.test_minute_bars_today import LICENCE, USER, FakeEgress
from tests.backend.unit.test_minute_bars_today import engine as engine

DAYS = tuple(dt.date(2026, 11, day) for day in (24, 25, 26, 27, 30))
CALENDAR = {dt.date(2026, 11, day): day not in (28, 29) for day in range(24, 31)}
CODES = tuple(f"68990{i}.SH" for i in range(1, 7))  # 虚构号段（T-B52）
COMMAND = ["minute-bars-history", "--days", ",".join(day.isoformat() for day in DAYS)]
APPLY = ["--apply", "--probe-one", "--max-calls", "1"]


def set_roster(conn: MagicMock, codes: tuple[str, ...]) -> None:
    # Simulate changing the database watchlist and its matching securities.
    conn.scalars.side_effect = [codes, Mock(all=Mock(return_value=[])), codes]


@pytest.fixture
def offline_cli(monkeypatch: pytest.MonkeyPatch, engine: MagicMock) -> FakeEgress:
    fake, _ = fake_history_egress(monkeypatch, engine)
    fake.clock.return_value = dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)
    conn = engine.connect.return_value.__enter__.return_value
    conn.execute.return_value.all.return_value = [SimpleNamespace(id=LICENCE, user_id=USER)]
    set_roster(conn, tuple(reversed(CODES)))
    monkeypatch.setattr(cli, "engine_for", fake.engine)
    monkeypatch.setattr(cli, "IngestCore", fake.core)
    monkeypatch.setattr(cli, "Settings", today_cli.Settings)
    monkeypatch.setattr(cli, "_utc_now", fake.clock)
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    return fake


@pytest.fixture
def read_inputs(monkeypatch: pytest.MonkeyPatch) -> Mock:
    read = Mock(side_effect=lambda _, codes, days, **kwargs: history.HistoryInputs(
        CALENDAR, dict.fromkeys(codes, (None, None)), {},
    ))
    monkeypatch.setattr(history, "read_history_inputs", read)
    return read


def assert_no_send(fake: FakeEgress) -> None:
    for dependency in (fake.credential, fake.get, fake.lease, fake.core, fake.transport):
        dependency.assert_not_called()


@pytest.mark.parametrize(("extra", "requests"), [([], 25), (["--row-cap", "1200"], 5)])
def test_dry_run_counts_gaps_without_live_io(
    offline_cli: FakeEgress, read_inputs: Mock, engine: MagicMock,
    capsys: pytest.CaptureFixture[str], extra: list[str], requests: int,
) -> None:
    assert cli_main([*COMMAND, *extra]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == requests + 1
    assert lines[0] == (
        "689901.SH 2026-11-24T09:30:01+08:00 "
        + ("2026-11-24T15:00:00+08:00 240 1" if requests == 25 else
           "2026-11-30T15:00:00+08:00 1200 1")
    )
    assert lines[-1] == (
        f"codes=5 days=5 missing_rows=6000 gap_count=5 requests={requests}"
    )
    assert tuple(read_inputs.call_args.args[1]) == CODES[:5]
    assert tuple(read_inputs.call_args.args[2]) == DAYS
    assert read_inputs.call_args.kwargs == {
        "licence_id": LICENCE, "as_of": offline_cli.clock.return_value,
    }
    engine.begin.assert_not_called()
    assert_no_send(offline_cli)


def test_roster_follows_database(
    offline_cli: FakeEgress, read_inputs: Mock, engine: MagicMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = engine.connect.return_value.__enter__.return_value
    for code in ("302991.SZ", "302992.SZ"):
        set_roster(conn, (code,))
        assert cli_main([*COMMAND, "--limit-codes", "1", "--licence-id", str(LICENCE)]) == 0
        rows = capsys.readouterr().out.splitlines()[:-1]
        assert [row.split()[0] for row in rows] == [code] * 5
    assert_no_send(offline_cli)


def test_probe_dry_run_prints_only_the_first_day(
    offline_cli: FakeEgress, read_inputs: Mock, capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli_main([*COMMAND, "--probe-one", "--row-cap", "1200"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "689901.SH 2026-11-24T09:30:01+08:00 2026-11-24T15:00:00+08:00 240 1",
        "codes=1 days=1 missing_rows=240 gap_count=1 requests=1",
    ]
    assert_no_send(offline_cli)


@pytest.mark.parametrize(("flags", "message"), [
    (["--max-calls", "1"], "批量真发待 1 只验证合格后另行放行"),
    (["--probe-one"], "--max-calls 1"),
    (["--probe-one", "--max-calls", "2"], "--max-calls 1"),
])
def test_refuses_apply_outside_probe_scope(
    offline_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
    flags: list[str], message: str,
) -> None:
    with pytest.raises(SystemExit) as failure:
        cli_main([*COMMAND, "--apply", *flags])
    assert failure.value.code == 2
    assert message in capsys.readouterr().err
    offline_cli.engine.assert_not_called()
    assert_no_send(offline_cli)


@pytest.mark.parametrize(("volume", "amount", "omitted", "outcome", "exit_code"), [
    (10, 115, None, "probe=OK unit=股", 0),
    (10, 11_500, None, "probe=OK unit=手", 0),
    (10, 115, 120, "probe=FAIL reason=", 2),
    (0, 0, None, "probe=FAIL reason=单位待核", 2),
], ids=["shares", "lots", "missing-label", "unit-unverified"])
def test_probe_acceptance_and_raw_writes(
    offline_cli: FakeEgress, read_inputs: Mock, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], volume: int, amount: int, omitted: int | None,
    outcome: str, exit_code: int,
) -> None:
    slots = history.expected_slots(DAYS[0])
    offline_cli.transport.return_value = (200, [
        response_row(ts) | {"v": volume, "a": amount}
        for index, ts in enumerate(slots) if index != omitted
    ])
    write = Mock(return_value=len(slots) - int(omitted is not None))
    monkeypatch.setattr(today, "_write_bars", write)
    assert cli_main([*COMMAND, *APPLY, "--row-cap", "1200"]) == exit_code
    output = capsys.readouterr().out
    assert outcome in output
    assert ("不合格即停，不续发" in output) == bool(exit_code)
    offline_cli.transport.assert_called_once_with(
        f"/hsstock/pro/history/{CODES[0]}/1/n/", FAKE_SECRET,
        "?st=20261124093001&et=20261124150000", decimal=True,
    )
    write.assert_called_once()
    bars = write.call_args.args[1]
    assert tuple(bar.ts for bar in bars) == tuple(
        ts for index, ts in enumerate(slots) if index != omitted
    )
    assert all(bar.ohlcva["volume"] == Decimal(volume) for bar in bars)
    assert all(bar.ohlcva["amount"] == Decimal(amount) for bar in bars)


def test_probe_verifies_locally_covered_labels_without_rewriting_them(
    offline_cli: FakeEgress, read_inputs: Mock, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    slots = history.expected_slots(DAYS[0])
    missing = (slots[1], slots[-1])
    read_inputs.side_effect = None
    read_inputs.return_value = history.HistoryInputs(
        CALENDAR, {CODES[0]: (None, None)}, {CODES[0]: set(slots).difference(missing)},
    )
    offline_cli.transport.return_value = (
        200, [response_row(ts) | {"v": 10, "a": 115} for ts in slots],
    )
    write = Mock(return_value=len(missing))
    monkeypatch.setattr(today, "_write_bars", write)
    assert cli_main([*COMMAND, *APPLY, "--row-cap", "1"]) == 0
    assert "probe=OK unit=股" in capsys.readouterr().out
    offline_cli.transport.assert_called_once()
    assert offline_cli.transport.call_args.args[2] == "?st=20261124093001&et=20261124150000"
    write.assert_called_once()
    assert tuple(bar.ts for bar in write.call_args.args[1]) == missing


def test_probe_validation_requires_a_single_complete_session() -> None:
    slots = history.expected_slots(DAYS[0])[120:] + history.expected_slots(DAYS[1])[:120]
    window = history.HistoryWindow(slots[0], slots[-1], slots, slots, row_cap=240)
    result = history.parse_history(
        CODES[0], window, [response_row(ts) | {"v": 10, "a": 115} for ts in slots],
    )
    assert result.accepted == 240
    assert cli.validate_probe(result, window) == "分钟结束标签不全"


@pytest.mark.parametrize(("status", "body"), [(200, {"error_code": 103}), (429, None)])
def test_probe_stops_after_upstream_limit(
    offline_cli: FakeEgress, read_inputs: Mock, capsys: pytest.CaptureFixture[str],
    status: int, body: object,
) -> None:
    offline_cli.transport.return_value = (status, body)
    assert cli_main([*COMMAND, *APPLY]) != 0
    assert "probe=FAIL reason=ip_limited" in capsys.readouterr().out
    offline_cli.transport.assert_called_once()


def test_probe_stops_before_setup_on_stop_file(
    offline_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
) -> None:
    daily_lists.STOP.touch()
    assert cli_main([*COMMAND, *APPLY]) != 0
    assert "probe=FAIL reason=halt_present" in capsys.readouterr().out
    offline_cli.engine.assert_not_called()
    assert_no_send(offline_cli)


def test_setup_errors_do_not_echo_connection_strings(
    offline_cli: FakeEgress, capsys: pytest.CaptureFixture[str],
) -> None:
    sensitive_text = "postgresql://fictional.invalid/fictional"
    offline_cli.engine.side_effect = ArgumentError(sensitive_text)
    assert cli_main(COMMAND) != 0
    captured = capsys.readouterr()
    assert "dry-run=FAIL reason=" in captured.out
    assert sensitive_text not in captured.out + captured.err
    offline_cli.engine.assert_called_once()
    assert_no_send(offline_cli)
