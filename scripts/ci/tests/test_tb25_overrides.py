"""TB-25：验证 compose.sh 按目标服务自动附加仓库内覆盖层（不调用真实 docker/compose）。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "deploy" / "scripts" / "compose.sh"
D1 = "docker-compose.d1-override.yml"
AMOUNT = "docker-compose.amount-evidence.yml"


def sh(*args: str) -> tuple[list[str], list[str]]:
    env = dict(os.environ, AIA_PROFILE="dev")
    result = subprocess.run(
        [str(COMPOSE), "--print-overlay-files", *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    files: list[str] = []
    overlays: list[str] = []
    for line in result.stdout.splitlines():
        if line.startswith("FILES="):
            files = [Path(item).name for item in line.split("=", 1)[1].split()]
        elif line.startswith("OVERLAYS="):
            overlays = [Path(item).name for item in line.split("=", 1)[1].split()]
    return files, overlays


def test_project_wide_includes_both_overlays() -> None:
    files, overlays = sh("up", "-d", "--build", "--wait", "--wait-timeout", "300")
    assert files == ["docker-compose.yml", "docker-compose.dev.yml"]
    assert overlays == [D1, AMOUNT]


def test_api_gets_d1_and_amount() -> None:
    _, overlays = sh("up", "-d", "--no-deps", "--force-recreate", "api")
    assert overlays == [D1, AMOUNT]


def test_worker_gets_amount_only() -> None:
    _, overlays = sh("up", "-d", "--no-deps", "--force-recreate", "worker")
    assert overlays == [AMOUNT]


def test_ingest_gets_d1_only() -> None:
    _, overlays = sh("up", "-d", "--no-deps", "--force-recreate", "ingest")
    assert overlays == [D1]


def test_non_app_services_get_no_overlay() -> None:
    _, overlays = sh("up", "-d", "--no-deps", "--force-recreate", "beat", "signal-rt")
    assert overlays == []


def test_multi_service_union() -> None:
    _, overlays = sh("up", "-d", "--no-deps", "api", "worker")
    assert overlays == [D1, AMOUNT]


def test_logs_api_keeps_overlay() -> None:
    _, overlays = sh("logs", "api")
    assert overlays == [D1, AMOUNT]


def test_run_job_gets_no_overlay() -> None:
    _, overlays = sh("run", "--rm", "--no-deps", "migrate")
    assert overlays == []


def test_exec_service_gets_its_overlay() -> None:
    _, overlays = sh("exec", "ingest", "printenv")
    assert overlays == [D1]


def test_project_commands_include_both() -> None:
    assert sh("ps")[1] == [D1, AMOUNT]
    assert sh("down", "-v")[1] == [D1, AMOUNT]
