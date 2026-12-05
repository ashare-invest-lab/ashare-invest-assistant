"""SSE runtime configuration with fake Redis, fake transport, and no sockets."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.api.v1 import notifications as notifications_api
from app.notify import transport

OWNER = uuid.UUID(int=485)
AT = dt.datetime(2026, 11, 28, 12, tzinfo=dt.UTC)


def _settings(heartbeat_s: int, window_s: int) -> SimpleNamespace:
    return SimpleNamespace(
        business=SimpleNamespace(
            realtime=SimpleNamespace(
                notify=SimpleNamespace(
                    sse_heartbeat_s=heartbeat_s,
                    sse_replay_window_s=window_s,
                )
            )
        )
    )


class _Request:
    cookies: dict[str, str] = {}

    def __init__(self) -> None:
        self.calls = 0

    async def is_disconnected(self) -> bool:
        self.calls += 1
        return self.calls > 2


def _stream_chunks(
    heartbeat_s: int, window_s: int, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, Mock, Mock, Mock]:
    replay = Mock(return_value=[])
    flush = Mock()
    reset = Mock(return_value=None)
    monkeypatch.setattr(notifications_api, "replay", replay)
    monkeypatch.setattr(notifications_api, "flush", flush)
    monkeypatch.setattr(notifications_api, "reset_reason", reset)
    monkeypatch.setattr(
        notifications_api,
        "load_user",
        Mock(return_value=SimpleNamespace(status="approved")),
    )
    moments = iter(
        [
            AT,
            AT,
            AT + dt.timedelta(seconds=10),
            AT
            + dt.timedelta(
                seconds=10 + (heartbeat_s if heartbeat_s < 15 else heartbeat_s - 1)
            ),
        ]
    )

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return next(moments).astimezone(tz)

    monkeypatch.setattr(
        notifications_api,
        "dt",
        SimpleNamespace(datetime=Clock, UTC=dt.UTC, timedelta=dt.timedelta),
    )
    request = _Request()
    rds = SimpleNamespace(get=Mock(return_value=b"0"))
    store = SimpleNamespace(get=Mock(return_value=SimpleNamespace(user_id=str(OWNER))))
    response = asyncio.run(
        notifications_api.stream(
            request,
            SimpleNamespace(user_id=OWNER),
            Mock(),
            rds,
            store,
            _settings(heartbeat_s, window_s),
        )
    )

    async def collect() -> str:
        return "".join([chunk async for chunk in response.body_iterator])

    return asyncio.run(collect()), replay, flush, reset


def test_stream_defaults_to_15_second_heartbeat_and_600_second_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chunks, replay, flush, reset = _stream_chunks(15, 600, monkeypatch)

    assert chunks.count("event: heartbeat") == 1
    assert "retry: 3000" in chunks
    assert all(call.kwargs["window_s"] == 600 for call in replay.call_args_list)
    assert flush.call_args.kwargs["window_s"] == 600
    assert reset.call_args.kwargs["window_s"] == 600


def test_stream_uses_configured_heartbeat_and_window(monkeypatch: pytest.MonkeyPatch) -> None:
    chunks, replay, flush, reset = _stream_chunks(7, 120, monkeypatch)

    assert chunks.count("event: heartbeat") == 2
    assert all(call.kwargs["window_s"] == 120 for call in replay.call_args_list)
    assert flush.call_args.kwargs["window_s"] == 120
    assert reset.call_args.kwargs["window_s"] == 120


class _TransportRedis:
    def __init__(self) -> None:
        self.eval_calls: list[tuple[object, ...]] = []
        self.zrange_calls: list[tuple[float, float]] = []
        self.score = AT.timestamp()
        self.members: list[bytes] = []

    def eval(self, script: str, *args: object) -> object:
        self.eval_calls.append((script, *args))
        if script == transport.CLAIM:
            return self.members
        return b"1"

    def zscore(self, _key: str, _member: str) -> float:
        return self.score

    def zrangebyscore(self, _key: str, minimum: float, maximum: float) -> list[bytes]:
        self.zrange_calls.append((minimum, maximum))
        return [b"2"]

    def hget(self, _key: str, _identifier: str) -> bytes:
        return json.dumps({"event": "heartbeat", "data": {"at": "synthetic"}}).encode()


def test_transport_functions_default_to_600_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    rds = _TransportRedis()
    identifier = transport.publish(rds, OWNER, "heartbeat", {"at": "synthetic"}, AT)

    assert identifier == "1"
    publish_call = rds.eval_calls[0]
    assert publish_call[-3] == AT.timestamp() - 600
    assert publish_call[-2] == 600
    assert "ARGV[4]" in transport.PUBLISH

    events = transport.replay(rds, OWNER, "1", AT)
    assert events[0]["id"] == "2"
    assert rds.zrange_calls == [(AT.timestamp() - 600, AT.timestamp())]

    rds.score = AT.timestamp() - 601
    assert transport.reset_reason(rds, OWNER, "1", AT, "1") == "expired"

    row = SimpleNamespace()
    conn = Mock()
    conn.execute.return_value.one_or_none.return_value = row
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value = conn
    monkeypatch.setattr(transport, "project", Mock(return_value={"id": "synthetic"}))
    rds.members = [f"{OWNER}|{uuid.uuid4()}|bucket".encode()]
    assert transport.flush(engine, rds, AT) == 1
    assert rds.eval_calls[-1][-3] == AT.timestamp() - 600
    assert rds.eval_calls[-1][-2] == 600
