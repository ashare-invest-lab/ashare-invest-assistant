"""240 个结束时刻参考集合与合成夹具自检。"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gapfill_min_support import (
    CaseSpec,
    PairSpec,
    evaluate_case,
    expected_end_datetimes,
    expected_end_labels,
    make_bars,
    to_beijing,
)

DAY = dt.date(2026, 12, 1)


def test_reference_has_240_unique_end_labels_and_boundaries() -> None:
    labels = expected_end_labels()
    assert len(labels) == 240 == len(set(labels))
    assert labels[:1] == ("09:31",)
    assert labels[119] == "11:30"
    assert labels[120] == "13:01"
    assert labels[-1] == "15:00"
    assert "11:31" not in labels and "13:00" not in labels


def test_reference_datetimes_are_beijing_and_ordered_by_session() -> None:
    values = expected_end_datetimes(DAY)
    assert values[0].isoformat() == "2026-12-01T09:31:00+08:00"
    assert values[119].isoformat() == "2026-12-01T11:30:00+08:00"
    assert values[120].isoformat() == "2026-12-01T13:01:00+08:00"
    assert values[-1].isoformat() == "2026-12-01T15:00:00+08:00"


def test_fixture_can_make_missing_extra_and_duplicate_rows() -> None:
    assert len(make_bars("990001.SZ", DAY)) == 240
    assert len(make_bars("990001.SZ", DAY, missing=("09:31", "15:00"))) == 238
    assert len(make_bars("990001.SZ", DAY, extra=("09:30",))) == 241
    assert len(make_bars("990001.SZ", DAY, duplicate=("10:00",))) == 241


def test_utc_instant_maps_to_beijing_date_and_label() -> None:
    assert to_beijing(dt.datetime(2026, 11, 30, 15, 59, tzinfo=dt.UTC)).isoformat() == (
        "2026-11-30T23:59:00+08:00"
    )
    assert to_beijing(dt.datetime(2026, 11, 30, 16, 0, tzinfo=dt.UTC)).isoformat() == (
        "2026-12-01T00:00:00+08:00"
    )
    with pytest.raises(ValueError):
        to_beijing(dt.datetime(2026, 12, 1, 9, 31))


def test_actual_counts_distinct_legal_labels_only() -> None:
    bars = make_bars("990001.SZ", DAY, duplicate=("10:00",), extra=("15:01",))
    result = evaluate_case(CaseSpec((PairSpec("990001.SZ", DAY),), bars))
    assert result.terminal_readable() == {
        "bars": 240,
        "expected": 240,
        "missing": 0,
        "suspended_symbol_days": 0,
        "special_session_symbol_days": 0,
        "pending_symbol_days": 0,
    }
    assert (result.duplicate_rows, result.out_of_range_rows) == (1, 1)


def test_n1_batch_counts_shape_is_six_independent_counts() -> None:
    bars = make_bars("990001.SZ", DAY, missing=("09:31",))
    result = evaluate_case(CaseSpec((PairSpec("990001.SZ", DAY),), bars))
    assert result.batch_counts(daily_gap_symbol_days=0) == {
        "gap_count": {"daily": 0, "minute": 1},
        "deduped_enqueued": 0,
        "requests": 0,
        "receipts": 0,
        "filled": 0,
        "terminal_readable_target_days": 0,
    }
