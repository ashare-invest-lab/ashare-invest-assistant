"""Fictional Pro history behavior and request counts, with sockets blocked."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal
from unittest.mock import Mock
from urllib.parse import parse_qs

import pytest
from tests.backend.unit.test_minute_bars_history import (
    CALENDAR,
    CODE,
    FRI,
    TUE,
    WED,
    item_for,
    response_row,
)
from tests.backend.unit.test_minute_bars_history import (
    engine as engine,
)
from tests.backend.unit.test_minute_bars_history import (
    no_network as no_network,
)
from tests.backend.unit.test_minute_bars_history import (
    offline_egress as offline_egress,
)
from tests.backend.unit.test_minute_bars_today import FakeEgress

from app.ingest import egress
from app.ingest import minute_bars_history as history
from app.ingest import minute_bars_today as today
from app.ingest.daily_bars_plan import BEIJING

type Keep = Literal["oldest", "newest"]
type LtMode = Literal["ignore", "override", "after_window"]
type Slots = tuple[dt.datetime, ...]


@dataclass(frozen=True)
class StubHistoryUpstream:
    """Independent switches for hypothetical upstream behavior."""

    cap: int
    keep: Keep = "oldest"
    et_inclusive: bool = True
    lt_mode: LtMode = "ignore"
    date_only_st: str = "00:00"
    days: tuple[dt.date, ...] = (FRI, TUE, WED)

    def _start(self, value: str) -> dt.datetime:
        if len(value) == 8:
            day = dt.datetime.strptime(value, "%Y%m%d").date()
            return dt.datetime.combine(day, dt.time.fromisoformat(self.date_only_st), BEIJING)
        return self._timestamp(value)

    @staticmethod
    def _timestamp(value: str) -> dt.datetime:
        return dt.datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=BEIJING)

    def __call__(
        self, path: str, secret: str, query: str, *, decimal: bool,
    ) -> tuple[int, list[dict[str, object]]]:
        params = parse_qs(query.removeprefix("?"), strict_parsing=True)
        st = self._start(params["st"][0]) if "st" in params else None
        et = self._timestamp(params["et"][0]) if "et" in params else None
        lt = int(params["lt"][0]) if "lt" in params else None
        slots = tuple(
            dt.datetime.combine(day, first_label, BEIJING) + dt.timedelta(minutes=offset)
            for day in sorted(self.days)
            for first_label in (dt.time(9, 31), dt.time(13, 1))
            for offset in range(120)
        )
        if lt is not None and self.lt_mode == "override":
            selected = slots[-lt:]
        else:
            selected = tuple(
                ts for ts in slots if (st is None or ts >= st)
                and (et is None or ts < et or (self.et_inclusive and ts == et))
            )
            if lt is not None and self.lt_mode == "after_window":
                selected = selected[-lt:]
        start = max(0, len(selected) - self.cap) if self.keep == "newest" else 0
        return 200, [response_row(ts) for ts in selected[start:start + self.cap]]


def _plan(inputs: history.HistoryInputs, days: tuple[dt.date, ...]) -> history.HistoryPlan:
    return history.plan_history_backfill(inputs, [CODE], days, max_window_days=2, row_cap=481)


def _assert_write_and_replan(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    upstream: StubHistoryUpstream,
    inputs: history.HistoryInputs,
    days: tuple[dt.date, ...],
    expected_written: Slots,
    expected_remaining: tuple[history.Gap, ...],
) -> tuple[history.HistoryResult, str]:
    (item,) = _plan(inputs, days).items
    fake, live = offline_egress
    fake.transport.side_effect = upstream
    write = Mock(side_effect=lambda _conn, bars, **_kwargs: len(bars))
    monkeypatch.setattr(today, "_write_bars", write)

    result = history.backfill_history(item, dry_run=False, live=live, max_calls=1)

    assert result.accepted == result.written == len(expected_written)
    assert result.remaining == expected_remaining
    if expected_written:
        write.assert_called_once()
        written = tuple(bar.ts for bar in write.call_args.args[1])
        assert written == expected_written
    else:
        write.assert_not_called()
        written = ()
    written_labels = set(written)
    covered = set(inputs.existing.get(CODE, ())) | written_labels
    updated = replace(inputs, existing={**inputs.existing, CODE: covered})
    replanned = _plan(updated, days)
    replanned_slots = tuple(ts for batch in replanned.items for ts in batch.window.missing)
    assert replanned_slots == tuple(ts for ts in item.window.missing if ts not in written_labels)
    assert sum(batch.gap_count for batch in replanned.items) == len(expected_remaining)
    fake.get.assert_called_once()
    fake.transport.assert_called_once()
    return result, fake.transport.call_args.args[2]


@pytest.mark.parametrize("cap", [120, 240, 480])
@pytest.mark.parametrize("keep", ["oldest", "newest"])
@pytest.mark.parametrize("et_inclusive", [True, False], ids=["inclusive", "exclusive"])
@pytest.mark.parametrize("days", [(FRI,), (FRI, TUE)], ids=["one-day", "two-days"])
def test_stub_cap_keep_and_end_matrix(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    cap: int,
    keep: Keep,
    et_inclusive: bool,
    days: tuple[dt.date, ...],
) -> None:
    inputs = history.HistoryInputs(CALENDAR, {CODE: (None, None)}, {})
    upstream = StubHistoryUpstream(cap, keep=keep, et_inclusive=et_inclusive)
    slots = tuple(ts for day in days for ts in history.expected_slots(day))
    assert len(slots) == 240 * len(days)
    available = len(slots) - int(not et_inclusive)
    count = min(cap, available)
    first = available - count if keep == "newest" else 0
    stop = first + count
    remaining = []
    if first:
        remaining.append((slots[0], slots[first - 1]))
    if stop < len(slots):
        remaining.append((slots[stop], slots[-1]))

    result, query = _assert_write_and_replan(
        monkeypatch, offline_egress, upstream, inputs, days, slots[first:stop], tuple(remaining),
    )

    assert "lt=" not in query
    assert result.truncated is (count < len(slots))
    assert result.rejected == 0


@pytest.mark.parametrize(
    ("lt_mode", "et_inclusive", "raw_range", "remaining_ranges"),
    [
        ("ignore", True, (228, 238), ()),
        ("ignore", False, (228, 237), ((237, 237),)),
        ("override", True, (235, 240), ((228, 231), (233, 233))),
        ("override", False, (235, 240), ((228, 231), (233, 233))),
        ("after_window", True, (233, 238), ((228, 231),)),
        ("after_window", False, (232, 237), ((228, 231), (237, 237))),
    ],
)
def test_explicit_lt_cannot_write_outside_missing_window_grid(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    lt_mode: LtMode,
    et_inclusive: bool,
    raw_range: tuple[int, int],
    remaining_ranges: tuple[tuple[int, int], ...],
) -> None:
    slots = history.expected_slots(WED)
    already_local = {*slots[:228], slots[232], *slots[238:]}
    excluded = {slots[234]}
    inputs = history.HistoryInputs(
        CALENDAR, {CODE: (None, None)}, {CODE: already_local}, {CODE: excluded},
    )
    (item,) = _plan(inputs, (WED,)).items
    raw_slots = slots[slice(*raw_range)]
    unwritable = already_local | excluded
    expected_written = tuple(ts for ts in raw_slots if ts not in unwritable)
    expected_remaining = tuple((slots[first], slots[last]) for first, last in remaining_ranges)
    upstream = StubHistoryUpstream(480, et_inclusive=et_inclusive, lt_mode=lt_mode)
    # Exercise the real query builder with explicit lt for this offline transport only.
    monkeypatch.setattr(history, "history_query", partial(history.history_query, lt=5))

    result, query = _assert_write_and_replan(
        monkeypatch, offline_egress, upstream, inputs, (WED,), expected_written, expected_remaining,
    )

    assert parse_qs(query.removeprefix("?"))["lt"] == ["5"]
    assert result.truncated is bool(expected_remaining)
    assert result.rejected == len(set(raw_slots).difference(item.window.slots))


@pytest.mark.parametrize(("date_only_st", "first"), [("00:00", 0), ("10:00", 29)])
def test_date_only_start_conventions_leave_missing_labels(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    date_only_st: str,
    first: int,
) -> None:
    slots = history.expected_slots(FRI)
    inputs = history.HistoryInputs(CALENDAR, {CODE: (None, None)}, {})
    upstream = StubHistoryUpstream(480, date_only_st=date_only_st)
    monkeypatch.setattr(
        history, "history_query", lambda st, et: f"?st={st:%Y%m%d}&et={et:%Y%m%d%H%M%S}",
    )
    remaining = ((slots[0], slots[first - 1]),) if first else ()

    result, query = _assert_write_and_replan(
        monkeypatch, offline_egress, upstream, inputs, (FRI,), slots[first:], remaining,
    )

    assert parse_qs(query.removeprefix("?"))["st"] == [FRI.strftime("%Y%m%d")]
    assert result.truncated is bool(remaining)


@pytest.mark.parametrize(
    ("indices", "classification"),
    [
        ((2, 0, 1, 1, 3), "complete"),
        ((1, 2), "head_missing"),
        ((0, 1), "tail_missing"),
        ((0, 2), "interior_missing"),
        ((1,), "interior_missing"),  # Both ends are missing.
        ((3,), "empty"),  # Only an out-of-window label is returned.
    ],
)
def test_classify_truncation_and_mark_incomplete_results(
    indices: tuple[int, ...], classification: history.Truncation,
) -> None:
    slots = history.expected_slots(FRI)[:4]
    item = item_for(*slots[:3])
    returned = [slots[index] for index in indices]

    assert history.classify_truncation(item.window, (ts.astimezone(dt.UTC) for ts in returned)) == (
        classification
    )
    result = history.parse_history(CODE, item.window, [response_row(ts) for ts in returned])
    assert result.truncated is (classification != "complete")


@pytest.mark.parametrize(
    ("scenario", "gap_count", "missing_rows", "requests"),
    [
        # 1200 fits five full days per code, leaving a fourth request for days 16–19.
        ("baseline", 5, 22_800, (95, 50, 20, 5, 5)),
        ("lc1-reused", 5, 1_200, (5, 5, 5, 5, 5)),
        ("three-gaps", 3, 6, (1, 1, 1, 1, 1)),
    ],
)
def test_estimate_requests(
    scenario: str, gap_count: int, missing_rows: int, requests: tuple[int, ...],
) -> None:
    start = dt.date(2040, 1, 2)
    dates = (start + dt.timedelta(days=offset) for offset in range(28))
    calendar = {day: day.weekday() < 5 for day in dates}
    days = tuple(day for day, opened in calendar.items() if opened)
    codes = [f"68999{index}.SH" for index in range(5)]  # Fictional stock roster.
    slots_by_day = tuple(history.expected_slots(day) for day in days)
    assert len(slots_by_day) == 20
    covered = dict.fromkeys(codes, frozenset(slots_by_day[-1]))
    if scenario == "lc1-reused":
        # Model the local labels supplied by reusing .lc1 for the first 18 days.
        lc1_labels = frozenset(ts for slots in slots_by_day[:18] for ts in slots)
        covered = dict.fromkeys(codes, lc1_labels.union(slots_by_day[-1]))
    elif scenario == "three-gaps":
        covered = dict.fromkeys(codes, frozenset(ts for slots in slots_by_day for ts in slots))
        middle_day = slots_by_day[9]
        missing = set(middle_day[12:14] + middle_day[40:42] + middle_day[125:127])
        covered[codes[0]] = covered[codes[0]].difference(missing)
    inputs = history.HistoryInputs(calendar, dict.fromkeys(codes, (None, None)), covered)
    caps = (240, 480, 1200, 4560, 4800)

    estimate = history.estimate_requests(
        inputs, codes, days, max_window_days=19, row_cap_options=caps,
    )

    assert estimate == history.HistoryRequestEstimate(
        gap_count, missing_rows, dict(zip(caps, requests, strict=True)),
    )
    if scenario == "baseline":
        limited = history.estimate_requests(inputs, codes, days, max_window_days=18)
        assert limited == history.HistoryRequestEstimate(
            5, 22_800, {240: 95, 480: 50, 1200: 20, 4800: 10},
        )
    egress.mairui_get.assert_not_called()
