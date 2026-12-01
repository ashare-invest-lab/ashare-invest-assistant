"""分钟缺口用例骨架（C01–C21），锁定 N1 六类数的新口径预期。

N1 命令 ``daily-bars-gaps --days X``（PR #608@921a0f9d，只读 dry-run）尚未合入
main。用例先把 ``current.totals.minute.terminal_readable`` 的六类数（bars、
expected、missing、suspended_symbol_days、special_session_symbol_days、
pending_symbol_days）、``batch_counts`` 的六个独立计数，以及重复、越界、
非交易日三个单列计数锁定。夹具假设每个股票日另配可读日线（C12 配有据停牌），
daily 缺口为 0，以隔离分钟口径。N1 合入后只需把 evaluate_case 换成“隔离子库
夹具 + 命令输出”适配器，下面的断言不用改。
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gapfill_min_support import (
    CaseSpec,
    MinuteBar,
    MinuteCoverage,
    PairSpec,
    evaluate_case,
    make_bars,
    open_weekdays,
)

CODE_A = "990001.SZ"
CODE_B = "990002.SZ"
DAY = dt.date(2026, 12, 1)


def check(
    result: MinuteCoverage,
    *,
    bars: int,
    expected: int,
    missing: int,
    pairs: int,
    suspended: int = 0,
    special: int = 0,
    pending: int = 0,
    duplicates: int = 0,
    out_of_range: int = 0,
    non_trading: int = 0,
    gaps: int = 0,
    complete: int = 0,
    partial: int = 0,
    zero: int = 0,
    exempt: int = 0,
) -> None:
    assert result.terminal_readable() == {
        "bars": bars,
        "expected": expected,
        "missing": missing,
        "suspended_symbol_days": suspended,
        "special_session_symbol_days": special,
        "pending_symbol_days": pending,
    }
    assert (result.duplicate_rows, result.out_of_range_rows, result.non_trading_rows) == (
        duplicates,
        out_of_range,
        non_trading,
    )
    assert result.gap_symbol_days == gaps
    assert result.batch_counts() == {
        "gap_count": {"daily": 0, "minute": gaps},
        "deduped_enqueued": 0,
        "requests": 0,
        "receipts": 0,
        "filled": 0,
        "terminal_readable_target_days": 0,
    }
    assert result.pair_count == pairs
    assert (
        result.complete_pairs,
        result.partial_pairs,
        result.zero_pairs,
        result.exempt_pairs,
    ) == (complete, partial, zero, exempt)


def test_c01_complete_240() -> None:
    case = CaseSpec((PairSpec(CODE_A, DAY),), make_bars(CODE_A, DAY))
    check(
        evaluate_case(case),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        complete=1,
    )


def test_c02_whole_day_zero_rows() -> None:
    case = CaseSpec((PairSpec(CODE_A, DAY),), ())
    check(
        evaluate_case(case),
        bars=0,
        expected=240,
        missing=240,
        pairs=1,
        gaps=1,
        zero=1,
    )


def test_c03_missing_first_label_0931() -> None:
    bars = make_bars(CODE_A, DAY, missing=("09:31",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=239,
        expected=240,
        missing=1,
        pairs=1,
        gaps=1,
        partial=1,
    )


def test_c04_missing_last_label_1500() -> None:
    bars = make_bars(CODE_A, DAY, missing=("15:00",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=239,
        expected=240,
        missing=1,
        pairs=1,
        gaps=1,
        partial=1,
    )


def test_c05_missing_middle_label() -> None:
    bars = make_bars(CODE_A, DAY, missing=("10:00",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=239,
        expected=240,
        missing=1,
        pairs=1,
        gaps=1,
        partial=1,
    )


def test_c06_missing_lunch_boundaries() -> None:
    bars = make_bars(CODE_A, DAY, missing=("11:30", "13:01"))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=238,
        expected=240,
        missing=2,
        pairs=1,
        gaps=1,
        partial=1,
    )


def test_c07_duplicate_label_is_not_extra_and_not_a_gap_fill() -> None:
    bars = make_bars(CODE_A, DAY, duplicate=("10:00",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        duplicates=1,
        complete=1,
    )


def test_c08_out_of_range_labels_are_not_counted() -> None:
    bars = make_bars(CODE_A, DAY, extra=("09:30", "12:59", "15:01"))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        out_of_range=3,
        complete=1,
    )


def test_c09_non_trading_day_rows_are_not_paired() -> None:
    open_day = dt.date(2026, 11, 27)
    closed_day = dt.date(2026, 11, 28)
    case = CaseSpec(
        (PairSpec(CODE_A, open_day), PairSpec(CODE_A, closed_day, is_open=False)),
        make_bars(CODE_A, open_day) + make_bars(CODE_A, closed_day),
    )
    check(
        evaluate_case(case),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        non_trading=240,
        complete=1,
    )


def test_c10_half_day_is_not_prorated() -> None:
    morning_only = tuple(bar for bar in make_bars(CODE_A, DAY) if bar.at.hour < 12)
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), morning_only)),
        bars=120,
        expected=240,
        missing=120,
        pairs=1,
        gaps=1,
        partial=1,
    )


def test_c11_no_suspension_evidence_keeps_240() -> None:
    case = CaseSpec((PairSpec(CODE_A, DAY),), ())
    check(
        evaluate_case(case),
        bars=0,
        expected=240,
        missing=240,
        pairs=1,
        gaps=1,
        zero=1,
    )


def test_c12_verified_suspension_is_exempted() -> None:
    case = CaseSpec((PairSpec(CODE_A, DAY, suspended=True),), ())
    check(
        evaluate_case(case),
        bars=0,
        expected=0,
        missing=0,
        pairs=1,
        suspended=1,
        exempt=1,
    )


def test_c13_before_listing_and_after_delisting_are_ignored() -> None:
    before = dt.date(2026, 11, 2)
    after = dt.date(2026, 11, 3)
    case = CaseSpec(
        (
            PairSpec(CODE_A, before, is_listed=False),
            PairSpec(CODE_A, after, is_listed=False),
        ),
        make_bars(CODE_A, before) + make_bars(CODE_A, after),
    )
    check(evaluate_case(case), bars=0, expected=0, missing=0, pairs=0)


def test_c14_utc_day_boundary_rows_are_out_of_range() -> None:
    previous = dt.date(2026, 11, 30)
    boundary = (
        MinuteBar(CODE_A, dt.datetime(2026, 11, 30, 15, 59, tzinfo=dt.UTC)),
        MinuteBar(CODE_A, dt.datetime(2026, 11, 30, 16, 0, tzinfo=dt.UTC)),
    )
    case = CaseSpec(
        (PairSpec(CODE_A, previous), PairSpec(CODE_A, DAY)),
        make_bars(CODE_A, DAY, timezone=dt.UTC) + boundary,
    )
    check(
        evaluate_case(case),
        bars=240,
        expected=480,
        missing=240,
        pairs=2,
        out_of_range=2,
        gaps=1,
        complete=1,
        zero=1,
    )


def test_c15_reproduces_live_shape_22800() -> None:
    codes = ("990001.SZ", "990002.SZ", "990003.SZ", "990004.SZ", "990005.SZ")
    days = open_weekdays(dt.date(2026, 11, 4), 20)
    pairs = tuple(PairSpec(code, day) for code in codes for day in days)
    bars = tuple(bar for code in codes for bar in make_bars(code, days[-1]))
    check(
        evaluate_case(CaseSpec(pairs, bars)),
        bars=1_200,
        expected=24_000,
        missing=22_800,
        pairs=100,
        gaps=95,
        complete=5,
        zero=95,
    )


def test_c16_multi_stock_multi_day_mixed() -> None:
    first = dt.date(2026, 11, 30)
    second = DAY
    pairs = (
        PairSpec(CODE_A, first),
        PairSpec(CODE_A, second),
        PairSpec(CODE_B, first),
        PairSpec(CODE_B, second),
    )
    bars = (
        make_bars(CODE_A, first)
        + make_bars(CODE_B, first, missing=("09:31",))
        + make_bars(CODE_B, second, duplicate=("10:00",), extra=("09:30", "15:01"))
    )
    check(
        evaluate_case(CaseSpec(pairs, bars)),
        bars=719,
        expected=960,
        missing=241,
        pairs=4,
        duplicates=1,
        out_of_range=2,
        gaps=2,
        complete=2,
        partial=1,
        zero=1,
    )


def test_c17_configurable_window_excludes_days_outside_x() -> None:
    days = open_weekdays(dt.date(2026, 11, 4), 4)
    pairs = tuple(PairSpec(CODE_A, day) for day in days[:3])
    bars = (
        make_bars(CODE_A, days[0])
        + make_bars(CODE_A, days[2], missing=("09:31",))
        + make_bars(CODE_A, days[3])
    )
    check(
        evaluate_case(CaseSpec(pairs, bars)),
        bars=479,
        expected=720,
        missing=241,
        pairs=3,
        gaps=2,
        complete=1,
        partial=1,
        zero=1,
    )


def test_c18_duplicate_does_not_offset_a_missing_label() -> None:
    bars = make_bars(CODE_A, DAY, missing=("09:31",), duplicate=("10:00",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=239,
        expected=240,
        missing=1,
        pairs=1,
        duplicates=1,
        gaps=1,
        partial=1,
    )


def test_c19_out_of_range_does_not_offset_a_missing_label() -> None:
    bars = make_bars(CODE_A, DAY, missing=("15:00",), extra=("15:01",))
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=239,
        expected=240,
        missing=1,
        pairs=1,
        out_of_range=1,
        gaps=1,
        partial=1,
    )


def test_c20_zero_volume_rows_count_as_present() -> None:
    bars = make_bars(CODE_A, DAY, volume=0)
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        complete=1,
    )


def test_c21_is_final_does_not_participate() -> None:
    bars = make_bars(CODE_A, DAY, is_final=False)
    check(
        evaluate_case(CaseSpec((PairSpec(CODE_A, DAY),), bars)),
        bars=240,
        expected=240,
        missing=0,
        pairs=1,
        complete=1,
    )
