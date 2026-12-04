"""Fixed-entry guards for the BJ raw-capture slice; no wire or database."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.cli import __main__ as cli
from app.cli import daily_bars_bj as bj_cli
from app.ingest import daily_bars


def _args(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--start", "2025-12-31", "--end", "2025-12-31", "--codes", "920000.BJ",
        "--tag", "BJ-SYNTHETIC", "--capture-only", str(tmp_path / "capture"), *extra,
    ]


def test_command_is_registered_and_bj_route_is_explicit() -> None:
    assert cli.COMMANDS["daily-bars-bj"] is bj_cli.main
    assert daily_bars.bj_history_path("920000.BJ") == "/bj/history/920000.BJ/d/n/"
    assert daily_bars.bj_history_path("920000.BJ", "b") == "/bj/history/920000.BJ/d/b/"
    assert daily_bars.history_path("600000.SH") == "/hsstock/history/600000.SH/d/n/"
    with pytest.raises(daily_bars.DailyHaltError):
        daily_bars.history_path("920000.BJ")


def test_capture_rejects_formal_apply_and_over_twenty_cap(tmp_path: Path) -> None:
    common = _args(tmp_path, "--max-calls", "20")
    assert bj_cli.main(common + ["--apply"]) == 1
    over = _args(tmp_path, "--max-calls", "21")
    assert bj_cli.main(over) == 1


def test_capture_directory_must_remain_owner_private(tmp_path: Path) -> None:
    path = tmp_path / "capture"
    assert bj_cli._private_capture_dir(path) == path.resolve()
    assert path.stat().st_mode & 0o777 == 0o700
    path.chmod(0o755)
    with pytest.raises(bj_cli.BjRefusedError):
        bj_cli._private_capture_dir(path)
