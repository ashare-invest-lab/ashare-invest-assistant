"""The approved daily-list ceiling and the closed guard for incomplete budgets."""

# ruff: noqa: S101, ANN401
from __future__ import annotations

import datetime as dt
from typing import Any

from app.ingest import daily_lists as ingest
from app.master import daily_delivery as daily


class NoIO:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("unexpected I/O boundary: " + name)


def test_dispatch_one_is_not_http_one() -> None:
    assert len(daily.LISTS) == len(ingest.PATHS) == daily.DAILY_HTTP_LIMIT == 3
    assert daily.live_budget_issue(3) is None


def test_incomplete_budget_never_authorizes_a_full_batch() -> None:
    for cap in range(3):
        assert daily.live_budget_issue(cap) == "daily_list_budget_below_complete"


def test_low_level_http_remains_owned_by_shared_egress() -> None:
    assert not hasattr(ingest, "wire")
    now = dt.datetime(2031, 1, 2, 9, tzinfo=dt.UTC)
    assert daily.request(NoIO(), NoIO(), now) is None
