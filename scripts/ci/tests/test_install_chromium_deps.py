"""离线验证 Chromium 系统依赖安装的重试与清理。"""

import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "install_chromium_deps.sh"
ARCHIVE = "https://archive.ubuntu.com/ubuntu/"
EC2_MIRRORS = (
    "http://us-west-2.ec2.archive.ubuntu.com/ubuntu/\tpriority:1\n"
    f"{ARCHIVE}\tpriority:7\n"
    "http://security.ubuntu.com/ubuntu/\tpriority:2\n"
)
CONFIG_NAME = "99-ci-chromium-deps"


@pytest.fixture
def run_install(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    conf_dir = tmp_path / "apt.conf.d"
    conf_dir.mkdir()
    mirrors_file = tmp_path / "apt-mirrors.txt"
    monkeypatch.setenv("APT_MIRRORS_FILE", str(mirrors_file))
    monkeypatch.setenv("APT_CONF_DIR", str(conf_dir))
    monkeypatch.setenv("CHROMIUM_TEST_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")

    def stub(name, body):
        path = bin_dir / name
        path.write_text("#!/bin/bash\nset -euo pipefail\n" + dedent(body), encoding="utf-8")
        path.chmod(0o755)

    stub("pnpm", r"""
        case "$*" in
          'exec playwright install-deps --dry-run chromium')
            if [[ $CHROMIUM_TEST_INSTALLED == yes ]]; then
              echo 'All system dependencies are installed.'
            fi
            exit 0
            ;;
          'exec playwright install-deps chromium') ;;
          *) exit 99 ;;
        esac
        read -r -a results <<< "$CHROMIUM_TEST_RESULTS"
        attempt=0
        count_file=$CHROMIUM_TEST_DIR/install-count
        if [[ -f $count_file ]]; then
          read -r attempt < "$count_file"
        fi
        status=${results[attempt]}
        attempt=$((attempt + 1))
        printf '%s\n' "$attempt" > "$count_file"
        cp -- "$APT_MIRRORS_FILE" "$CHROMIUM_TEST_DIR/mirrors-$attempt"
        cp -- "$APT_CONF_DIR/99-ci-chromium-deps" "$CHROMIUM_TEST_DIR/config-$attempt"
        exit "$status"
    """)
    stub("sudo", r"""
        printf '%s\n' "$1" >> "$CHROMIUM_TEST_DIR/sudo.log"
        exec "$@"
    """)
    stub("timeout", r"""
        printf '%s %s\n' "$1" "$2" >> "$CHROMIUM_TEST_DIR/timeout.log"
        shift 2
        exec "$@"
    """)
    stub("sleep", r"""
        printf '%s\n' "$1" >> "$CHROMIUM_TEST_DIR/sleep.log"
    """)
    stub("apt-cache", "echo 'Filename: pool/main/f/fonts-freefont/fonts-freefont-ttf_1.deb'\n")
    stub("curl", r"""
        [[ ${!#} == https://archive.ubuntu.com/ubuntu/* ]]
        printf '206 524288'
    """)

    def run(*statuses, mirrors=EC2_MIRRORS, installed=False):
        mirrors_file.write_text(mirrors, encoding="utf-8")
        monkeypatch.setenv("CHROMIUM_TEST_INSTALLED", "yes" if installed else "no")
        monkeypatch.setenv("CHROMIUM_TEST_RESULTS", " ".join(map(str, statuses)))
        return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, timeout=5)

    return run


def test_dry_run_skips_apt_when_dependencies_are_installed(run_install, tmp_path):
    result = run_install(installed=True)

    assert result.returncode == 0, result.stderr
    assert EC2_MIRRORS in result.stdout
    assert "All system dependencies are installed." in result.stdout
    assert not (tmp_path / "install-count").exists()
    assert not (tmp_path / "sudo.log").exists()
    assert not list((tmp_path / "apt.conf.d").iterdir())


@pytest.mark.parametrize("archive_present", [True, False])
def test_third_attempt_succeeds_after_promoting_existing_archive(run_install, tmp_path, archive_present):
    mirrors = EC2_MIRRORS
    if not archive_present:
        mirrors = mirrors.replace(f"{ARCHIVE}\tpriority:7\n", "")
    retry_mirrors = mirrors.replace(f"{ARCHIVE}\tpriority:7", f"{ARCHIVE}\tpriority:0")

    result = run_install(124, 42, 0, mirrors=mirrors)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "install-count").read_text() == "3\n"
    assert (tmp_path / "mirrors-1").read_text() == mirrors
    assert (tmp_path / "mirrors-2").read_text() == retry_mirrors
    assert (tmp_path / "mirrors-3").read_text() == retry_mirrors
    assert (tmp_path / "apt-mirrors.txt").read_text() == mirrors
    promotion = f"using {ARCHIVE} with priority 0"
    assert result.stdout.count(promotion) == (2 if archive_present else 0)
    assert (tmp_path / "sleep.log").read_text().splitlines() == ["2", "2"]
    assert (tmp_path / "timeout.log").read_text().splitlines() == [
        "--kill-after=2s 8s",
        "--kill-after=10s 75s",
        "--kill-after=10s 75s",
        "--kill-after=10s 75s",
    ]
    assert not (tmp_path / "apt.conf.d" / CONFIG_NAME).exists()


def test_three_failures_exit_nonzero_and_remove_apt_config(run_install, tmp_path):
    retry_mirrors = EC2_MIRRORS.replace(f"{ARCHIVE}\tpriority:7", f"{ARCHIVE}\tpriority:0")

    result = run_install(124, 42, 124)

    assert result.returncode == 1, result.stderr
    assert (tmp_path / "install-count").read_text() == "3\n"
    assert (tmp_path / "mirrors-1").read_text() == EC2_MIRRORS
    assert (tmp_path / "mirrors-2").read_text() == retry_mirrors
    assert (tmp_path / "mirrors-3").read_text() == retry_mirrors
    assert (tmp_path / "apt-mirrors.txt").read_text() == EC2_MIRRORS
    assert "attempt 3/3 failed after" in result.stderr
    assert not (tmp_path / "apt.conf.d" / CONFIG_NAME).exists()


def test_first_attempt_uses_apt_config_and_keeps_mirrors(run_install, tmp_path):
    result = run_install(0)

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "install-count").read_text() == "1\n"
    assert not (tmp_path / "sleep.log").exists()
    assert (tmp_path / "mirrors-1").read_text() == EC2_MIRRORS
    assert (tmp_path / "apt-mirrors.txt").read_text() == EC2_MIRRORS
    assert (tmp_path / "config-1").read_text().splitlines() == [
        'Acquire::Retries "3";',
        'Acquire::http::Timeout "20";',
        'Acquire::https::Timeout "20";',
        'Acquire::Languages "none";',
        'DPkg::Lock::Timeout "60";',
    ]
    assert not (tmp_path / "apt.conf.d" / CONFIG_NAME).exists()


def test_azure_probe_promotes_archive_temporarily(run_install, tmp_path):
    mirrors = f"http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n{ARCHIVE}\tpriority:2\n"

    result = run_install(0, mirrors=mirrors)

    assert result.returncode == 0, result.stderr
    assert "Using the runner's responsive Ubuntu archive" in result.stdout
    assert (tmp_path / "mirrors-1").read_text() == mirrors.replace("priority:2", "priority:0")
    assert (tmp_path / "apt-mirrors.txt").read_text() == mirrors
    assert not (tmp_path / "apt.conf.d" / CONFIG_NAME).exists()
