# ruff: noqa: S101
"""TO63 与 TB141 的父进程子进程路径在 TB114 审计钩子关闭后仍可用。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.ingest import netguard
from tests.backend.pg_o61 import lookup_tcp_owner
from tests.backend.unit.test_tb114_bootstrap_restart_t_t47 import _scoped_netguard
from tests.backend.unit.test_to63_gate_missing_apply_t_t44 import _psql


@pytest.fixture(autouse=True)
def _after_tb114_hook() -> None:
    with _scoped_netguard() as install:
        install()
        with pytest.raises(netguard.EgressBlocked, match="^subprocess$"):
            sys.audit("subprocess.Popen", sys.executable, [], None, None)


def test_to63_psql_subprocess_after_tb114_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """钩子关闭后真实 _psql 可启动本地命令。需要 /bin/sh，无需 PG 或口令目录。"""
    psql = tmp_path / "psql"
    psql.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    psql.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    env = {"PGHOST": "tb114.invalid", "PGPORT": "1", "PGUSER": "tb114_fake"}

    proc = _psql(env, "tt_fake", "SELECT 1")

    assert proc.returncode == 0
    assert proc.stdout.splitlines() == ["-v", "ON_ERROR_STOP=1", "-c", "SELECT 1"]


def test_tb141_docker_lookup_subprocess_after_tb114_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """钩子关闭后真实 lookup_tcp_owner 可启动 docker ps 路径。需要 /bin/sh，无需 Docker 或 PG。"""
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > docker-args\n', encoding="utf-8")
    docker.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    owner, reason = lookup_tcp_owner("tb114.invalid", 1)

    assert owner is None
    assert reason == "docker 未发现发布或 host 监听 1 的容器"
    assert (tmp_path / "docker-args").read_text(encoding="utf-8").splitlines() == [
        "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}",
    ]
