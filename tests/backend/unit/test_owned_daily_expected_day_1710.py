"""T-A232 §2.1 expected-day boundary with a synthetic calendar and no database."""

# ruff: noqa: S101

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from app.marketdata.owned_daily_read import _expected_day

PREVIOUS_OPEN = dt.date(2026, 11, 13)
CURRENT_OPEN = dt.date(2026, 11, 16)
CALENDAR = {
    PREVIOUS_OPEN: True,
    dt.date(2026, 11, 15): False,
    CURRENT_OPEN: True,
}


def _result(value: object) -> SimpleNamespace:
    return SimpleNamespace(scalar_one_or_none=Mock(return_value=value))


def _execute(statement: Any) -> SimpleNamespace:
    day = next(iter(statement.compile().params.values()))
    if statement.selected_columns.keys() == ["is_open"]:
        return _result(CALENDAR.get(day))
    latest_open = max(
        (open_day for open_day, is_open in CALENDAR.items() if is_open and open_day <= day),
        default=None,
    )
    return _result(latest_open)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-11-16T16:59:00+08:00", PREVIOUS_OPEN),
        ("2026-11-16T17:09:00+08:00", PREVIOUS_OPEN),
        ("2026-11-16T17:10:00+08:00", CURRENT_OPEN),
        ("2026-11-15T17:10:00+08:00", PREVIOUS_OPEN),
    ],
)
def test_expected_day_uses_final_after(now: str, expected: dt.date) -> None:
    conn = MagicMock()
    conn.execute.side_effect = _execute

    assert _expected_day(conn, dt.datetime.fromisoformat(now)) == expected
