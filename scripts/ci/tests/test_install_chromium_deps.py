"""离线验证 Chromium 系统依赖安装的重试与清理。"""

import shutil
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
    lock_file = tmp_path / "apt.lock"
    lock_file.touch()
    proc_dir = tmp_path / "proc"
    proc_dir.mkdir()
    monkeypatch.setenv("APT_MIRRORS_FILE", str(mirrors_file))
    monkeypatch.setenv("APT_CONF_DIR", str(conf_dir))
    monkeypatch.setenv("APT_LOCK_FILES", f"{lock_file} {tmp_path / 'absent.lock'}")
    monkeypatch.setenv("PROC_DIR", str(proc_dir))
    monkeypatch.setenv("CHROMIUM_TEST_DIR", str(tmp_path))

    # Keep both the tools and the mock process and lock state isolated from the host.
    for command in ("bash", "python3", "cat", "mktemp", "rm", "tee", "grep", "awk", "cp", "mkdir"):
        (bin_dir / command).symlink_to(shutil.which(command))
    monkeypatch.setenv("PATH", str(bin_dir))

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
        if (( attempt == 1 )) && [[ -n $CHROMIUM_TEST_LOCK_COMM ]]; then
          parent=$PPID
          if [[ $CHROMIUM_TEST_LOCK_OWNED == no ]]; then
            parent=1
          fi
          mkdir "$PROC_DIR/4242"
          printf '%s\n' "$CHROMIUM_TEST_LOCK_COMM" > "$PROC_DIR/4242/comm"
          {
            printf '4242 (%s) S %s' "$CHROMIUM_TEST_LOCK_COMM" "$parent"
            printf ' 0%.0s' {5..21}
            printf ' 123\n'  # Start time is stat field 22.
          } > "$PROC_DIR/4242/stat"
          : > "$CHROMIUM_TEST_DIR/lock-held"
        elif [[ -f $CHROMIUM_TEST_DIR/lock-held ]]; then
          exit 100
        fi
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
    stub("kill", r"""
        [[ $2 == 4242 ]]
        printf '%s %s\n' "$1" "$2" >> "$CHROMIUM_TEST_DIR/kill.log"
        if [[ $1 == "-$CHROMIUM_TEST_RELEASE_ON" ]]; then
          rm -- "$CHROMIUM_TEST_DIR/lock-held" "$PROC_DIR/$2/stat" "$PROC_DIR/$2/comm"
        fi
    """)
    stub("apt-cache", "echo 'Filename: pool/main/f/fonts-freefont/fonts-freefont-ttf_1.deb'\n")
    stub("curl", r"""
        [[ ${!#} == https://archive.ubuntu.com/ubuntu/* ]]
        printf '206 524288'
    """)

    def run(
        *statuses, mirrors=EC2_MIRRORS, installed=False, lock_comm="", owned=True,
        release_on="TERM", has_fuser=True,
    ):
        if has_fuser:
            stub("fuser", r"""
                printf '%s\n' "$1" >> "$CHROMIUM_TEST_DIR/fuser.log"
                [[ $1 == "$CHROMIUM_TEST_DIR/apt.lock" && -f $CHROMIUM_TEST_DIR/lock-held ]]
                printf '  4242'
            """)
        mirrors_file.write_text(mirrors, encoding="utf-8")
        monkeypatch.setenv("CHROMIUM_TEST_INSTALLED", "yes" if installed else "no")
        monkeypatch.setenv("CHROMIUM_TEST_RESULTS", " ".join(map(str, statuses)))
        monkeypatch.setenv("CHROMIUM_TEST_LOCK_COMM", lock_comm)
        monkeypatch.setenv("CHROMIUM_TEST_LOCK_OWNED", "yes" if owned else "no")
        monkeypatch.setenv("CHROMIUM_TEST_RELEASE_ON", release_on)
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


@pytest.mark.parametrize("release_on", ["TERM", "KILL"])
def test_retry_cleans_up_owned_apt_lock_holder(run_install, tmp_path, release_on):
    result = run_install(124, 0, 0, lock_comm="apt-get", release_on=release_on)

    assert result.returncode == 0, result.stderr
    assert "attempt 2/3 succeeded" in result.stdout
    assert "Cleaned up apt lock holders: TERM 4242/apt-get" in result.stderr
    assert not (tmp_path / "lock-held").exists()
    assert set((tmp_path / "fuser.log").read_text().splitlines()) == {str(tmp_path / "apt.lock")}
    signals = ["-TERM 4242"]
    if release_on == "KILL":
        signals.append("-KILL 4242")
        assert "KILL 4242/apt-get" in result.stderr
        assert (tmp_path / "sleep.log").read_text().splitlines() == ["1"] * 5
    assert (tmp_path / "kill.log").read_text().splitlines() == signals


@pytest.mark.parametrize(("comm", "owned"), [("unattended-upgr", True), ("apt-get", False)])
def test_retry_waits_at_most_20_seconds_for_lock_it_cannot_clear(run_install, tmp_path, comm, owned):
    result = run_install(124, 0, 0, lock_comm=comm, owned=owned)

    assert result.returncode == 1, result.stderr
    assert (tmp_path / "install-count").read_text() == "3\n"
    assert (tmp_path / "lock-held").is_file()
    assert not (tmp_path / "kill.log").exists()
    assert (tmp_path / "sleep.log").read_text().splitlines() == ["1"] * 40
    assert result.stderr.count("Apt locks still held after 20 seconds") == 2


def test_retry_continues_when_fuser_is_unavailable(run_install, tmp_path):
    result = run_install(124, 0, has_fuser=False)

    assert result.returncode == 0, result.stderr
    assert "Skipping apt lock cleanup because fuser is unavailable" in result.stderr
    assert "attempt 2/3 succeeded" in result.stdout
    assert not (tmp_path / "kill.log").exists()
