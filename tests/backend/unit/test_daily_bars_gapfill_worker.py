"""Isolated compose interpolation, ingest entry and fast polling. No upstream transport."""

import builtins
import json
import os
import shutil
import subprocess
from unittest.mock import Mock

import pytest
import yaml
from app import config
from app.ingest import daily_bars_consumer as consumer
from app.ingest import daily_bars_gapfill_production as providers
from app.ingest import daily_lists, runtime, verify_licence
from app.workers import ingest
from pydantic import BaseModel, ValidationError


@pytest.mark.parametrize("enabled", [None, "", "true", "1"])
def test_compose_ingest_setting(tmp_path, repo_root, monkeypatch, enabled):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    key = "DAILY_BARS_GAPFILL_ENABLED"
    services = yaml.safe_load((repo_root / "deploy/compose/docker-compose.yml").read_text())[
        "services"
    ]
    assert [name for name, spec in services.items() if key in spec.get("environment", {})] == [
        "ingest"
    ]
    value = services["ingest"]["environment"][key]
    assert value == "${DAILY_BARS_GAPFILL_ENABLED:-false}"
    env = {"DOCKER_CONFIG": str(tmp_path)}
    if enabled is not None:
        env[key] = enabled
    docker = shutil.which("docker")
    if (
        docker
        and subprocess.run(
            [docker, "compose", "--env-file", os.devnull, "version"],
            cwd=tmp_path,
            env=env,
            check=False,
            capture_output=True,
        ).returncode
        == 0
    ):
        compose = tmp_path / "compose.yaml"
        compose.write_text(
            yaml.safe_dump(
                {"services": {"ingest": {"image": "fixture", "environment": {key: value}}}}
            )
        )
        rendered = subprocess.check_output(
            [
                docker,
                "compose",
                "--env-file",
                os.devnull,
                "-f",
                str(compose),
                "config",
                "--format",
                "json",
            ],
            cwd=tmp_path,
            env=env,
            text=True,
        )
        effective = json.loads(rendered)["services"]["ingest"]["environment"][key]
    else:
        effective = env.get(key) or value.split(":-")[1][:-1]
    monkeypatch.setenv(key, effective)
    assert config.Settings().daily_bars_gapfill_enabled is bool(enabled)


@pytest.mark.parametrize(("name", "value", "expected"), [
    ("DAILY_BARS_GAPFILL_ENABLED", "true", True),
    ("Daily_Bars_Gapfill_Enabled", "1", True),
    ("daily_bars_gapfill_enabled", "0", False),
    ("INGEST_DAILY_GAPFILL_ENABLED", "1", False),
    ("daily_bars_gapfill_enabled", "", None),
])
def test_gapfill_direct_environment(monkeypatch, name, value, expected):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    monkeypatch.delenv("DAILY_BARS_GAPFILL_ENABLED", raising=False)
    monkeypatch.setenv(name, value)
    if expected is None:
        with pytest.raises(ValidationError) as refused:
            config.Settings()
        assert [(e["loc"], e["type"]) for e in refused.value.errors()] == [
            (("daily_bars_gapfill_enabled",), "bool_parsing"),
        ]
    else:
        assert config.Settings().daily_bars_gapfill_enabled is expected


@pytest.mark.parametrize("name", ["daily_bars_gapfill_enabled", "ingest_daily_gapfill_enabled"])
def test_gapfill_constructor_copy_and_assignment(monkeypatch, name):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    monkeypatch.setenv("DAILY_BARS_GAPFILL_ENABLED", "true")
    closed = config.Settings(**{name: False})
    assert closed.daily_bars_gapfill_enabled is False
    exported = closed.model_dump(include={"ingest_daily_gapfill_enabled"})
    assert exported == {"ingest_daily_gapfill_enabled": False}
    assert config.Settings(**exported).daily_bars_gapfill_enabled is False
    opened = closed.model_copy(update={name: True})
    assert opened.ingest_daily_gapfill_enabled is True
    assert opened.model_copy(update={name: False}).daily_bars_gapfill_enabled is False
    assert closed.daily_bars_gapfill_enabled is False
    assert "daily_bars_gapfill_enabled" not in opened.__dict__
    with pytest.raises(ValidationError) as refused:
        setattr(opened, name, False)
    assert refused.value.errors()[0]["type"] == "frozen_instance"


@pytest.mark.parametrize("deep", [False, True])
@pytest.mark.parametrize("update", [None, {}, {"service_name": "worker"}])
def test_gapfill_copy_preserves_pydantic_behavior(monkeypatch, update, deep):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    settings = config.Settings(daily_bars_gapfill_enabled=False)
    copied = settings.model_copy(update=update, deep=deep)
    native = BaseModel.model_copy(settings, update=update, deep=deep)
    assert copied == native
    assert copied.model_fields_set == native.model_fields_set
    assert copied is not settings
    assert (copied.business is settings.business) is (not deep)


def test_gapfill_full_roundtrip_and_cached_environment(monkeypatch):
    key = "DAILY_BARS_GAPFILL_ENABLED"
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    monkeypatch.delenv(key, raising=False)
    config.get_settings.cache_clear()
    try:
        closed = config.get_settings()
        assert closed.daily_bars_gapfill_enabled is False
        monkeypatch.setenv(key, "true")
        assert config.get_settings() is closed
        assert config.Settings(**closed.model_dump()) == closed
        config.get_settings.cache_clear()
        opened = config.get_settings()
        assert opened.daily_bars_gapfill_enabled is True
        monkeypatch.setenv(key, "false")
        assert config.Settings(**opened.model_dump()) == opened
    finally:
        config.get_settings.cache_clear()


@pytest.mark.parametrize("section,field", [("auth", "password"), ("ingest", "licences")])
def test_full_roundtrip_rejects_extra_sensitive_input(monkeypatch, section, field):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    exported = config.Settings().model_dump()
    exported["business"][section][field]["credential"] = 1
    with pytest.raises(config.ConfigError, match="敏感键"):
        config.Settings(**exported)


@pytest.mark.parametrize(
    ("enabled", "source", "failure", "checks", "builds"),
    [
        (False, "mairui", "import", 0, 0),
        (True, "off", "import", 0, 0),
        (False, "off", "import", 0, 0),
        (True, "mairui", "selfcheck", 1, 0),
        (True, "mairui", "missing", 0, 0),
        (True, "mairui", "build", 1, 1),
        (True, "mairui", "history_denied", 1, 0),
        (True, "mairui", None, 1, 1),
    ],
)
def test_ingest_main_optional_provider(
    monkeypatch, enabled, source, failure, checks, builds
):
    monkeypatch.setattr(config, "read_secret", lambda _: None)
    settings = config.Settings(
        daily_bars_gapfill_enabled=enabled,
        daily_bars_source=source,
        redis_url="redis://localhost:1",
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(ingest, "bootstrap_ingest_core", Mock())
    monkeypatch.setattr(ingest._netguard, "install", Mock())
    monkeypatch.setattr("app.ingest.daily_reference_audit.prepare_audit_directory", lambda: True)
    monkeypatch.setattr(ingest, "_mairui_halt_scope", lambda: None)
    monkeypatch.setattr(ingest, "legacy_licence_present", lambda: False)
    monkeypatch.setattr(ingest, "master_key_present", lambda: False)
    real_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if failure == "missing" and name == providers.__name__:
            raise ImportError("可选模块缺失")
        if failure == "import" and name == providers.__name__:
            pytest.fail("关闭时导入了可选供证模块")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    check = Mock(side_effect=RuntimeError if failure == "selfcheck" else None, return_value=None)
    build = Mock(side_effect=ImportError if failure == "build" else None)
    monkeypatch.setattr(providers, "startup_self_check", check)
    monkeypatch.setattr(providers, "build_gapfill_inputs", build)
    client = Mock()
    client.exists.return_value = False
    monkeypatch.setattr(ingest.redis.Redis, "from_url", lambda *a, **kw: client)
    monkeypatch.setattr(runtime, "get_ingest_core", Mock(return_value=Mock()))
    heartbeat = Mock()
    monkeypatch.setattr(runtime, "tick_ingest_core", heartbeat)
    monkeypatch.setattr(ingest, "tick_realtime_quotes", Mock())
    monkeypatch.setattr(ingest, "_history_can_start", lambda *a, **kw: failure != "history_denied")
    tick = Mock()
    monkeypatch.setattr(consumer, "tick", tick)
    for mod, attr in [(daily_lists, "tick"), (verify_licence, "tick"), (consumer, "wake_delayed")]:
        monkeypatch.setattr(mod, attr, Mock())
    for path in [
        "daily_market_close.advance",
        "daily_history_continuation.advance",
        "personal_minute_close.tick",
        "benchmark_close.tick",
        "bj_market_close.advance",
        "sector_close.tick",
    ]:
        monkeypatch.setattr("app.ingest." + path, Mock())

    def run(name, *, tick, **kwargs):
        assert name == "ingest"
        tick(settings)
        if source == "mairui":
            tick(settings)  # 快速轮
        return 0

    monkeypatch.setattr(ingest, "run", run)
    assert ingest.main() == 0
    heartbeat.assert_called_once()
    assert (check.call_count, build.call_count) == (checks, builds)
    if source == "mairui":
        assert tick.call_count == 2
        first, fast = tick.call_args_list
        assert ("gapfill" in first.kwargs) is (bool(builds) and failure is None)
        assert "gapfill" not in fast.kwargs


@pytest.mark.parametrize("allow_history", [True, False])
def test_tick_discovery_failure_preserves_routine(monkeypatch, tmp_path, allow_history, caplog):
    from contextlib import nullcontext

    engine = Mock()
    engine.connect.return_value = nullcontext(Mock())
    monkeypatch.setattr(consumer, "batch_budget", lambda _: Mock(kind="fixed"))
    monkeypatch.setattr(consumer, "enqueue_listed_gaps", Mock())
    monkeypatch.setattr(consumer, "_resume", Mock())
    enqueue = Mock(side_effect=RuntimeError)
    monkeypatch.setattr(consumer, "enqueue_gaps", enqueue)
    monkeypatch.setattr(consumer, "next_daily_work", lambda *a, **kw: ({"id": 1}, False))
    process = Mock(return_value="done")
    monkeypatch.setattr(consumer, "process", process)
    assert (
        consumer.tick(
            engine,
            transport=Mock(),
            gapfill=Mock(),
            allow_history=allow_history,
            stop=tmp_path / "stop",
            halt=tmp_path / "halt",
        )
        == 1
    )
    assert enqueue.call_count == int(allow_history)
    process.assert_called_once()
    assert "gapfill" not in process.call_args.kwargs
    assert "gapfill" not in consumer._resume.call_args.kwargs
    summaries = [line for line in caplog.messages if "daily_bars_gapfill" in line]
    assert len(summaries) == int(allow_history)
    if allow_history:
        for field in ("candidates=unknown", "scan_failed=1", "elapsed_ms=", "last_success="):
            assert field in summaries[0]
