"""Compose 行情来源默认关闭，由部署环境显式选择。"""

import pytest
import yaml
from conftest import REPO

COMPOSE_DIR = REPO / "deploy/compose"
SOURCE_KEYS = ("REALTIME_QUOTES_SOURCE", "DAILY_BARS_SOURCE")


def test_source_keys_forwarded_with_off_defaults() -> None:
    compose = yaml.safe_load((COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    for service, keys in (("api", ("REALTIME_QUOTES_SOURCE",)), ("ingest", SOURCE_KEYS), ("worker", ("DAILY_BARS_SOURCE",))):
        for key in keys:
            assert services[service]["environment"].get(key) == "${" + key + ":-off}"


@pytest.mark.parametrize("filename", ["docker-compose.yml", "docker-compose.dev.yml"])
def test_services_do_not_hardcode_enabled_sources(filename: str) -> None:
    compose = yaml.safe_load((COMPOSE_DIR / filename).read_text(encoding="utf-8"))
    for service, config in compose["services"].items():
        environment = config.get("environment") or {}
        if isinstance(environment, list):
            entries = (entry.split("=", 1) for entry in environment if "=" in entry)
        else:
            entries = environment.items()
        for key, value in entries:
            if key in SOURCE_KEYS:
                assert value not in ("mairui", "fake"), (service, key)
