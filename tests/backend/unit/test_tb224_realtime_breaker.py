"""T-B224 realtime breaker tests with synthetic clocks and current stop reasons."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.marketdata.realtime_collect import RealtimeCollectionStoppedError
from app.workers import ingest


def _settings(cooldown: int = 300, interval: int = 0) -> SimpleNamespace:
    return SimpleNamespace(
        realtime_quotes_source="mairui",
        business=SimpleNamespace(
            realtime=SimpleNamespace(
                intervals=SimpleNamespace(quote_interval_s=interval),
                adaptive=SimpleNamespace(breaker_cooldown_s=cooldown),
            )
        ),
    )


@pytest.fixture(autouse=True)
def _reset_realtime_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest, "_last_realtime_quotes_tick", None)
    monkeypatch.setattr(ingest, "_realtime_breaker_until", None)


@pytest.mark.parametrize("reason", ["realtime_http_429", "realtime_http_503"])
def test_status_breaker_skips_during_cooldown_and_recovers(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    task = Mock(side_effect=RealtimeCollectionStoppedError(reason))
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    settings = _settings()
    ingest.tick_realtime_quotes(settings, now_monotonic=100.0)
    ingest.tick_realtime_quotes(settings, now_monotonic=399.9)
    assert task.call_count == 1
    ingest.tick_realtime_quotes(settings, now_monotonic=400.0)
    assert task.call_count == 2


def test_cooldown_reads_configuration_and_preserves_interval_and_halt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = Mock(
        side_effect=[
            RealtimeCollectionStoppedError("realtime_http_503"),
            RealtimeCollectionStoppedError("STOP_or_halt_present"),
        ]
    )
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    settings = _settings(cooldown=10, interval=15)
    ingest.tick_realtime_quotes(settings, now_monotonic=100.0)
    ingest.tick_realtime_quotes(settings, now_monotonic=109.9)
    assert task.call_count == 1
    ingest.tick_realtime_quotes(settings, now_monotonic=110.0)
    ingest.tick_realtime_quotes(settings, now_monotonic=114.9)
    assert task.call_count == 1
    ingest.tick_realtime_quotes(settings, now_monotonic=115.0)
    assert task.call_count == 2
    assert ingest._realtime_breaker_until is None


@pytest.mark.parametrize(
    "reason",
    ["realtime_http_500", "realtime_upstream_error", "STOP_or_halt_present"],
)
def test_other_stopped_errors_do_not_break(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    task = Mock(side_effect=RealtimeCollectionStoppedError(reason))
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    settings = _settings()
    ingest.tick_realtime_quotes(settings, now_monotonic=100.0)
    ingest.tick_realtime_quotes(settings, now_monotonic=100.1)

    assert task.call_count == 2
    assert ingest._realtime_breaker_until is None


def test_zero_cooldown_does_not_break(monkeypatch: pytest.MonkeyPatch) -> None:
    task = Mock(side_effect=RealtimeCollectionStoppedError("realtime_http_429"))
    monkeypatch.setattr("app.marketdata.realtime_collect.realtime_quotes_task", task)

    settings = _settings(cooldown=0)
    ingest.tick_realtime_quotes(settings, now_monotonic=100.0)
    ingest.tick_realtime_quotes(settings, now_monotonic=100.1)

    assert task.call_count == 2
    assert ingest._realtime_breaker_until is None
