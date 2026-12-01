"""Fictional 1m payloads with socket and egress calls blocked."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import inspect
import socket
import uuid
from decimal import Decimal
from unittest.mock import Mock

import pytest
from sqlalchemy import Engine

from app.cli.__main__ import main as cli_main
from app.ingest import minute_bars_today as today
from app.ingest.upstream import Signal

CODE = "689999.SH"
DAY = dt.date(2026, 12, 1)
ROW = {
    "t": "2026-12-01T09:31:00+08:00", "o": 11, "h": 12, "l": 10, "c": 11.5,
    "v": "12.5", "a": "140.25", "pc": 10, "sf": 0,
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    denied = Mock(side_effect=AssertionError("unexpected network call"))
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(today.egress, "mairui_get", denied)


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


def _live(engine: Engine) -> today.TodayEgress:
    return today.TodayEgress(
        engine=engine, core=Mock(), lease=today.egress.EgressLease(held=False),
        user_id=uuid.UUID(int=1), licence_id=uuid.UUID(int=2), secret="",
        clock=lambda: dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC),
        transport=Mock(side_effect=AssertionError("unexpected wire request")),
    )


def test_dry_run_parses_without_writes_or_egress() -> None:
    engine = Mock(spec=Engine)
    result = today.backfill_today(CODE, DAY, body=[ROW, {}], live=_live(engine))
    assert (len(result.bars), result.rejected, result.written) == (1, 1, 0)
    assert engine.mock_calls == []


def test_zero_budget_refuses_live_before_writes_or_egress() -> None:
    engine = Mock(spec=Engine)
    assert today.MINUTE_BARS_TODAY_BATCH_LIMIT == 0
    with pytest.raises(today.DailyHaltError, match="MINUTE_BARS_TODAY_BATCH_LIMIT=0"):
        today.backfill_today(CODE, DAY, dry_run=False, live=_live(engine))
    assert engine.mock_calls == []


def test_ip_limit_aborts_before_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Mock(spec=Engine)
    live = _live(engine)
    send = Mock(return_value=today.egress.EgressResult(429, [ROW], Signal.IP_LIMITED, []))
    monkeypatch.setattr(today.egress, "mairui_get", send)
    monkeypatch.setattr(today, "MINUTE_BARS_TODAY_BATCH_LIMIT", 1)
    with pytest.raises(today.DailyHaltError, match="ip_limited"):
        today.backfill_today(CODE, DAY, dry_run=False, live=live)
    send.assert_called_once()
    assert send.call_args.kwargs["path"] == "/hsstock/today/689999/1/"
    assert send.call_args.kwargs["transport"] is live.transport
    assert "query" not in send.call_args.kwargs
    assert engine.mock_calls == []


def test_cli_default_help_and_explicit_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    command = ["minute-bars-backfill", "--code", CODE, "--date", "2026-12-01"]
    assert cli_main(command) == 0
    assert "dry-run" in (output := capsys.readouterr().out)
    assert "accepted=0 rejected=0 written=0" in output
    with pytest.raises(SystemExit) as help_exit:
        cli_main(["minute-bars-backfill", "--help"])
    assert help_exit.value.code == 0
    help_output = capsys.readouterr().out
    assert "--code" in help_output
    assert "--date" in help_output
    assert "--apply" not in help_output
    with pytest.raises(SystemExit) as blocked:
        cli_main([*command, "--apply"])
    assert blocked.value.code == 2
    assert "MINUTE_BARS_TODAY_BATCH_LIMIT=0" in capsys.readouterr().err
