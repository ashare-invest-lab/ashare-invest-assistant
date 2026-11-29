"""Offline checks for the box-only milestone migration drill."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
from conftest import REPO

DRILL = REPO / "deploy/scripts/milestone-sync-drill.sh"
RUNBOOK = REPO / "deploy/runbooks/milestone-sync.md"


def _drill_source() -> str:
    return DRILL.read_text(encoding="utf-8")


def test_drill_bash_syntax() -> None:
    result = subprocess.run(
        ["bash", "-n", str(DRILL)],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_drill_isolated_cleanup_and_forbidden_operations() -> None:
    source = _drill_source()
    assert "docker rm -f" in source
    cleanup = re.search(r"cleanup\(\) \{(?P<body>.*?)\n\}", source, re.DOTALL)
    assert cleanup, "cleanup trap is required"
    body = cleanup.group("body")
    assert '"$container" == aia-o131-drill-*' in body
    assert "docker volume rm" not in source
    assert "down -v" not in source
    assert "worktree prune" not in source
    assert ".env" not in source


def test_drill_defaults_and_safe_runtime_defaults() -> None:
    source = _drill_source()
    assert 'from_ref="2dbfdee"' in source
    assert 'to_ref="origin/main"' in source
    assert '-c "port=${host_port}" -c listen_addresses=127.0.0.1' in source
    assert "timescale/timescaledb:2.31.0-pg16@sha256:" in source
    assert '[[ -s "$dump_file" ]]' in source

    env = os.environ.copy()
    env["DRILL_SELFTEST_ENV"] = "1"
    result = subprocess.run(
        ["bash", str(DRILL), "--from", "fixture", "--to", "target"],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "export MAIRUI_MODE=replay" in result.stdout
    assert "export DAILY_BARS_SOURCE=off" in result.stdout
    assert "export INTRADAY_ENABLED=false" in result.stdout
    assert "export APP_ENV=test" in result.stdout


KNOWN_EXTENSION_ERROR = 'pg_restore: error: extension "timescaledb" already exists'
KNOWN_COMMENT_ERROR = "pg_restore: error: COMMENT ON EXTENSION timescaledb"
UNKNOWN_RESTORE_ERROR = 'pg_restore: error: relation "synthetic_table" does not exist'


@pytest.mark.parametrize(
    ("fake_env", "failed_step"),
    [
        pytest.param({}, None, id="clean-restore"),
        pytest.param({"FAKE_LIST_FAIL": "1"}, "backup_verify", id="invalid-list"),
        pytest.param({"FAKE_DUMP_EMPTY": "1"}, "pg_dump", id="empty-dump"),
        pytest.param(
            {"FAKE_RESTORE_RC": "1", "FAKE_RESTORE_STDERR": "restore interrupted"},
            "backup_verify",
            id="nonzero-non-error-stderr",
        ),
        pytest.param(
            {"FAKE_RESTORE_RC": "1"},
            "backup_verify",
            id="nonzero-empty-stderr",
        ),
        pytest.param(
            {
                "FAKE_RESTORE_RC": "1",
                "FAKE_RESTORE_STDERR": f"{KNOWN_EXTENSION_ERROR}\n{KNOWN_COMMENT_ERROR}",
            },
            "backup_verify",
            id="nonzero-known-errors",
        ),
        pytest.param(
            {"FAKE_RESTORE_RC": "137"},
            "backup_verify",
            id="killed-empty-stderr",
        ),
        pytest.param(
            {"FAKE_RESTORE_RC": "137", "FAKE_RESTORE_STDERR": KNOWN_EXTENSION_ERROR},
            "backup_verify",
            id="killed-known-error",
        ),
        pytest.param(
            {
                "FAKE_RESTORE_RC": "1",
                "FAKE_RESTORE_STDERR": f"{KNOWN_EXTENSION_ERROR}\n{UNKNOWN_RESTORE_ERROR}",
            },
            "backup_verify",
            id="nonzero-unknown-error",
        ),
        pytest.param(
            {"FAKE_RESTORE_STDERR": UNKNOWN_RESTORE_ERROR},
            "backup_verify",
            id="zero-unknown-error",
        ),
        pytest.param(
            {"FAKE_RESTORE_STDERR": f"{KNOWN_EXTENSION_ERROR}\n{KNOWN_COMMENT_ERROR}"},
            None,
            id="zero-known-errors",
        ),
    ],
)
def test_backup_restore_gate_is_before_upgrade(
    fake_env: dict[str, str], failed_step: str | None
) -> None:
    with tempfile.TemporaryDirectory(prefix="milestone-drill-test-") as temp:
        root = Path(temp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        log_file = root / "calls.log"
        docker = bin_dir / "docker"
        docker.write_text(
            """#!/usr/bin/env bash
set -u
log=${FAKE_LOG:?}
printf 'docker %s\\n' "$*" >> "$log"
case "${1:-}" in
  run|cp|rm) exit 0 ;;
  exec)
    joined="$*"
    [[ "$joined" == *" pg_isready "* ]] && exit 0
    [[ "$joined" == *"pg_dump"* ]] && { [[ "${FAKE_DUMP_EMPTY:-0}" == 1 ]] || printf 'synthetic dump'; exit 0; }
    [[ "$joined" == *"pg_restore --list"* ]] && { [[ "${FAKE_LIST_FAIL:-0}" == 1 ]] && exit 1 || exit 0; }
    if [[ "$joined" == *" pg_restore "* ]]; then
      [[ -z "${FAKE_RESTORE_STDERR:-}" ]] || printf '%s\\n' "$FAKE_RESTORE_STDERR" >&2
      exit "${FAKE_RESTORE_RC:-0}"
    fi
    [[ "$joined" == *"psql"* ]] || exit 0
    [[ "$joined" == *"SELECT version_num"* ]] && { printf 'abc123\\n'; exit 0; }
    [[ "$joined" == *"count(*) FROM public.t_o131_drill"* ]] && { printf '3\\n'; exit 0; }
    [[ "$joined" == *"count(*) FROM app.dimension_definitions"* ]] && { printf '1\\n'; exit 0; }
    exit 0
    ;;
esac
exit 0
"""
        )
        uv = bin_dir / "uv"
        uv.write_text(
            """#!/usr/bin/env bash
set -u
printf 'uv %s env=%s/%s/%s/%s\\n' "$*" "${APP_ENV-}" "${MAIRUI_MODE-}" \\
  "${DAILY_BARS_SOURCE-}" "${INTRADAY_ENABLED-}" >> "${FAKE_LOG:?}"
if [[ "$*" == *"alembic heads"* ]]; then printf 'abc123 (head)\\n'; fi
exit 0
"""
        )
        docker.chmod(0o755)
        uv.chmod(0o755)

        env = os.environ.copy()
        for key in ("APP_ENV", "MAIRUI_MODE", "DAILY_BARS_SOURCE", "INTRADAY_ENABLED"):
            env.pop(key, None)
        env.update(
            PATH=f"{bin_dir}:{env['PATH']}",
            FAKE_LOG=str(log_file),
            DRILL_SELFTEST_ENV="0",
            DRILL_OUT=str(root / "out"),
            UV_CACHE_DIR=str(root / "uv-cache"),
            FAKE_LIST_FAIL="0",
            FAKE_DUMP_EMPTY="0",
            FAKE_RESTORE_RC="0",
            FAKE_RESTORE_STDERR="",
        )
        env.update(fake_env)
        result = subprocess.run(
            ["bash", str(DRILL), "--from", "HEAD", "--to", "HEAD"],
            capture_output=True,
            check=False,
            text=True,
            env=env,
            timeout=30,
        )
        assert (result.returncode == 0) == (failed_step is None), (
            result.stdout + result.stderr
        )
        calls = log_file.read_text(encoding="utf-8").splitlines()
        summary = json.loads(
            next(line for line in result.stdout.splitlines() if line.startswith("{"))
        )["steps"]
        upgrades = [
            i
            for i, line in enumerate(calls)
            if "uv run --frozen alembic upgrade head" in line
        ]
        assert all(
            line.endswith("env=test/replay/off/false")
            for line in calls
            if line.startswith("uv run")
        )

        if failed_step is not None:
            assert summary[failed_step]["result"] == "failed"
            assert summary["to_upgrade"]["result"] == "not_run"
            assert len(upgrades) == 1
            if "FAKE_RESTORE_RC" in fake_env or "FAKE_RESTORE_STDERR" in fake_env:
                restore_rc = env["FAKE_RESTORE_RC"]
                restore_stderr = env["FAKE_RESTORE_STDERR"]
                assert f"pg_restore 失败，rc={restore_rc}\n" in result.stdout
                if restore_stderr:
                    assert restore_stderr in result.stdout
                assert not any("timescaledb_post_restore()" in line for line in calls)
            return

        assert summary["backup_verify"]["result"] == "ok"
        assert len(upgrades) >= 2
        list_index = next(
            i for i, line in enumerate(calls) if "pg_restore --list" in line
        )
        verify_index = next(
            i
            for i, line in enumerate(calls)
            if "pg_restore -U aia -d aia_o131_verify_" in line
        )
        assert list_index < verify_index < upgrades[1]


def test_runbook_migration_and_smoke_markers() -> None:
    source = RUNBOOK.read_text(encoding="utf-8")
    for revision in ("0037", "0038", "0039"):
        assert revision in source
    for feature in ("实时行情", "市场概览", "禁投冷静期", "复盘页"):
        assert feature in source
    assert "未验证" in source
    assert "本脚本默认真跑" in source
    assert "备份可恢复性校验" in source
    assert "升级前校验备份可恢复，通过后才执行升级" in source


def test_runbook_user_backup_checks_use_source_counts() -> None:
    source = RUNBOOK.read_text(encoding="utf-8")
    assert "ee76304b" not in source
    user_steps = source.split("## 4. 执行步骤", 1)[1].split("## 6. 冒烟清单", 1)[0]
    assert "虚构" not in user_steps
    assert "夹具" not in user_steps
    assert "alembic_version=0036" in user_steps
    for table in ("app.accounts", "app.holdings", "app.trades"):
        assert table in user_steps
