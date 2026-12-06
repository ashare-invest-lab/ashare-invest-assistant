"""Isolated worker → Redis heartbeat → §7.9 admin route, without live storage."""

from __future__ import annotations

import datetime as dt
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import redis
from app.auth import deps
from app.ingest import daily_bars, daily_lists, runtime
from app.licences import ingest_status
from app.workers import ingest

from tests.backend.api_app.test_admin_users_patch_t_b150 import offline_client  # noqa: F401

pytestmark = pytest.mark.unit
NOW = dt.datetime(2026, 10, 12, tzinfo=dt.UTC)
TS = int(NOW.timestamp())
ALL = "麦蕊全部采集已暂停（含实时行情、分时、历史日线和例行日线）"
OTHER = [
    {"key": "master.snapshot_rejected", "level": "critical", "message": "名单"},
    {"key": "daily_bars.close_recon", "level": "warning", "message": "对账"},
    {"key": "master.quote_missing", "level": "warning", "message": "行情"},
]


@pytest.fixture
def monitor(request, make_settings, monkeypatch, tmp_path):
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    client = request.getfixturevalue("offline_client").client
    rds = Mock()
    rds.exists.return_value = 0
    engine = SimpleNamespace(connect=lambda: nullcontext(Mock()))
    client.app.dependency_overrides.update(
        {deps.get_engine: lambda: engine, deps.get_redis: lambda: rds}
    )
    monkeypatch.setattr(ingest_status, "now_utc", lambda: NOW)
    monkeypatch.setattr(ingest_status.service, "ingest_licences", lambda *_: ([], False))
    for name, value in [
        ("_leader", None),
        ("_oldest_queued", {}),
        ("_errors_24h", []),
        ("_used_last_minute", 0),
        ("_ip_alerts_24h", 0),
        ("master_alerts", [OTHER[0], OTHER[2]]),
        ("close_recon_alerts", [OTHER[1]]),
    ]:
        monkeypatch.setattr(ingest_status, name, Mock(return_value=value))

    monkeypatch.setattr(ingest, "INSTANCE_ID", "synthetic")
    monkeypatch.setattr(ingest, "time", SimpleNamespace(time=lambda: TS))
    monkeypatch.setattr(redis.Redis, "from_url", Mock(return_value=rds))
    monkeypatch.setattr(runtime, "get_ingest_core", lambda: None)
    monkeypatch.setattr(runtime, "tick_ingest_core", Mock())
    monkeypatch.setattr(daily_lists, "HALT", tmp_path / "shared")
    monkeypatch.setattr(daily_bars, "HALT", tmp_path / "history")
    monkeypatch.setattr(daily_bars, "ROUTINE_HALT", tmp_path / "routine")
    settings = make_settings(database_url=None)

    def publish():
        ingest.write_heartbeat(settings)
        key, raw = rds.set.call_args.args
        assert key == settings.ingest_heartbeat_key
        assert rds.set.call_args.kwargs == {"ex": settings.business.ingest.heartbeat.ttl_s}
        rds.get.return_value = raw
        return json.loads(raw)

    def read():
        response = client.get("/api/v1/admin/ingest/status")
        assert response.status_code == 200
        assert "synthetic-detail" not in response.text
        return response.json()

    return SimpleNamespace(publish=publish, read=read, redis=rds)


@pytest.mark.parametrize(
    ("flags", "scope", "message"),
    [
        (["shared", "history"], "all", ALL),
        (["shared"], "all", ALL),
        (["shared", "history", "routine"], "all", ALL),
        (["history"], "history", "麦蕊历史日线采集已暂停"),
        (["routine"], "routine", "麦蕊例行日线和分时采集已暂停，日线补缺和多日回补也受影响"),
        (["history", "routine"], "history_and_routine", "麦蕊历史日线、例行日线和分时采集已暂停"),
    ],
)
def test_worker_halt_and_clear(monitor, tmp_path, flags, scope, message):
    original = monitor.publish()
    assert original == {
        "ts": TS,
        "instance_id": "synthetic",
        "leader": True,
        "version": ingest.APP_VERSION,
        "budget_used_last_minute": 0,
        "queue_depth": {"p0": 0, "p1": 0, "p2": 0},
    }
    for name in flags:
        (tmp_path / name).write_text("synthetic-detail", encoding="utf-8")
    payload = monitor.publish()
    body = monitor.read()
    assert body["heartbeat"] == "ok"
    assert body["alerts"] == [
        {"level": "critical", "key": "mairui.halted", "message": message},
        *OTHER,
    ]
    assert payload == {**original, "mairui_halt": scope}
    for name in flags:
        (tmp_path / name).unlink()
    assert monitor.publish() == original
    assert monitor.read()["alerts"] == OTHER


@pytest.mark.parametrize(
    ("patch", "state"),
    [
        ({"ts": TS - 121}, "stale"),
        ({"ts": TS + 1}, "ok"),
        ({"ts": True}, "stale"),
        ({"leader": 1}, "ok"),
        ({"leader": False}, "ok"),
        ({"mairui_halt": None}, "ok"),
        ({"mairui_halt": ["all"]}, "ok"),
        ({"mairui_halt": "synthetic-detail"}, "ok"),
    ],
)
def test_ignore_unconfirmed_scope(monitor, patch, state):
    monitor.redis.get.return_value = json.dumps(
        {**monitor.publish(), "mairui_halt": "all", **patch}
    )
    body = monitor.read()
    assert (body["heartbeat"], body["alerts"]) == (state, OTHER)


def test_old_paused_unavailable_and_malformed(monitor):
    old = monitor.publish()
    assert "mairui_halt" not in old
    assert monitor.read()["alerts"] == OTHER
    monitor.redis.get.return_value = json.dumps({**old, "mairui_halt": "all"})
    monitor.redis.exists.return_value = 1
    paused = monitor.read()
    assert (paused["heartbeat"], paused["alerts"]) == ("paused", OTHER)
    monitor.redis.exists.return_value = 0
    monitor.redis.get.return_value = b"{"
    bad = monitor.read()
    assert (bad["heartbeat"], bad["alerts"]) == ("stale", OTHER)
    monitor.redis.get.side_effect = redis.RedisError("synthetic-detail")
    unknown = monitor.read()
    assert (unknown["heartbeat"], unknown["alerts"]) == ("unknown", OTHER)


@pytest.mark.parametrize("error", [PermissionError, RuntimeError])
def test_unreadable_flags_do_not_block_heartbeat_or_tick(monitor, monkeypatch, error):
    flag = Mock()
    flag.exists.side_effect = error("synthetic-detail")
    monkeypatch.setattr(daily_lists, "HALT", flag)
    assert "mairui_halt" not in monitor.publish()
    flag.exists.assert_called_once()
    runtime.tick_ingest_core.assert_called_once()
    assert monitor.read()["alerts"] == OTHER
