"""T-B236 synthetic lunch-break realtime freshness cases."""

from __future__ import annotations

import datetime as dt
from unittest.mock import Mock

import pytest

from app.marketdata import quotes_read

from tests.backend.unit.test_tb213b_realtime_read import _read, _realtime, settings_for_test

DAY = dt.date(2026, 11, 13)


def _lunch_time() -> dt.datetime:
    return dt.datetime.combine(DAY, dt.time(12), quotes_read.BEIJING)


def test_lunch_reference_is_morning_end_and_snapshot_within_threshold_is_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = _lunch_time()
    settings = settings_for_test()
    conn = Mock()
    conn.execute.return_value.scalar_one_or_none.return_value = True
    reference = quotes_read._realtime_reference(conn, now, settings)
    assert reference == dt.datetime.combine(DAY, dt.time(11, 30), quotes_read.BEIJING)

    item, _, _ = _read(
        monkeypatch, [_realtime(reference - dt.timedelta(seconds=5))],
        settings=settings, now=now, open_today=True,
    )
    assert item.data_status == "fresh"


def test_lunch_snapshot_older_than_threshold_is_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    now = _lunch_time()
    stamp = dt.datetime.combine(DAY, dt.time(11, 29), quotes_read.BEIJING)
    item, _, _ = _read(
        monkeypatch, [_realtime(stamp)], settings=settings_for_test(), now=now, open_today=True,
    )
    assert item.data_status == "stale"
