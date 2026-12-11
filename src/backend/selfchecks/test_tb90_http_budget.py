"""The approved three-list budget stays distinct from authorization and HTTP."""

# ruff: noqa: S101, ANN401
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any
from unittest.mock import Mock

import pytest

from app.config import Settings
from app.ingest import daily_lists as ingest
from app.master import daily_delivery as daily
from app.workers import jobs


class NoIO:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError("unexpected I/O boundary: " + name)


def test_dispatch_slot_allows_exactly_three_requests() -> None:
    assert len(daily.LISTS) == len(ingest.PATHS) == daily.DAILY_HTTP_LIMIT == 3
    assert daily.live_budget_issue() is None
    assert dt.time(17, 10) == daily.EARLIEST_START
    assert dt.time(17, 11, 45) == daily.LATEST_START
    assert dt.time(17, 14, 15) == daily.WIRE_DEADLINE


def test_zero_io_when_a_plan_exceeds_the_http_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daily, "LISTS", (*daily.LISTS, "over_budget"))
    io: Any = NoIO()
    now = dt.datetime(2031, 1, 2, 9, 10, tzinfo=dt.UTC)
    assert daily.live_budget_issue() == "daily_http_budget_unresolved"
    assert daily.request(io, io, now) is None
    assert daily.publish_pending(io, io) == 0
    assert ingest.tick(io, io, grant=io) == 0
    assert (
        ingest.process(io, uuid.uuid4(), io, clock=lambda: now, upstream=io, secret_loader=io)
        == "budget_contract_unresolved"
    )


def test_no_receipt_means_no_dispatch_or_direct_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    engine, publish = Mock(), Mock()
    monkeypatch.setattr(daily, "read_grant", lambda: None)
    monkeypatch.setattr(jobs, "_engine", engine)
    monkeypatch.setattr(daily, "publish_pending", publish)
    now = dt.datetime(2031, 1, 2, 9, 10, tzinfo=dt.UTC)
    monkeypatch.setattr(jobs, "_now", lambda: now)
    settings = Settings(_env_file=None, app_env="test")
    assert jobs.mairui_snapshot_task(settings, now.date().isoformat()) == 0
    engine.assert_not_called()
    publish.assert_not_called()
    assert not hasattr(ingest, "wire")
