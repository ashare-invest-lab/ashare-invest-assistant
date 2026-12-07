import logging
from types import SimpleNamespace

import pytest

from app.ingest import (
    benchmark_close,
    bj_market_close,
    daily_lists,
    personal_minute_close,
    runtime,
    sector_close,
    verify_licence,
)
from app.ingest.egress import EGRESS_DENIED_CODES, EgressDenied
from app.workers import ingest


class _FormattedCode(str):
    def __format__(self, _spec: str) -> str:
        return "synthetic_upstream_text"


def test_denied_tick_reason_normalizes_and_filters_code() -> None:
    fixed = EgressDenied(_FormattedCode("halt_present"))
    assert ingest._denied_tick_reason(fixed) == " reason=halt_present"
    outside = EgressDenied("halt_present")
    outside.code = "synthetic_outside_code"
    assert ingest._denied_tick_reason(outside) == ""

    class NotDeniedError(Exception):
        code = "halt_present"

    assert ingest._denied_tick_reason(NotDeniedError("body")) == ""
    assert ingest._denied_tick_reason(RuntimeError("secret body")) == ""
    assert "halt_present" in EGRESS_DENIED_CODES


def _settings() -> SimpleNamespace:
    heartbeat = SimpleNamespace(ttl_s=30)
    return SimpleNamespace(
        redis_url="redis://fixture",
        ingest_heartbeat_key="hb",
        ingest_paused_key="pause",
        health_check_timeout_s=1,
        daily_bars_source="off",
        business=SimpleNamespace(ingest=SimpleNamespace(heartbeat=heartbeat)),
    )


@pytest.mark.parametrize("listed", [False, True])
def test_minute_warnings_only_log_fixed_code(
    listed: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    exc = EgressDenied(_FormattedCode("halt_present"))

    def tick(*_args: object, **kwargs: object) -> None:
        if bool(kwargs.get("listed")) == listed:
            raise exc

    monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *_a, **_k: _FakeRedis())
    monkeypatch.setattr(ingest, "tick_realtime_quotes", lambda *_a, **_k: None)
    monkeypatch.setattr(ingest, "_mairui_halt_scope", lambda: None)
    monkeypatch.setattr(daily_lists, "tick", lambda *_a, **_k: None)
    monkeypatch.setattr(verify_licence, "tick", lambda *_a, **_k: None)
    monkeypatch.setattr(bj_market_close, "advance", lambda *_a, **_k: None)
    monkeypatch.setattr(sector_close, "tick", lambda *_a, **_k: None)
    monkeypatch.setattr(benchmark_close, "tick", lambda *_a, **_k: None)
    monkeypatch.setattr(personal_minute_close, "tick", tick)
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: SimpleNamespace(engine=object()))
    monkeypatch.setattr(runtime, "tick_ingest_core", lambda *_a, **_k: None)

    with caplog.at_level(logging.WARNING):
        ingest.write_heartbeat(_settings())

    prefix = "listed" if listed else "personal"
    messages = [r.getMessage() for r in caplog.records if r.getMessage().startswith(prefix)]
    assert len(messages) == 1
    assert "reason=halt_present" in messages[0]
    assert "synthetic_upstream_text" not in messages[0]


class _FakeRedis:
    def set(self, *_args: object, **_kwargs: object) -> bool:
        return True

    def exists(self, *_args: object, **_kwargs: object) -> int:
        return 0

    def close(self) -> None:
        return None
