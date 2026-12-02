# ruff: noqa: S101
"""The B90 pipeline supplies fictional quota through the normal budget guard."""

from __future__ import annotations

from pathlib import Path

from app.master import daily_delivery as daily

ROOT = Path(__file__).resolve().parents[3]


def test_tb116b_daily_http_limit_unchanged() -> None:
    assert daily.DAILY_HTTP_LIMIT == len(daily.LISTS) == 3
    assert daily.live_budget_issue(2) == "daily_list_budget_below_complete"
    assert daily.live_budget_issue(3) is None


def test_tb116b_tb90_pipeline_does_not_bypass_daily_budget() -> None:
    src = (ROOT / "src/backend/selfchecks/test_tb90_daily_pipeline.py").read_text(encoding="utf-8")
    assert "daily.DailyQuota(" in src
    assert '"live_budget_issue"' not in src
