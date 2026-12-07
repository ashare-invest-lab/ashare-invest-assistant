"""Exercise isolated PostgreSQL fixture configuration without opening a connection."""

# ruff: noqa: S101
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import psycopg
import pytest
from sqlalchemy.engine import make_url

from tests.backend.unit.test_gdata_c4_overview_pg import _c4_database_url
from tests.backend.unit.test_gdata_c4_overview_pg import pg_engine as c4_pg_engine  # noqa: F401


@pytest.fixture
def c4_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIA_TEST_C4_PG_PORT", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:55432/fixture_admin")


@pytest.mark.parametrize(
    "node_id",
    [
        "test_gdata_c4_overview_pg.py::test_fallback_isolates_licences",
        (
            "test_m1206_rv01_review_frozen_evidence.py::"
            "test_rv01_save_first_and_next_paired_versions_without_market_reads"
        ),
    ],
    ids=["c4", "rv01"],
)
def test_pg_fixture_reports_setup_error_without_dsn(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path, node_id: str
) -> None:
    monkeypatch.delenv("AIA_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    result = subprocess.run(  # noqa: S603 - current interpreter, fixed pytest nodes
        [
            sys.executable, "-m", "pytest", "-c", "tests/pytest.ini", "-q", "--color=no",
            "--tb=short", f"tests/backend/unit/{node_id}",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    output = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "1 error" in output, output
    assert "skipped" not in output, output
    assert "未设置 AIA_TEST_DATABASE_URL" in output, output


@pytest.mark.parametrize(
    ("dsn", "reason"),
    [
        ("", "未设置 AIA_TEST_DATABASE_URL"),
        ("broken", "格式无效"),
        ("mysql://aia@127.0.0.1:55432/fixture_admin", "需要隔离"),
        ("postgresql://aia@127.0.0.1:55432", "需要隔离"),
        ("postgresql://aia@127.0.0.1:55432/fixture_admin?application_name=fixture", "需要隔离"),
        ("postgresql://aia@127.0.0.1:55432/fixture_admin?", "需要隔离"),
        ("postgresql://aia@192.0.2.1:55432/fixture_admin", "需要隔离"),
        ("postgresql://other@127.0.0.1:55432/fixture_admin", "需要隔离"),
        ("postgresql://aia@127.0.0.1:0/fixture_admin", "需要隔离"),
        ("postgresql://aia@127.0.0.1:65536/fixture_admin", "需要隔离"),
        ("postgresql://aia@127.0.0.1:-1/fixture_admin", "需要隔离"),
    ],
    ids=[
        "empty", "unparseable", "non-postgres", "no-database", "query", "empty-query",
        "non-loopback", "other-user", "zero-port", "out-of-range-port", "negative-port",
    ],
)
def test_c4_rejects_malformed_dsn(
    c4_env: None, monkeypatch: pytest.MonkeyPatch, dsn: str, reason: str
) -> None:
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", dsn)
    with pytest.raises(pytest.fail.Exception, match=reason):
        _c4_database_url()


@pytest.mark.parametrize(
    "port",
    [
        "0", "65536", "-1", "abc", "", " 55432", "55432 ", "55432.0", "5543２", "0055432",
        "0" * 5000,
    ],
    ids=[
        "zero", "too-high", "negative", "letters", "empty", "leading-space", "trailing-space",
        "fraction", "full-width", "padded-over-five-digits", "oversized",
    ],
)
def test_c4_rejects_invalid_env_port(
    c4_env: None, monkeypatch: pytest.MonkeyPatch, port: str
) -> None:
    monkeypatch.setenv("AIA_TEST_C4_PG_PORT", port)
    if port == "0":
        # Align endpoints so the port range check itself must reject zero.
        monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:0/fixture_admin")
    with pytest.raises(pytest.fail.Exception, match="AIA_TEST_C4_PG_PORT 必须是"):
        _c4_database_url()


@pytest.mark.parametrize(("port_text", "port"), [("55431", 55431), ("05432", 5432)])
def test_c4_accepts_an_explicit_loopback_port(
    c4_env: None, monkeypatch: pytest.MonkeyPatch, port_text: str, port: int
) -> None:
    monkeypatch.setenv("AIA_TEST_C4_PG_PORT", port_text)
    with pytest.raises(pytest.fail.Exception, match="需要隔离"):
        _c4_database_url()

    monkeypatch.setenv("AIA_TEST_DATABASE_URL", f"postgresql://aia@127.0.0.1:{port}/fixture_admin")
    assert _c4_database_url().port == port


def test_c4_accepts_default_and_ci_ports(c4_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _c4_database_url().port == 55432

    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:5432/o67_aia_test")
    with pytest.raises(pytest.fail.Exception, match="需要隔离"):
        _c4_database_url()

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert _c4_database_url().port == 5432
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:5432/fixture_admin")
    with pytest.raises(pytest.fail.Exception, match="需要隔离"):
        _c4_database_url()
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:5432/o67_aia_test")
    monkeypatch.setenv("AIA_TEST_C4_PG_PORT", "")
    with pytest.raises(pytest.fail.Exception, match="AIA_TEST_C4_PG_PORT 必须是"):
        _c4_database_url()


def test_c4_fixture_reports_admin_connection_failure(
    c4_env: None, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setenv("AIA_TEST_C4_PG_PORT", "55431")
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "postgresql://aia@127.0.0.1:55431/fixture_admin")
    connect = Mock(side_effect=psycopg.OperationalError("synthetic connection failure"))
    monkeypatch.setattr(psycopg, "connect", connect)

    with pytest.raises(pytest.fail.Exception, match="无法连接 AIA_TEST_DATABASE_URL"):
        request.getfixturevalue("c4_pg_engine")

    connect.assert_called_once()
    (admin_dsn,) = connect.call_args.args
    assert (make_url(admin_dsn).host, make_url(admin_dsn).port) == ("127.0.0.1", 55431)
