"""Ingest heartbeat realtime quote scheduling stays inside the ingest boundary."""

from __future__ import annotations

import http.client
import logging
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.marketdata.realtime_collect import RealtimeCollectionStoppedError
from app.workers import ingest


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def reject(*_args: object, **_kwargs: object) -> None:
        pytest.fail("realtime tick test attempted network access")

    monkeypatch.delenv("MAIRUI_LICENCE", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", reject)
    monkeypatch.setattr(socket, "create_connection", reject)
    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
    monkeypatch.setattr(http.client.HTTPConnection, "request", reject)


def _settings(source: str = "mairui", interval: int = 15) -> SimpleNamespace:
    return SimpleNamespace(
        realtime_quotes_source=source,
        business=SimpleNamespace(
            realtime=SimpleNamespace(intervals=SimpleNamespace(quote_interval_s=interval))
        ),
    )


def test_realtime_tick_calls_when_gate_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    task = Mock()
    engine = Mock()
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    ingest.tick_realtime_quotes(_settings(), engine=engine, now_monotonic=100.0)

    task.assert_called_once_with(_settings(), engine=engine)


def test_realtime_tick_skips_before_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    task = Mock()
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", 100.0)
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    ingest.tick_realtime_quotes(_settings(), engine=Mock(), now_monotonic=114.9)

    task.assert_not_called()


def test_realtime_tick_skips_when_source_is_not_mairui(monkeypatch: pytest.MonkeyPatch) -> None:
    task = Mock()
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    ingest.tick_realtime_quotes(_settings(source="off"), engine=Mock(), now_monotonic=100.0)

    task.assert_not_called()


def test_realtime_tick_logs_task_error_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    task = Mock(side_effect=RuntimeError("synthetic failure"))
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    ingest.tick_realtime_quotes(_settings(), engine=Mock(), now_monotonic=100.0)

    task.assert_called_once()


def _assert_tick_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    expected_message: str,
) -> None:
    task = Mock(side_effect=error)
    engine = Mock()
    settings = _settings()
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    with caplog.at_level(logging.WARNING):
        ingest.tick_realtime_quotes(settings, engine=engine, now_monotonic=100.0)

    task.assert_called_once_with(settings, engine=engine)
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.getMessage() == expected_message
    assert record.exc_info is None


@pytest.mark.parametrize(
    "reason",
    [
        "realtime_json_invalid",
        "realtime_timestamp_missing",
        "realtime_timestamp_invalid",
        "realtime_code_invalid",
        "realtime_upstream_error",
        "credential_echo_rejected",
        "STOP_or_halt_present",
        "ingest_core_unavailable",
        "egress_lease_unavailable",
        "realtime_session_closed",
        "realtime_licence_unavailable",
        "engine_unavailable",
        "realtime_http_101",
        "realtime_http_103",
        "realtime_http_200",
        "realtime_http_404",
        "realtime_http_429",
        "realtime_http_503",
        "egress_halt_present",
        "egress_single_egress_not_held",
        "egress_core_unavailable",
        "egress_licence_unavailable",
        "egress_core_denied",
        "egress_replay_offline_no_request",
    ],
)
def test_realtime_tick_logs_allowed_stop_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reason: str
) -> None:
    _assert_tick_warning(
        monkeypatch,
        caplog,
        RealtimeCollectionStoppedError(reason),
        f"realtime quotes tick failed: RealtimeCollectionStoppedError reason={reason}",
    )


class _NonStringReason:
    def __str__(self) -> str:
        return "realtime_json_invalid"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("realtime_http_42",), id="http-two-digits"),
        pytest.param(("realtime_http_1234",), id="http-four-digits"),
        pytest.param(("realtime_http_４２９",), id="http-fullwidth-digits"),
        pytest.param(("realtime_http_429\n",), id="http-trailing-newline"),
        pytest.param(("egress_not_a_code",), id="egress-unlisted-suffix"),
        pytest.param((), id="missing-args"),
        pytest.param((429,), id="non-string-int"),
        pytest.param((_NonStringReason(),), id="non-string-with-allowed-str"),
        pytest.param(("unlisted_stop_reason",), id="unlisted-reason"),
    ],
)
def test_realtime_tick_logs_unknown_stop_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, args: tuple[object, ...]
) -> None:
    _assert_tick_warning(
        monkeypatch,
        caplog,
        RealtimeCollectionStoppedError(*args),
        "realtime quotes tick failed: RealtimeCollectionStoppedError reason=unknown",
    )


@pytest.mark.parametrize(
    ("reason", "logged_reason"),
    [("credential_echo_rejected", "credential_echo_rejected"), ("unlisted_stop_reason", "unknown")],
    ids=["allowed-reason", "unknown-reason"],
)
def test_realtime_tick_omits_extra_stop_error_args(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    reason: str,
    logged_reason: str,
) -> None:
    error = RealtimeCollectionStoppedError(
        reason, "https://evil.example/secret", "synthetic response body"
    )
    _assert_tick_warning(
        monkeypatch,
        caplog,
        error,
        f"realtime quotes tick failed: RealtimeCollectionStoppedError reason={logged_reason}",
    )


def test_realtime_tick_ignores_str_override_in_stop_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Reason(str):
        def __str__(self) -> str:
            return "synthetic exception detail"

    _assert_tick_warning(
        monkeypatch,
        caplog,
        RealtimeCollectionStoppedError(Reason("realtime_json_invalid")),
        "realtime quotes tick failed: RealtimeCollectionStoppedError reason=realtime_json_invalid",
    )


def test_realtime_tick_logs_only_ordinary_error_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _assert_tick_warning(
        monkeypatch,
        caplog,
        RuntimeError("realtime_json_invalid", "https://evil.example/secret"),
        "realtime quotes tick failed: RuntimeError",
    )
