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
LIMITS_TARGET = "/etc/nginx/aia-limits.conf"

STUB = r"""#!/bin/bash
set -eu
printf '%s\n' "${1-}" >> "$DOCKER_CALLS"
case "$1" in
  info|inspect) ;;
  compose)
    printf '%s\0' "$@" > "$DOCKER_ARGV"
    printf '%s\0' "${AIA_DAILY_AMOUNT_UNIT_FILE-<unset>}" "$COMPOSE_PROJECT_NAME" "$AIA_VOLUME_PREFIX" \
      "$AIA_SECRETS_DIR" "$AIA_BACKEND_IMAGE" "$AIA_FRONTEND_IMAGE" > "$DOCKER_ENV"
    if [[ -n "${REAL_CONFIG_DOCKER-}" ]]; then
      [[ "${*: -3}" == 'config --format json' ]] || exit 99
      exec "$REAL_CONFIG_DOCKER" "$@"
    fi ;;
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
            "DOCKER_ENV": str(tmp_path / "docker-env"),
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


def _docker_record(stack: Path, name: str) -> list[str]:
    return (stack.parent / name).read_text(encoding="utf-8").split("\0")[:-1]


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
    argv = _docker_record(fake_stack, "docker-argv")
    assert argv == [
        "compose", "-p", "tb25-fixture",
        "--project-directory", str(directory),
        "--env-file", str(fake_stack / "deploy/env/.env"),
        *_file_flags(_compose_files(directory, profile, enabled)),
        *args,
    ]


@pytest.mark.parametrize("quote", ["", "'", '"'], ids=["unquoted", "single-quoted", "double-quoted"])
@pytest.mark.parametrize("shell_value", [None, "", "other"], ids=["unset", "empty", "nonempty"])
def test_switch_precedence_and_normalization(
    fake_stack: Path, evidence_file: Path, quote: str, shell_value: str | None
) -> None:
    # A nonempty-only shell test reopens the layer for an empty override; missing export or stripping every # corrupts interpolation.
    evidence_file = evidence_file.rename(evidence_file.with_name("synthetic#amount evidence.json"))
    other = evidence_file.with_name("other.json")
    other.write_text("{}\n", encoding="utf-8")
    with (fake_stack / "deploy/env/.env").open("a", encoding="utf-8") as env_file:
        env_file.write(f"{SWITCH}={quote}{evidence_file}{quote}\t# evidence fixture\n")
    variables = {} if shell_value is None else {SWITCH: str(other) if shell_value else ""}
    expected = variables.get(SWITCH, str(evidence_file))
    args = ("ps", "-q", "postgres")
    result = _run_wrapper(fake_stack, "live", *args, **variables)
    assert result.returncode == 0, result.stderr
    assert _docker_record(fake_stack, "docker-argv")[7:] == [
        *_file_flags(_compose_files(fake_stack / COMPOSE_DIR, "live", bool(expected))), *args,
    ]
    assert _docker_record(fake_stack, "docker-env")[0] == expected


def test_shared_dotenv_keys_ignore_trailing_comments(fake_stack: Path) -> None:
    # Parsing the raw right-hand side leaks comments into project/volume names, secret paths or image tags.
    secrets_dir = fake_stack.parent / "placeholders"
    (fake_stack / "deploy/env/.env").write_text(
        "COMPOSE_PROJECT_NAME=comment-project # comment\n"
        "AIA_VOLUME_PREFIX='comment-volume' # comment\n"
        f'AIA_SECRETS_DIR="{secrets_dir}" # comment\n'
        "AIA_BACKEND_IMAGE=synthetic-backend:fixture # comment\n"
        "AIA_FRONTEND_IMAGE='synthetic-frontend:fixture' # comment\n",
        encoding="utf-8",
    )
    result = _run_wrapper(fake_stack, "live", "config")
    assert result.returncode == 0, result.stderr
    assert _docker_record(fake_stack, "docker-argv")[1:3] == ["-p", "comment-project"]
    assert _docker_record(fake_stack, "docker-env")[1:] == [
        "comment-project", "comment-volume", str(secrets_dir), "synthetic-backend:fixture", "synthetic-frontend:fixture",
    ]


@pytest.mark.parametrize("value", ['"" # off', "'' # off", " # off"])
def test_empty_dotenv_switch_with_comment_is_off(fake_stack: Path, value: str) -> None:
    # Keeping the trailing comment would turn a disabled switch into a relative evidence path.
    with (fake_stack / "deploy/env/.env").open("a", encoding="utf-8") as env_file:
        env_file.write(f"{SWITCH}={value}\n")
    result = _run_wrapper(fake_stack, "live", "up", "nginx")
    assert result.returncode == 0, result.stderr
    assert _docker_record(fake_stack, "docker-argv")[7:] == [
        "-f", str(fake_stack / COMPOSE_DIR / BASE), "up", "nginx",
    ]


def _invalid_overlay(stack: Path, evidence: Path, invalid: str) -> tuple[str, str]:
    if invalid == "relative":
        # 故意用启动词命名证据，以捕获把开关值也纳入参数匹配的实现。
        return evidence.rename(evidence.with_name("up")).name, f"{SWITCH} 必须是绝对路径"
    if invalid == "missing-evidence":
        missing = evidence.with_name("missing.json")
        return str(missing), f"{SWITCH} 指向的文件不存在：{missing}"
    overlay = stack / COMPOSE_DIR / AMOUNT
    overlay.unlink()
    return str(evidence), f"缺少覆盖层文件：{overlay}"


@pytest.mark.parametrize("invalid", ["relative", "missing-evidence", "missing-yml"])
@pytest.mark.parametrize("args", [
    ("up", "nginx"),  # 按服务判断，误放未挂证据的 nginx 启动。
    ("start",),  # 只拦 up 会漏掉 start。
    ("restart", "api"),  # 只拦创建容器的词会漏掉 restart。
    ("run", "--rm", "ingest"),  # 把一次性 run 当成维护命令。
    ("create",),  # 只拦直接启动容器的命令，漏掉 create。
    ("scale", "worker=2"),  # 把 scale 当成仅修改配置的命令。
    ("watch",),  # 把 watch 当成只读监控命令。
    ("-f", "ps", "up"),  # 把 -f 的文件名 ps 当成子命令。
    ("--file", "ps", "up"),  # 把 --file 的文件名 ps 当成子命令。
    ("-p", "ps", "up"),  # 把 -p 的项目名 ps 当成子命令。
    ("--profile", "ps", "up", "worker"),  # 把 --profile 的值 ps 当成子命令。
    ("--env-file", "ps", "up"),  # 把 --env-file 的文件名 ps 当成子命令。
    ("--project-directory", "ps", "up"),  # 把 --project-directory 的目录名 ps 当成子命令。
    ("--workdir", "ps", "up"),  # 把 --workdir 的目录名 ps 当成子命令。
    ("--ansi", "never", "up"),  # 把 --ansi 的值 never 当成子命令。
    ("--progress", "plain", "up"),  # 把 --progress 的值 plain 当成子命令。
    ("--parallel", "2", "up"),  # 把 --parallel 的值 2 当成子命令。
    ("--help=false", "up"),  # 把 --help=false 当成未知选项就停止扫描。
    ("up", "--help=false"),  # 看到 --help 前缀就放行整个调用。
    ("--version=false", "up"),  # 把 --version=false 当成带值选项而跳过 up。
    ("up", "--version=false"),  # 看到 --version 前缀就放行整个调用。
    ("-h=false", "up"),  # 遇到未识别的 -h=false 就返回空子命令。
    ("up", "-h=false"),  # 把任意位置的 -h=false 当成帮助请求放行。
    ("-v=false", "up"),  # 把 -v=false 当成带值选项而跳过 up。
    ("up", "-v=false"),  # 把任意位置的 -v=false 当成版本请求放行。
    ("--help=false", "watch"),  # 只为 up 特判 --help=false 会漏掉 watch。
    ("--help=false", "scale", "api=1"),  # 只为 up 特判 --help=false 会漏掉 scale。
    ("--dry-run", "--help=false", "up", "--no-start"),  # 把 dry-run 或 no-start 当成豁免。
    ("-f", "x", "--version=false", "up"),  # 跳过 -f x 后遇到未知选项就停止扫描。
    ("--ansi", "never", "--help=false", "restart"),  # 跳过 --ansi never 后误判为帮助请求。
    ("--help", "up"),  # 把裸 --help 当成豁免。
    ("ps", "up"),  # 只看第一个非选项参数会漏掉后面的 up。
    ("--file", "up", "ps"),  # 跳过 --file 的值会漏掉作为值出现的 up。
    ("--unknown-option", "ps", "up"),  # 在未知选项处停止会漏掉后面的 up。
    ("--unknown-option", "-f", "ps", "up"),  # 因未知选项而跳过余下参数会漏掉 up。
    ("--print-overlay-files", "up"),  # 让层列表入口跳过检查会漏掉 up。
])
def test_invalid_overlay_blocks_start_words_before_docker(
    fake_stack: Path, evidence_file: Path, invalid: str, args: tuple[str, ...]
) -> None:
    path, diagnostic = _invalid_overlay(fake_stack, evidence_file, invalid)
    result = _run_wrapper(fake_stack, "live", *args, **{SWITCH: path})
    assert result.returncode == 2, result.stderr
    assert not (fake_stack.parent / "docker-calls").exists()
    assert diagnostic in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("invalid", ["relative", "missing-evidence", "missing-yml"])
@pytest.mark.parametrize("args", [
    ("push",),  # 沿用非启动白名单会误拦 push。
    ("build",),  # 把构建镜像的 build 当成启动命令。
    ("pull",),  # 把拉取镜像的 pull 当成启动命令。
    ("help",),  # 沿用非启动白名单会误拦 help。
    ("--help",),  # 子命令为空时一律拒绝会误拦 --help。
    ("--help=false",),  # 一律拒绝未经识别的选项会误拦 --help=false。
    ("--version=false",),  # 要求选项后必须有子命令会误拦 --version=false。
    (),  # 把无参数调用当成启动命令。
    ("down",),  # 缺证据时无条件拒绝会妨碍撤下运行栈。
    ("stop", "worker"),  # 把 stop 当成启动命令会妨碍停止 worker。
    ("ps", "-q", "postgres"),  # 缺证据时无条件拒绝会妨碍查询 Postgres 状态。
    ("logs", "-f", "api"),  # 把 logs 的 -f 当成全局选项并改写参数会破坏日志查看。
    ("config", "--services"),  # 缺证据时无条件拒绝会妨碍查询服务列表。
    ("update",),  # 子串匹配会把 update 中的 up 误拦。
    ("startup",),  # 前缀匹配会把 startup 当成 start 误拦。
    ("--up",),  # 去掉前导连字符会把 --up 当成 up 误拦。
    ("up=1",),  # 按等号切分会把 up=1 当成 up 误拦。
    ("ps", "name up"),  # 把一个参数按空格拆开会误拦其中的 up。
    ("ps", "up\n"),  # 去掉尾部空白会把含换行的参数当成 up 误拦。
    ("unknown",),  # 把未知子命令从严处理为拦。
    ("ps\n",),  # 把含空白、无法识别的参数从严处理为拦。
    ("--unknown-option", "ps"),  # 把未知选项直接当成应拦截的命令会误拦。
    ("--profile", "ps"),  # 把只有全局选项的调用从严处理为拦。
    ("-f", "x", "ps"),  # 重组全局选项会丢失调用方传入的 -f。
    ("--profile", "*", "down"),  # 丢弃用户指定的 profile 会改变 down 的范围。
    ("--no-ansi", "ps"),  # 丢弃已知全局标志会改变转发给 ps 的显示选项。
    ("--dry-run=false", "ps"),  # 剥掉全局标志的显式值会改变调用方的设置。
    ("--profile", "*", "config", "--format", "json"),  # 丢弃全局或子命令选项会改变配置输出。
])
def test_invalid_overlay_warns_and_forwards_without_start_words(
    fake_stack: Path, evidence_file: Path, invalid: str, args: tuple[str, ...]
) -> None:
    # Rejecting every command strands running stacks; dropping a present overlay changes the forwarded layer set.
    path, diagnostic = _invalid_overlay(fake_stack, evidence_file, invalid)
    result = _run_wrapper(fake_stack, "dev", *args, **{SWITCH: path})
    assert result.returncode == 0, result.stderr
    assert f"警告：{diagnostic}" in result.stderr
    assert _docker_record(fake_stack, "docker-argv")[7:] == [
        *_file_flags(_compose_files(fake_stack / COMPOSE_DIR, "dev", invalid != "missing-yml")), *args,
    ]
    assert _docker_record(fake_stack, "docker-env")[0] == path


@pytest.mark.parametrize("invalid", ["relative", "missing-evidence", "missing-yml"])
def test_invalid_overlay_warns_and_prints_layers_without_docker(
    fake_stack: Path, evidence_file: Path, invalid: str,
) -> None:
    # 把只读自检列为启动类会阻止输出层列表，转发给 Docker 则破坏只读入口。
    path, diagnostic = _invalid_overlay(fake_stack, evidence_file, invalid)
    result = _run_wrapper(fake_stack, "dev", "--print-overlay-files", "ps", **{SWITCH: path})
    assert result.returncode == 0, result.stderr
    assert f"警告：{diagnostic}" in result.stderr
    directory = fake_stack / COMPOSE_DIR
    expected_files = " ".join(map(str, _compose_files(directory, "dev", False)))
    expected_overlay = "" if invalid == "missing-yml" else str(directory / AMOUNT)
    assert result.stdout.splitlines() == [f"FILES={expected_files}", f"OVERLAYS={expected_overlay}"]
    assert not (fake_stack.parent / "docker-calls").exists()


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
    config = fake_stack / "deploy/env/.env"
    config.chmod(0o644)
    before = config.stat().st_ctime_ns
    result = _run_wrapper(fake_stack, profile, "--print-overlay-files", **variables)
    assert config.stat().st_ctime_ns == before
    assert result.returncode == 0, result.stderr
    directory = fake_stack / COMPOSE_DIR
    expected_files = " ".join(map(str, _compose_files(directory, profile, False)))
    expected_overlay = str(directory / AMOUNT) if enabled else ""
    assert result.stdout.splitlines() == [f"FILES={expected_files}", f"OVERLAYS={expected_overlay}"]
    assert not (fake_stack.parent / "docker-calls").exists()


def test_print_overlay_files_uses_example_without_initializing(fake_stack: Path, evidence_file: Path) -> None:
    # Copying .env.example and chmod'ing it before printing creates a file in the read-only path.
    env_file = fake_stack / "deploy/env/.env"
    example = env_file.with_name(".env.example")
    env_file.unlink()
    example.write_text(f'{SWITCH}="{evidence_file}" # fixture\n', encoding="utf-8")
    example.chmod(0o644)
    before = example.stat()
    env_dir_ctime = example.parent.stat().st_ctime_ns
    result = _run_wrapper(fake_stack, "live", "--print-overlay-files")
    assert result.returncode == 0, result.stderr
    assert f"OVERLAYS={fake_stack / COMPOSE_DIR / AMOUNT}" in result.stdout.splitlines()
    assert not env_file.exists()
    assert example.parent.stat().st_ctime_ns == env_dir_ctime
    assert example.stat().st_ctime_ns == before.st_ctime_ns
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


@pytest.mark.parametrize("case", ["unset-uses-dotenv", "empty-disables", "missing-evidence-warns"])
def test_wrapper_switch_precedence_with_real_config(
    fake_stack: Path, evidence_file: Path, docker_cli: str, case: str,
) -> None:
    # Attaching the amount layer despite an empty shell override makes real Compose fail its :? interpolation.
    for name in (BASE, AMOUNT):
        shutil.copyfile(REPO / COMPOSE_DIR / name, fake_stack / COMPOSE_DIR / name)
    with (fake_stack / "deploy/env/.env").open("a", encoding="utf-8") as env_file:
        env_file.write(f'{SWITCH}="{evidence_file}" # fixture\nPOSTGRES_PASSWORD=placeholder\n')
    if case == "missing-evidence-warns":
        evidence_file.unlink()
    variables = {SWITCH: ""} if case == "empty-disables" else {}
    result = _run_wrapper(
        fake_stack, "live", "config", "--format", "json",
        REAL_CONFIG_DOCKER=docker_cli, DOCKER_CONFIG=str(fake_stack.parent / "docker-config"), **variables,
    )
    assert result.returncode == 0, result.stderr
    if case == "missing-evidence-warns":
        assert f"警告：{SWITCH} 指向的文件不存在：{evidence_file}" in result.stderr
    services = json.loads(result.stdout)["services"]
    for service in ("api", "worker"):
        sources = [mount["source"] for mount in services[service]["volumes"] if mount["target"] == EVIDENCE_TARGET]
        assert sources == ([] if case == "empty-disables" else [str(evidence_file)])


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
    env_file = tmp_path / ".env"
    mode_config = f"MAIRUI_MODE={mairui_mode}\nREALTIME_QUOTES_SOURCE=mairui\n" if mairui_mode else ""
    env_file.write_text(mode_config, encoding="utf-8")
    files = _compose_files(REPO / COMPOSE_DIR, profile, enabled)
    result = subprocess.run(
        [docker_cli, "compose", "--env-file", str(env_file), *_file_flags(files), "--profile", "*", "config", "--format", "json"],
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

    # An added gateway mount could replace the limit file only with the amount layer enabled.
    limits_file = "limits.dev.conf" if profile == "dev" else "limits.conf"
    limits_mounts = [mount for mount in services["nginx"]["volumes"] if mount["target"] == LIMITS_TARGET]
    assert len(limits_mounts) == 1
    assert limits_mounts[0]["source"] == str(REPO / "deploy/nginx" / limits_file)
    assert limits_mounts[0]["read_only"] is True

    # #901 D2: no compose layer may hard-code MAIRUI_MODE; .env's value must reach api and ingest in both profiles,
    # and without .env the default is replay. Wrong implementation caught: dev layer with literal "replay" (old behaviour).
    expected_mode = "live" if mairui_mode == "live" else "replay"
    expected_source = "mairui" if mairui_mode == "live" else "off"
    for name in ("api", "ingest"):
        environment = services[name]["environment"]
        assert environment["MAIRUI_MODE"] == expected_mode, name
        assert environment["REALTIME_QUOTES_SOURCE"] == expected_source, name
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


@pytest.mark.parametrize("assignment,filename", [
    ("export {key}='{path}' # fixture", "exported # path"),
    ('{key}="{path}" # fixture', 'double"quote'),
    ("{key}='{path}' # fixture", "single'quote"),
    ("{key}='{path}' # fixture", "two\nlines\n"),
])
def test_dotenv_evidence_filename(fake_stack: Path, assignment: str, filename: str) -> None:
    # A line-based grep or retaining the quote escape selects a different bind source.
    path = fake_stack.parent / filename
    path.touch()
    encoded = str(path).replace('"', r'\"').replace("'", r"\'")
    with (fake_stack / "deploy/env/.env").open("a") as config:
        config.write(assignment.format(key=SWITCH, path=encoded) + "\n")
    result = _run_wrapper(fake_stack, "live", "up", "api")
    assert result.returncode == 0, result.stderr
    assert str(fake_stack / COMPOSE_DIR / AMOUNT) in _docker_record(fake_stack, "docker-argv")
    assert _docker_record(fake_stack, "docker-env")[0] == str(path)


def test_assignment_inside_multiline_value_is_data(fake_stack: Path) -> None:
    with (fake_stack / "deploy/env/.env").open("a") as config:
        config.write(f"FIXTURE_DESCRIPTION='first line\n{SWITCH}=unrelated-fixture-text\nlast line'\n")
    result = _run_wrapper(fake_stack, "live", "--print-overlay-files")
    assert result.returncode == 0
    assert "OVERLAYS=" in result.stdout.splitlines()
    assert "unrelated-fixture-text" not in result.stderr


def test_shell_filename_is_literal(fake_stack: Path) -> None:
    path = fake_stack.parent / "literal ; $HOME [*] #\nnext line"
    path.touch()
    result = _run_wrapper(fake_stack, "dev", "up", **{SWITCH: str(path)})
    assert result.returncode == 0, result.stderr
    assert _docker_record(fake_stack, "docker-env")[0] == str(path)
    assert _docker_record(fake_stack, "docker-argv")[-3:] == ["-f", str(fake_stack / COMPOSE_DIR / AMOUNT), "up"]


@pytest.mark.parametrize("key", ["COMPOSE_PROJECT_NAME", "AIA_VOLUME_PREFIX", "AIA_SECRETS_DIR"])
def test_invalid_setting_diagnostic_only_names_the_key(fake_stack: Path, key: str) -> None:
    with (fake_stack / "deploy/env/.env").open("a") as config:
        config.write(f"{key}='unrelated fixture value' # fixture\n")
    result = _run_wrapper(fake_stack, "dev", "--print-overlay-files")
    assert result.returncode == 2
    assert key in result.stderr and "unrelated fixture value" not in result.stderr


def test_missing_multiline_filename_has_one_diagnostic(fake_stack: Path) -> None:
    path = str(fake_stack.parent / "missing\nfixture")
    result = _run_wrapper(fake_stack, "live", "up", **{SWITCH: path})
    assert result.returncode == 2
    assert len(result.stderr.splitlines()) == 1 and SWITCH in result.stderr
    assert not (fake_stack.parent / "docker-calls").exists()


@pytest.mark.parametrize("command,expected_rc", [("up", 2), ("ps", 0)])
def test_non_path_switch_value_stays_out_of_diagnostics(fake_stack: Path, command: str, expected_rc: int) -> None:
    # A misplaced connection string is not an evidence pathname.
    marker = "fixture://unrelated-setting.invalid/example"
    with (fake_stack / "deploy/env/.env").open("a") as config:
        config.write(f"{SWITCH}={marker}\n")
    result = _run_wrapper(fake_stack, "dev", command)
    assert result.returncode == expected_rc and SWITCH in result.stderr
    assert marker not in result.stderr
