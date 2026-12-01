"""测试侧参考集合、合成夹具与 N1 六类数骨架；不调用生产代码。

N1 命令 ``daily-bars-gaps --days X``（PR #608@921a0f9d）的分钟汇总落在
``current.totals.minute.terminal_readable``，六类数为 bars、expected、missing、
suspended_symbol_days、special_session_symbol_days、pending_symbol_days；
顶层 ``batch_counts`` 另有 gap_count、deduped_enqueued、requests、receipts、
filled、terminal_readable_target_days 六个独立计数。夹具假设每个计数的股票日
另配可读日线（C12 配有据停牌），以隔离分钟口径，因此 batch_counts 的 daily 缺口
为 0、dry-run 的入队/请求/回执/补入均为 0、终端可读目标为 0。本文件先按这些字段
锁定期望；N1 合入后把 evaluate_case 换成“隔离子库夹具 + 命令输出”适配器即可，
断言不变。重复、越界、非交易日是夹具侧单列计数，N1 当前输出没有这三个字段。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

BEIJING = dt.timezone(dt.timedelta(hours=8))


def expected_end_labels() -> tuple[str, ...]:
    morning = [f"{h:02d}:{m:02d}" for h in (9, 10) for m in range(60) if (h, m) >= (9, 31)]
    morning += ["11:00", "11:01", "11:02", "11:03", "11:04", "11:05", "11:06", "11:07", "11:08", "11:09",
                "11:10", "11:11", "11:12", "11:13", "11:14", "11:15", "11:16", "11:17", "11:18", "11:19",
                "11:20", "11:21", "11:22", "11:23", "11:24", "11:25", "11:26", "11:27", "11:28", "11:29", "11:30"]
    afternoon = [f"{h:02d}:{m:02d}" for h in (13, 14) for m in range(60) if (h, m) >= (13, 1)]
    afternoon += ["15:00"]
    labels = tuple(morning + afternoon)
    if len(labels) != 240 or len(set(labels)) != 240:
        raise AssertionError("expected 240 unique end labels")
    return labels


LEGAL_END_LABELS = frozenset(expected_end_labels())


def expected_end_datetimes(day: dt.date) -> tuple[dt.datetime, ...]:
    return tuple(
        dt.datetime.combine(day, dt.time.fromisoformat(label), BEIJING)
        for label in expected_end_labels()
    )


def open_weekdays(start: dt.date, count: int) -> tuple[dt.date, ...]:
    days: list[dt.date] = []
    day = start
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += dt.timedelta(days=1)
    return tuple(days)


def to_beijing(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        raise ValueError("timestamp must carry a timezone")
    return value.astimezone(BEIJING)


@dataclass(frozen=True)
class MinuteBar:
    code: str
    at: dt.datetime
    volume: int = 1
    is_final: bool = False


@dataclass(frozen=True)
class PairSpec:
    code: str
    day: dt.date
    is_open: bool = True
    is_listed: bool = True
    suspended: bool = False


@dataclass(frozen=True)
class CaseSpec:
    pairs: tuple[PairSpec, ...]
    bars: tuple[MinuteBar, ...]


@dataclass(frozen=True)
class MinuteCoverage:
    bars: int
    expected: int
    missing: int
    suspended_symbol_days: int
    special_session_symbol_days: int
    pending_symbol_days: int
    duplicate_rows: int
    out_of_range_rows: int
    non_trading_rows: int
    gap_symbol_days: int
    complete_pairs: int
    partial_pairs: int
    zero_pairs: int
    exempt_pairs: int
    pair_count: int

    def terminal_readable(self) -> dict[str, int]:
        return {
            "bars": self.bars,
            "expected": self.expected,
            "missing": self.missing,
            "suspended_symbol_days": self.suspended_symbol_days,
            "special_session_symbol_days": self.special_session_symbol_days,
            "pending_symbol_days": self.pending_symbol_days,
        }

    def batch_counts(self) -> dict[str, object]:
        return {
            "gap_count": {"daily": 0, "minute": self.gap_symbol_days},
            "deduped_enqueued": 0,
            "requests": 0,
            "receipts": 0,
            "filled": 0,
            "terminal_readable_target_days": 0,
        }


def make_bars(
    code: str,
    day: dt.date,
    *,
    missing: tuple[str, ...] = (),
    duplicate: tuple[str, ...] = (),
    extra: tuple[str, ...] = (),
    volume: int = 1,
    is_final: bool = False,
    timezone: dt.tzinfo = BEIJING,
) -> tuple[MinuteBar, ...]:
    missing_set = set(missing)
    labels = [label for label in expected_end_labels() if label not in missing_set]
    labels.extend(duplicate)
    labels.extend(extra)
    return tuple(
        MinuteBar(
            code=code,
            at=dt.datetime.combine(
                day, dt.time.fromisoformat(label), BEIJING
            ).astimezone(timezone),
            volume=volume,
            is_final=is_final,
        )
        for label in labels
    )


def evaluate_case(case: CaseSpec) -> MinuteCoverage:
    pairs = {(pair.code, pair.day): pair for pair in case.pairs}
    labels_by_pair: dict[tuple[str, dt.date], list[str]] = {
        key: [] for key, pair in pairs.items() if pair.is_open and pair.is_listed
    }
    non_trading_rows = 0
    for bar in case.bars:
        stamp = to_beijing(bar.at)
        key = (bar.code, stamp.date())
        pair = pairs.get(key)
        if pair is None or not pair.is_listed:
            continue
        if not pair.is_open:
            non_trading_rows += 1
            continue
        labels_by_pair[key].append(stamp.strftime("%H:%M"))

    pair_count = bars = expected = missing = suspended = special = pending = 0
    duplicate_rows = out_of_range = gap_symbol_days = 0
    complete = partial = zero = exempt = 0
    for key, pair in pairs.items():
        if not pair.is_open or not pair.is_listed:
            continue
        pair_count += 1
        if pair.suspended:
            suspended += 1
            exempt += 1
            continue
        labels = labels_by_pair[key]
        legal = [label for label in labels if label in LEGAL_END_LABELS]
        actual = len(set(legal))
        duplicate_rows += len(legal) - actual
        out_of_range += len(labels) - len(legal)
        bars += actual
        expected += len(LEGAL_END_LABELS)
        missing += len(LEGAL_END_LABELS) - actual
        if actual < len(LEGAL_END_LABELS):
            gap_symbol_days += 1
            if actual == 0:
                zero += 1
            else:
                partial += 1
        else:
            complete += 1

    return MinuteCoverage(
        bars=bars,
        expected=expected,
        missing=missing,
        suspended_symbol_days=suspended,
        special_session_symbol_days=special,
        pending_symbol_days=pending,
        duplicate_rows=duplicate_rows,
        out_of_range_rows=out_of_range,
        non_trading_rows=non_trading_rows,
        gap_symbol_days=gap_symbol_days,
        complete_pairs=complete,
        partial_pairs=partial,
        zero_pairs=zero,
        exempt_pairs=exempt,
        pair_count=pair_count,
    )
