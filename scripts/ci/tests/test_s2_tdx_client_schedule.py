"""Offline checks for the s2 TDX receipt schedule wrapper; synthetic state only."""

import subprocess
from pathlib import Path


def test_s2_tdx_client_schedule_bash() -> None:
    script = Path(__file__).with_suffix(".sh")
    result = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "s2 tdx client schedule selftest: 11 passed" in result.stdout
