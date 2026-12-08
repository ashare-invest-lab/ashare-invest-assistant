"""TB-25：验证 compose.sh 转发的参数及真实 Compose 合成结果。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import REPO
from test_compose_existing import BACK, Fixture, card_proof

COMPOSE_DIR = Path("deploy/compose")
COMPOSE = Path("deploy/scripts/compose.sh")
BASE = "docker-compose.yml"
DEV = "docker-compose.dev.yml"
AMOUNT = "docker-compose.amount-evidence.yml"
SWITCH = "AIA_DAILY_AMOUNT_UNIT_FILE"
EVIDENCE_ENV = "DAILY_AMOUNT_UNIT_EVIDENCE"
EVIDENCE_TARGET = "/run/aia-daily-amount-unit.json"

STUB = r"""#!/bin/bash
set -eu
printf '%s\n' "${1-}" >> "$DOCKER_CALLS"
case "$1" in
  info|inspect) ;;
  compose) printf '%s\0' "$@" > "$DOCKER_ARGV" ;;
  *) exit 99 ;;
esac
"""


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def evidence_file(tmp_path: Path) -> Path:
    path = tmp_path / "synthetic amount evidence.json"
    path.write_text("{}\n", encoding="utf-8")
    return path


@pytest.fixture
def fake_stack(tmp_path: Path) -> Path:
    stack = tmp_path / "stack"
    for directory in (COMPOSE_DIR, COMPOSE.parent, Path("deploy/env")):
        (stack / directory).mkdir(parents=True)
    shutil.copyfile(REPO / COMPOSE, stack / COMPOSE)

    for name in (BASE, DEV, AMOUNT):
        (stack / COMPOSE_DIR / name).write_text("services: {}\n", encoding="utf-8")

    placeholders = tmp_path / "placeholders"
    placeholders.mkdir()
    (stack / "deploy/env/.env").write_text(
        "COMPOSE_PROJECT_NAME=tb25-fixture\n"
        "AIA_VOLUME_PREFIX=tb25-fixture\n"
        f"AIA_SECRETS_DIR={placeholders}\n",
        encoding="utf-8",
    )
    # Synthetic role values satisfy the wrapper's hex check. The key helper is a stub.
    for index, role in enumerate(("aia_api", "aia_ingest", "aia_maint"), start=1):
        (placeholders / f"db_password_{role}").write_text(f"{index:016x}\n", encoding="utf-8")
    _write_executable(stack / COMPOSE.parent / "app-master-key-ensure.sh", "#!/bin/bash\nexit 0\n")

    bindir = tmp_path / "bin"
    bindir.mkdir()
    _write_executable(bindir / "docker", STUB)
    return stack


def _run_wrapper(
    stack: Path, profile: str, *args: str, **variables: str
) -> subprocess.CompletedProcess[str]:
    tmp_path = stack.parent
    return subprocess.run(
        ["bash", str(stack / COMPOSE), *args],
        cwd=tmp_path,
        env={
            "HOME": str(tmp_path),
            "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.defpath}",
            "DOCKER_CALLS": str(tmp_path / "docker-calls"),
            "DOCKER_ARGV": str(tmp_path / "docker-argv"),
            "AIA_PROFILE": profile,
            **variables,
        },
        capture_output=True,
        text=True,
        timeout=10,
    )


def _compose_files(directory: Path, profile: str, enabled: bool) -> list[Path]:
    files = [directory / BASE]
    if profile == "dev":
        files.append(directory / DEV)
    if enabled:
        files.append(directory / AMOUNT)
    return files


def _file_flags(files: list[Path]) -> list[str]:
    return [arg for path in files for arg in ("-f", str(path))]


@pytest.mark.parametrize("profile", ["dev", "live"])
@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
@pytest.mark.parametrize(
    "args",
    [
        ("up", "api"),
        ("up", "--no-deps", "worker"),
        ("config", "--format", "json"),
        ("ps", "--format", "json"),
        ("down", "--rmi", "all"),
        ("config", "-o", "rendered config.json"),
    ],
    ids=["up-api", "up-worker", "config-json", "ps-json", "down-rmi", "config-output"],
)
def test_overlay_layers_in_forwarded_argv(
    fake_stack: Path, evidence_file: Path, profile: str, enabled: bool, args: tuple[str, ...]
) -> None:
    variables = {SWITCH: str(evidence_file)} if enabled else {}
    result = _run_wrapper(fake_stack, profile, *args, **variables)
    assert result.returncode == 0, result.stderr

    directory = fake_stack / COMPOSE_DIR
    argv = (fake_stack.parent / "docker-argv").read_text(encoding="utf-8").split("\0")
    assert argv == [
        "compose", "-p", "tb25-fixture",
        "--project-directory", str(directory),
        "--env-file", str(fake_stack / "deploy/env/.env"),
        *_file_flags(_compose_files(directory, profile, enabled)),
        *args, "",
    ]


def test_switch_can_be_read_from_fixture_env(fake_stack: Path, evidence_file: Path) -> None:
    with (fake_stack / "deploy/env/.env").open("a", encoding="utf-8") as env_file:
        env_file.write(f'{SWITCH}="{evidence_file}"\n')

    result = _run_wrapper(fake_stack, "live", "ps", "--format", "json")
    assert result.returncode == 0, result.stderr
    argv = (fake_stack.parent / "docker-argv").read_text(encoding="utf-8").split("\0")
    assert argv[-6:] == ["-f", str(fake_stack / COMPOSE_DIR / AMOUNT), "ps", "--format", "json", ""]


@pytest.mark.parametrize("profile", ["dev", "live"])
@pytest.mark.parametrize("invalid", ["relative", "missing"])
def test_bad_evidence_path_stops_before_docker(
    fake_stack: Path, evidence_file: Path, profile: str, invalid: str
) -> None:
    if invalid == "relative":
        path = evidence_file.name
        diagnostic = "绝对路径"
    else:
        path = str(evidence_file.with_name("missing.json"))
        diagnostic = "不存在"

    result = _run_wrapper(fake_stack, profile, "up", "api", **{SWITCH: path})
    assert result.returncode == 2, result.stderr
    assert not (fake_stack.parent / "docker-calls").exists(), "invalid evidence path reached Docker"
    assert SWITCH in result.stderr and diagnostic in result.stderr


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_existing_only_keeps_original_layers(tmp_path: Path, evidence_file: Path, enabled: bool) -> None:
    stack = Fixture(tmp_path)
    (stack.wd / AMOUNT).write_text("services: {}\n", encoding="utf-8")
    # Test both the unset switch and a valid host evidence path while preserving an explicit original layer.
    if enabled:
        stack.vars[SWITCH] = str(evidence_file)
    stack.roster(True)

    proof = card_proof(stack, BACK, phase="forward")
    result = stack.run("--existing-only", *proof, "-f", str(stack.extra), *BACK)
    assert result.returncode == 0, result.stderr
    argv = (tmp_path / "sent").read_text(encoding="utf-8").splitlines()
    assert argv[7:] == [*_file_flags([stack.base, stack.dev, stack.extra]), *BACK]


@pytest.mark.parametrize("profile", ["dev", "live"])
@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_print_overlay_files(
    fake_stack: Path, evidence_file: Path, profile: str, enabled: bool
) -> None:
    variables = {SWITCH: str(evidence_file)} if enabled else {}
    result = _run_wrapper(fake_stack, profile, "--print-overlay-files", **variables)
    assert result.returncode == 0, result.stderr
    directory = fake_stack / COMPOSE_DIR
    expected_files = " ".join(map(str, _compose_files(directory, profile, False)))
    expected_overlay = str(directory / AMOUNT) if enabled else ""
    assert result.stdout.splitlines() == [f"FILES={expected_files}", f"OVERLAYS={expected_overlay}"]
    assert not (fake_stack.parent / "docker-calls").exists()


def _isolated_docker_env(directory: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(directory),
        "DOCKER_CONFIG": str(directory / "docker-config"),
        "TMPDIR": str(directory),
        "COMPOSE_DISABLE_ENV_FILE": "1",
    }


@pytest.fixture(scope="module")
def docker_cli(tmp_path_factory: pytest.TempPathFactory) -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker compose is unavailable")
    directory = tmp_path_factory.mktemp("docker-version")
    result = subprocess.run(
        [docker, "compose", "version"],
        cwd=directory,
        env=_isolated_docker_env(directory),
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0:
        pytest.skip("docker compose version is unavailable")
    return docker


@pytest.mark.parametrize("profile", ["dev", "live"])
@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("mairui_mode", [None, "live"], ids=["default-mode", "explicit-live-mode"])
def test_rendered_compose(
    tmp_path: Path, evidence_file: Path, docker_cli: str, profile: str, enabled: bool,
    mairui_mode: str | None,
) -> None:
    env = {
        **_isolated_docker_env(tmp_path),
        "POSTGRES_PASSWORD": "placeholder",
        "AIA_DB_API_PASSWORD": "placeholder",
        "AIA_DB_INGEST_PASSWORD": "placeholder",
        "COMPOSE_PROJECT_NAME": "tb25-fixture",
        "AIA_VOLUME_PREFIX": "tb25-fixture",
        "AIA_SECRETS_DIR": str(tmp_path / "placeholders"),
    }
    if enabled:
        env[SWITCH] = str(evidence_file)
    if mairui_mode is not None:
        env["MAIRUI_MODE"] = mairui_mode
    files = _compose_files(REPO / COMPOSE_DIR, profile, enabled)
    result = subprocess.run(
        [docker_cli, "compose", *_file_flags(files), "--profile", "*", "config", "--format", "json"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr

    services = json.loads(result.stdout)["services"]
    for name in ("api", "worker"):
        service = services[name]
        environment = service["environment"]
        mounts = [
            mount for mount in service.get("volumes", [])
            if mount["target"] == EVIDENCE_TARGET or mount.get("source") == str(evidence_file)
        ]
        if enabled:
            assert environment[EVIDENCE_ENV] == EVIDENCE_TARGET, name
            assert len(mounts) == 1, (name, mounts)
            (mount,) = mounts
            assert mount["type"] == "bind", name
            assert mount["target"] == EVIDENCE_TARGET, name
            assert mount["source"] == str(evidence_file), name
            assert mount["read_only"] is True, name
        else:
            assert EVIDENCE_ENV not in environment, name
            assert mounts == [], (name, mounts)

    expected_mode = "live" if profile == "live" and mairui_mode == "live" else "replay"
    assert services["ingest"]["environment"]["MAIRUI_MODE"] == expected_mode
    for name in ("api", "worker", "ingest"):
        assert services[name]["depends_on"]["db-roles"]["condition"] == "service_completed_successfully", name
    for name, service in services.items():
        assert "extra_hosts" not in service, name
        logging = service["logging"]
        assert logging["driver"] == "json-file", name
        assert logging["options"]["max-size"] == "10m", name
        assert logging["options"]["max-file"] == "5", name


def test_amount_overlay_text_has_no_mode_or_host_overrides() -> None:
    contents = (REPO / COMPOSE_DIR / AMOUNT).read_text(encoding="utf-8")
    forbidden = ("MAIRUI_MODE", "REALTIME_QUOTES_SOURCE", "extra_hosts", "/mnt/")
    assert [token for token in forbidden if token in contents] == []


def test_d1_overlay_removed() -> None:
    assert not (REPO / COMPOSE_DIR / "docker-compose.d1-override.yml").exists()
