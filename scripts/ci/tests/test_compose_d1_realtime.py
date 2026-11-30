"""D1 实时行情覆盖仅在显式追加 -f 时生效。"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from check_gateway_limits import extra_compose_files
from conftest import REPO

COMPOSE_DIR = REPO / "deploy/compose"
BASE = "docker-compose.yml"
DEV = "docker-compose.dev.yml"
OVERLAY = REPO / "deploy/overlays/docker-compose.d1-realtime.yml"
KEYS = ("MAIRUI_MODE", "REALTIME_QUOTES_SOURCE", "DAILY_BARS_SOURCE")


def test_overlay_bytes() -> None:
    assert hashlib.sha256(OVERLAY.read_bytes()).hexdigest() == (
        "bd584d3501a42191d05aadf2982928113b80d1a2a28a6f480d23ad8d9bb1aae0"
    )


def test_compose_directory_has_only_base_and_dev() -> None:
    assert extra_compose_files(REPO) == []
    assert all((COMPOSE_DIR / name).is_file() for name in (BASE, DEV))


def test_compose_wrapper_requires_explicit_overlay() -> None:
    script = (REPO / "deploy/scripts/compose.sh").read_text(encoding="utf-8")
    base = f'FILES=(-f "$ROOT/deploy/compose/{BASE}")'
    dev = f'FILES+=(-f "$ROOT/deploy/compose/{DEV}")'
    assert re.findall(r"\bFILES\+?=\([^\n)]*\)", script) == [base, dev]
    assert f'\n{base}\ncase "$PROFILE" in\n  dev)  {dev} ;;\n' in script
    assert '"${FILES[@]}" "$@"' in script
    assert "overlays" not in script


def _compose_sources(tmp_path: Path, with_overlay: bool) -> dict[str, dict[str, str]]:
    # 不继承宿主机的 Compose 插值变量或口令。
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    try:
        available = subprocess.run(["docker", "compose", "version"], capture_output=True,
                                   env=env, cwd=tmp_path).returncode == 0
    except OSError:
        available = False
    if not available:
        if os.environ.get("AIA_CI_REQUIRE_DOCKER") == "1":
            pytest.fail("AIA_CI_REQUIRE_DOCKER=1，但 docker compose 不可用", pytrace=False)
        pytest.skip("docker compose 不可用")

    secrets_dir = tmp_path / "fixture-secrets"
    secrets_dir.mkdir()
    env_file = tmp_path / "fixture.env"
    env_file.write_text(
        "COMPOSE_PROJECT_NAME=aia-ci\nAIA_VOLUME_PREFIX=aia-ci\n"
        f"AIA_SECRETS_DIR={secrets_dir}\n"
        "POSTGRES_PASSWORD=ci\n"
        "AIA_DB_API_PASSWORD=ci\nAIA_DB_INGEST_PASSWORD=ci\nMAIRUI_MODE=replay\nDAILY_BARS_SOURCE=mairui\n",
        encoding="utf-8",
    )
    args = ["docker", "compose", "-p", "aia-ci", "--project-directory", str(COMPOSE_DIR),
            "--env-file", str(env_file), "-f", str(COMPOSE_DIR / BASE), "-f", str(COMPOSE_DIR / DEV)]
    if with_overlay:
        args.extend(["-f", str(OVERLAY)])
    result = subprocess.run([*args, "config", "--format", "json"], capture_output=True,
                            text=True, encoding="utf-8", env=env, cwd=tmp_path)
    if result.returncode:
        # 只挡疑似口令/URL 的赋值或连接串，不挡变量名（否则 AIA_SECRETS_DIR 插值错误会被整段丢掉）
        sensitive = re.compile(
            r"(password|passwd|token|credential)\s*[=:]\s*\S"
            r"|://[^\s]+"
            r"|口令|密钥",
            re.IGNORECASE,
        )
        summary = next((line.strip()[:240] for line in reversed(result.stderr.splitlines())
                        if line.strip() and not sensitive.search(line)),
                       "stderr 无可显示的摘要")
        pytest.fail(f"docker compose config 退出码 {result.returncode}，{summary}", pytrace=False)

    try:
        services = json.loads(result.stdout)["services"]
        sources = {}
        for service in ("api", "ingest", "worker"):
            environment = services[service].get("environment") or {}
            sources[service] = {key: environment[key] for key in KEYS if key in environment}
    except (ValueError, KeyError, TypeError, AttributeError):
        pytest.fail("docker compose config 未返回预期的服务配置 JSON", pytrace=False)
    return sources


@pytest.mark.parametrize(
    "with_overlay, api, mode, realtime",
    [
        (False, {}, "replay", "off"),
        (True, {"MAIRUI_MODE": "live", "REALTIME_QUOTES_SOURCE": "mairui"}, "live", "mairui"),
    ],
    ids=["base-dev", "with-overlay"],
)
def test_compose_config(
    tmp_path: Path, with_overlay: bool, api: dict[str, str], mode: str, realtime: str,
) -> None:
    assert _compose_sources(tmp_path, with_overlay) == {
        "api": api,
        "ingest": {"MAIRUI_MODE": mode, "REALTIME_QUOTES_SOURCE": realtime, "DAILY_BARS_SOURCE": "mairui"},
        "worker": {"DAILY_BARS_SOURCE": "mairui"},
    }
