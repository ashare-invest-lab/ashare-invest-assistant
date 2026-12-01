"""Fictional Pro history responses with sockets blocked."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import struct
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Engine

from app.ingest import daily_bars, daily_lists, egress, tdx_local
from app.ingest import minute_bars_history as history
from app.ingest import minute_bars_today as today
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from tests.backend.unit.test_minute_bars_today import (
    LICENCE,
    USER,
    FakeEgress,
    block_live_io,
    fake_cli_egress,
)

CODE = "689901.SH"
FRI = dt.date(2024, 6, 7)
SAT = dt.date(2024, 6, 8)
SUN = dt.date(2024, 6, 9)
HOLIDAY = dt.date(2024, 6, 10)
TUE = dt.date(2024, 6, 11)
WED = dt.date(2024, 6, 12)
NOW = dt.datetime(2024, 6, 13, 8, tzinfo=dt.UTC)
FAKE_SECRET = "FAKE-LIC-0000abcd"
CALENDAR = {FRI: True, SAT: False, SUN: False, HOLIDAY: False, TUE: True, WED: True}


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    block_live_io(monkeypatch, tmp_path)


def end(day: dt.date, hour: int, minute: int) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


def response_row(ts: dt.datetime) -> dict[str, object]:
    return {"t": ts.strftime("%Y-%m-%d %H:%M:%S"), "o": 11, "h": 12, "l": 10,
            "c": "11.50", "v": 0, "a": None}


def _inputs(
    existing: Iterable[dt.datetime] = (), *, list_date: dt.date | None = None,
    delist_date: dt.date | None = None,
) -> history.HistoryInputs:
    return history.HistoryInputs(CALENDAR, {CODE: (list_date, delist_date)}, {CODE: set(existing)})


def item_for(*missing: dt.datetime, row_cap: int = 8) -> history.HistoryItem:
    days = sorted({ts.date() for ts in missing})
    present = {ts for day in days for ts in history.expected_slots(day)}.difference(missing)
    plan = history.plan_history_backfill(
        _inputs(present), [CODE], days, max_window_days=2, row_cap=row_cap,
    )
    (item,) = plan.items
    return item


@pytest.mark.parametrize("code", ["920999.BJ", "920999.SH", "689999.SZ", "999991.SH", "689901.sh",
                                  "689901.SH/extra", "689901", "６８９９０１.SH"])
def test_history_route_rejects_invalid_and_non_sh_sz(code: str) -> None:
    with pytest.raises(ValueError, match="valid SH or SZ"):
        history.history_path(code)


def test_history_path_and_query() -> None:
    assert history.history_path(CODE) == "/hsstock/pro/history/689901.SH/1/n/"
    assert history.history_path("302999.SZ") == "/hsstock/pro/history/302999.SZ/1/n/"
    st = dt.datetime(2024, 6, 7, 1, 30, 1, tzinfo=dt.UTC)
    et = dt.datetime(2024, 6, 7, 15)
    assert history.history_query(st, et) == "?st=20240607093001&et=20240607150000"
    assert history.history_query(st, et, 7) == "?st=20240607093001&et=20240607150000&lt=7"
    with pytest.raises(ValueError, match="requires an ordered window"):
        history.history_query(et, st)
    with pytest.raises(ValueError, match="requires a positive lt"):
        history.history_query(st, et, 0)


def test_ordinary_grid_and_listing_calendar_clipping() -> None:
    grid = history.expected_slots(FRI)
    assert len(set(grid)) == 240
    assert (grid[0], grid[119], grid[120]) == (end(FRI, 9, 31), end(FRI, 11, 30), end(FRI, 13, 1))
    assert grid[-3:] == (end(FRI, 14, 58), end(FRI, 14, 59), end(FRI, 15, 0))
    assert history.session_grid(CALENDAR, TUE, WED, list(reversed(CALENDAR))) == (
        history.expected_slots(TUE)
    )
    assert history.session_grid(CALENDAR, FRI, None, [FRI, FRI, SAT, HOLIDAY]) == grid


def test_full_coverage_of_unfinalized_bars_needs_no_requests() -> None:
    visible_bars = dict.fromkeys(history.expected_slots(FRI), False)
    assert len(visible_bars) == 240
    # The pure input carries labels from the local rows, regardless of finality.
    plan = history.plan_history_backfill(
        _inputs(visible_bars), [CODE], [FRI], max_window_days=1,
    )
    assert plan.request_count == 0


def test_fictional_lc1_relabels_1300_and_preserves_share_and_yuan_units(tmp_path: Path) -> None:
    raw_path = tmp_path / "sh689901.lc1"
    slots = history.expected_slots(FRI)
    raw_path.write_bytes(b"".join(
        struct.pack(
            "<HHfffffII", tdx_local.encode_lc_date(FRI),
            780 if ts.time() == dt.time(11, 30) else ts.hour * 60 + ts.minute,
            11, 12, 10, 11.5, 23_000, 2_000, 0,
        )
        for ts in slots
    ))
    parsed = tdx_local.parse_lc_bytes(CODE, raw_path.read_bytes(), "lc1")
    assert not parsed.rejected
    assert not parsed.file_rejected
    assert tuple(bar.ts for bar in parsed.bars) == slots
    assert tuple(bar.ts for bar in parsed.bars[-3:]) == (
        end(FRI, 14, 58), end(FRI, 14, 59), end(FRI, 15, 0),
    )
    for bar in parsed.bars:
        assert bar.code == CODE
        assert bar.volume == Decimal(2_000)
        assert bar.amount == Decimal(23_000)
        assert bar.low <= bar.amount / bar.volume <= bar.high
    mairui = [today.MinuteBar(CODE, ts, {"volume": Decimal(20)}) for ts in slots]
    assert history.volume_unit_factor(mairui, parsed.bars) == 100


@pytest.mark.parametrize(
    ("reference_volumes", "expected"),
    [
        ((2_000, 3_000), 100),
        ((20, 30), 1),
        ((2_000, 30), None),
        ((20, 31), None),
        ((2_000,), None),
        ((2_000, 0), None),
    ],
    ids=["lots", "shares", "mixed", "unsupported", "one-pair", "zero-volume"],
)
def test_volume_unit_factor(reference_volumes: tuple[int, ...], expected: int | None) -> None:
    slots = history.expected_slots(FRI)[:2]
    mairui = [
        today.MinuteBar(CODE, ts, {"volume": Decimal(volume)})
        for ts, volume in zip(slots, (20, 30), strict=True)
    ]
    reference = [
        today.MinuteBar(CODE, ts.astimezone(dt.UTC), {"volume": Decimal(volume)})
        for ts, volume in zip(slots[:len(reference_volumes)], reference_volumes, strict=True)
    ]
    # A different code at the same time cannot supply a missing pair.
    reference.append(today.MinuteBar("689902.SH", slots[1], {"volume": Decimal(3_000)}))
    assert history.volume_unit_factor(mairui, reference) == expected


def test_parse_history_enforces_calendar_labels_and_request_window() -> None:
    plan = history.plan_history_backfill(
        _inputs(list_date=FRI, delist_date=WED), [CODE], list(CALENDAR),
        max_window_days=2, row_cap=480,
    )
    (item,) = plan.items
    assert (item.st, item.et, item.expected_rows) == (
        end(FRI, 9, 30) + dt.timedelta(seconds=1), end(TUE, 15, 0), 480,
    )
    valid = [
        response_row(end(FRI, 9, 31)) | {"t": "2024-06-07T01:31:00Z"},
        response_row(end(FRI, 11, 30)),
        response_row(end(FRI, 13, 1)),
        response_row(end(TUE, 14, 58)),
        response_row(end(TUE, 14, 59)),
        response_row(end(TUE, 15, 0)),
    ]
    invalid = [
        response_row(end(day, hour, minute)) for day, hour, minute in [
            (FRI, 9, 30), (FRI, 11, 31), (FRI, 12, 0), (FRI, 13, 0), (FRI, 15, 1),
            (SAT, 9, 31), (HOLIDAY, 9, 31), (FRI - dt.timedelta(days=1), 15, 0),
            (WED, 9, 31), (WED + dt.timedelta(days=1), 9, 31), (TUE, 15, 1),
        ]
    ]
    invalid += [valid[0] | {"t": "2024-06-07 09:31:01"}, None]
    parsed = history.parse_history(CODE, item.window, valid + invalid)
    assert (parsed.accepted, parsed.rejected, parsed.duplicate, parsed.conflict) == (6, 13, 0, 0)
    assert parsed.bars[0].ts == end(FRI, 9, 31)
    assert parsed.bars[-1].ts == end(TUE, 15, 0)
    assert parsed.bars[0].ohlcva["volume"] == Decimal(0)
    assert parsed.bars[0].ohlcva["amount"] is None


def test_rejects_values_and_conflicting_slots_independent_of_response_order() -> None:
    first, second, third = (end(FRI, 9, minute) for minute in (31, 32, 33))
    item = item_for(first, second, third)
    original = response_row(first)
    repeated = original | {"c": "11.5000", "t": first.astimezone(dt.UTC).isoformat()}
    contested = response_row(second)
    body = [
        original, repeated, contested, contested | {"c": 11}, contested,
        response_row(third) | {"o": 0}, response_row(third) | {"v": "NaN"},
        response_row(third) | {"a": "0.00001"}, response_row(third) | {"h": True},
    ]
    for rows in (body, list(reversed(body))):
        result = history.parse_history(CODE, item.window, rows)
        assert (result.accepted, result.rejected, result.duplicate, result.conflict) == (1, 4, 2, 1)
        assert [bar.ts for bar in result.bars] == [first]
        assert result.remaining == ((second, third),)
        assert result.truncated


def test_local_coverage_is_not_rewritten_inside_batch() -> None:
    first, existing, last = (end(FRI, 9, m) for m in (31, 32, 33))
    item = item_for(first, last)
    assert (item.expected_rows, item.gap_count) == (2, 2)
    parsed = history.parse_history(CODE, item.window, [
        response_row(existing), response_row(last), response_row(first),
    ])
    assert [bar.ts for bar in parsed.bars] == [first, last]
    assert not parsed.remaining
    assert not parsed.truncated


def test_five_symbols_plan_caps_and_deduplicates_requests() -> None:
    codes = [f"60099{suffix}.SH" for suffix in range(5, 10)]
    grid = history.session_grid(CALENDAR, None, None, [FRI, SAT, HOLIDAY, TUE, WED])
    last_friday, first_tuesday = end(FRI, 15, 0), end(TUE, 9, 31)
    two_across_closed_days = {last_friday, first_tuesday}
    first_five = set(grid[:5])
    covered = set(grid)
    inputs = history.HistoryInputs(
        CALENDAR, dict.fromkeys(codes, (None, None)), dict(zip(codes, [
            covered - two_across_closed_days, covered - first_five, covered - set(grid[-4:]),
            covered, covered - {end(WED, 15, 0)},
        ], strict=True)),
    )
    seen: set[history.RequestKey] = set()
    plan = history.plan_history_backfill(
        inputs, [*codes, codes[0]], list(CALENDAR), max_window_days=2, row_cap=2,
        planned_or_inflight=seen,
    )
    assert plan.request_count == len(seen) == 8
    assert all(item.st.date() == item.et.date() for item in plan.items)
    assert sum(item.expected_rows for item in plan.items) == 12
    assert all(item.expected_rows <= 2 for item in plan.items)
    second = history.plan_history_backfill(
        inputs, codes, list(CALENDAR), max_window_days=2, row_cap=2, planned_or_inflight=seen,
    )
    assert second.request_count == 0
    for max_days, expected in [(2, 1), (1, 2)]:
        across = history.plan_history_backfill(
            inputs, [codes[0]], list(CALENDAR), max_window_days=max_days, row_cap=241,
        )
        assert across.request_count == expected
    (cross_day,) = history.plan_history_backfill(
        inputs, [codes[0]], list(CALENDAR), max_window_days=2, row_cap=241,
    ).items
    assert (cross_day.code, cross_day.expected_rows, cross_day.gap_count) == (codes[0], 2, 1)
    assert cross_day.st.date() == FRI
    assert cross_day.et == end(TUE, 15, 0)
    full = history.HistoryInputs(CALENDAR, inputs.listings, dict.fromkeys(codes, covered))
    assert history.plan_history_backfill(
        full, codes, list(CALENDAR), max_window_days=2, row_cap=2,
    ).request_count == 0
    egress.mairui_get.assert_not_called()


def test_batch_never_spans_an_open_day_outside_requested_days() -> None:
    plan = history.plan_history_backfill(
        _inputs(), [CODE], [FRI, WED], max_window_days=3, row_cap=720,
    )
    assert plan.request_count == 2
    assert [(item.st.date(), item.et.date()) for item in plan.items] == [(FRI, FRI), (WED, WED)]


def test_unknown_calendar_day_breaks_the_request_span() -> None:
    calendar = {day: opened for day, opened in CALENDAR.items() if day != HOLIDAY}
    inputs = history.HistoryInputs(calendar, {CODE: (None, None)}, {})
    plan = history.plan_history_backfill(
        inputs, [CODE], [FRI, TUE], max_window_days=2, row_cap=480,
    )
    assert [(item.st.date(), item.et.date()) for item in plan.items] == [(FRI, FRI), (TUE, TUE)]


def test_evidenced_exclusions_are_respected() -> None:
    first, excluded, last = (end(FRI, 9, m) for m in (31, 32, 33))
    covered = set(history.expected_slots(FRI)) - {first, excluded, last}
    inputs = history.HistoryInputs(CALENDAR, {CODE: (None, None)}, {CODE: covered},
                                   excluded_slots={CODE: {excluded}})
    (item,) = history.plan_history_backfill(
        inputs, [CODE], [FRI], max_window_days=1, row_cap=3,
    ).items
    assert (item.expected_rows, item.gap_count) == (2, 1)
    result = history.parse_history(CODE, item.window, [
        response_row(ts) for ts in (first, excluded, last)
    ])
    assert (result.accepted, result.rejected, result.remaining) == (2, 1, ())


@pytest.fixture
def engine() -> MagicMock:
    engine = MagicMock(spec=Engine)
    result = engine.connect.return_value.__enter__.return_value.execute.return_value
    result.first.return_value = None
    return engine


def fake_history_egress(
    monkeypatch: pytest.MonkeyPatch, engine: Engine,
) -> tuple[FakeEgress, today.TodayEgress]:
    fake = fake_cli_egress(monkeypatch, engine)
    fake.credential.return_value = FAKE_SECRET
    fake.clock.return_value = NOW
    fake.core.return_value.cfg.quota_resume_at = "00:00"
    live = today.TodayEgress(engine, fake.core.return_value, fake.lease.return_value.enter_result,
                            USER, LICENCE, fake.clock)
    return fake, live


@pytest.fixture
def offline_egress(
    monkeypatch: pytest.MonkeyPatch, engine: MagicMock,
) -> tuple[FakeEgress, today.TodayEgress]:
    monkeypatch.setattr(today.vendor, "licence_available", Mock(return_value=True))
    return fake_history_egress(monkeypatch, engine)


@pytest.mark.parametrize("empty", [False, True], ids=["reached-cap", "empty"])
def test_truncation_writes_only_confirmed_rows_without_another_send(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    empty: bool,
) -> None:
    first, middle, last = (end(FRI, 9, minute) for minute in (31, 32, 33))
    item = item_for(first, middle, last, row_cap=3)
    fake, live = offline_egress
    body = [] if empty else [response_row(first), response_row(middle), response_row(first)]
    fake.transport.return_value = (200, body)
    write = Mock(return_value=2)
    monkeypatch.setattr(today, "_write_bars", write)
    result = history.backfill_history(item, dry_run=False, live=live, max_calls=1)
    assert result.truncated
    assert result.remaining == (((first if empty else last), last),)
    assert result.written == result.accepted == (0 if empty else 2)
    if empty:
        write.assert_not_called()
    else:
        assert [bar.ts for bar in write.call_args.args[1]] == [first, middle]
        assert write.call_args.kwargs == {"licence_id": LICENCE, "fetched_at": NOW}
    fake.get.assert_called_once()
    assert fake.get.call_args.kwargs["priority"] is Priority.P2
    assert FAKE_SECRET not in fake.get.call_args.kwargs["path"]
    fake.transport.assert_called_once_with(
        "/hsstock/pro/history/689901.SH/1/n/", FAKE_SECRET,
        "?st=20240607093001&et=20240607093300", decimal=True,
    )


def test_both_tails_and_interior_gaps_stay_missing() -> None:
    first, second, third, fourth, last = (end(FRI, 9, m) for m in (31, 32, 33, 34, 35))
    item = item_for(first, second, third, fourth, last)
    result = history.backfill_history(item, body=[response_row(fourth), response_row(second)])
    assert result.truncated
    assert [bar.ts for bar in result.bars] == [second, fourth]
    assert result.remaining == ((first, first), (third, third), (last, last))
    assert result.written == 0
    egress.mairui_get.assert_not_called()


def test_exact_row_cap_without_missing_still_signals_uncertainty() -> None:
    first, last = end(FRI, 9, 31), end(FRI, 9, 32)
    item = item_for(first, last, row_cap=2)
    result = history.backfill_history(item, body=[response_row(first), response_row(last)])
    assert result.truncated
    assert result.accepted == 2
    assert not result.remaining


@pytest.mark.parametrize(("status", "body", "signal", "reason"), [
    (200, {"error_code": 103}, Signal.IP_LIMITED, "ip_limited"),
    (429, None, Signal.IP_LIMITED, "ip_limited"),
    (503, "请求过于频繁", Signal.RATE_LIMITED, "rate_limited"),
    (403, {"message": "unauthorized"}, Signal.NOT_ENTITLED, "not_entitled"),
    (200, {"code": 102}, Signal.INVALID, "invalid"),
    (200, {"code": 101}, Signal.QUOTA, "quota"),
    (500, {"message": "fictional failure"}, Signal.SERVER_ERROR, "server_error"),
    (None, None, Signal.NETWORK, "transport_or_response_failed_no_retry"),
    (302, [], Signal.OK, "unexpected HTTP status.*302"),
])
def test_egress_classification_and_single_attempt(
    monkeypatch: pytest.MonkeyPatch, offline_egress: tuple[FakeEgress, today.TodayEgress],
    status: int | None, body: object, signal: Signal, reason: str,
) -> None:
    fake, live = offline_egress
    if status is None:
        fake.transport.side_effect = TimeoutError(f"licence={FAKE_SECRET}")
    else:
        fake.transport.return_value = (status, body)
    persist = Mock()
    monkeypatch.setattr(egress, "_persist_licence_status", persist)
    write = Mock(side_effect=AssertionError("failed responses cannot write"))
    monkeypatch.setattr(today, "_write_bars", write)
    with pytest.raises(daily_lists.DailyHaltError, match=reason) as raised:
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, max_calls=1)
    assert FAKE_SECRET not in str(raised.value)
    fake.get.assert_called_once()
    fake.transport.assert_called_once()
    assert fake.core.return_value.complete.call_args.args[1] is signal
    assert persist.call_count == int(signal is Signal.INVALID)
    halt_files = (daily_lists.STOP, daily_lists.HALT, daily_bars.ROUTINE_HALT)
    assert not any(gate.exists() for gate in halt_files)
    write.assert_not_called()


@pytest.mark.parametrize("gate", ["stop", "halt", "routine", "db", "licence", "late-routine"])
def test_gates_block_before_transport(
    monkeypatch: pytest.MonkeyPatch,
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    gate: str,
) -> None:
    fake, live = offline_egress
    reason = "halt_present"
    files = {"stop": daily_lists.STOP, "halt": daily_lists.HALT, "routine": daily_bars.ROUTINE_HALT}
    if gate in files:
        files[gate].touch()
    elif gate == "db":
        monkeypatch.setattr(today.daily_delivery, "upstream_halted", lambda _: True)
    elif gate == "licence":
        monkeypatch.setattr(today.vendor, "licence_available", lambda *_: False)
        reason = "licence_unavailable"
    else:
        fake.admit.side_effect = lambda **_: daily_bars.ROUTINE_HALT.touch()
    with pytest.raises(egress.EgressDenied, match=reason):
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, max_calls=1)
    assert fake.credential.call_count == fake.get.call_count == int(gate == "late-routine")
    fake.transport.assert_not_called()


@pytest.mark.parametrize("budget", [None, 0, 2, True])
def test_live_requires_explicit_budget(
    offline_egress: tuple[FakeEgress, today.TodayEgress], budget: int | None,
) -> None:
    fake, live = offline_egress
    kwargs = {} if budget is None else {"max_calls": budget}
    with pytest.raises(daily_lists.DailyHaltError, match="explicit max_calls of 1"):
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, **kwargs)
    fake.credential.assert_not_called()
    fake.transport.assert_not_called()


@pytest.mark.parametrize("alias", [
    "certificate", "account", "password", "token", "licence", "证书", "账号", "api-key",
    "access_key", "authorization", "PRIVATE_KEY", "credential", "license", "cert", "secret",
])
@pytest.mark.parametrize("member", ['"{}":"something"', "{}=something", "{}: something"])
def test_sensitive_echo_redacts_aliases(alias: str, member: str) -> None:
    assert history._sensitive_echo(member.format(alias), FAKE_SECRET) == "[REDACTED]"


@pytest.mark.parametrize(
    "alias", ["certificate", "account", "password", "token", "licence", "证书"],
)
@pytest.mark.parametrize("mode", ["all", "first", "x", "U", "double", "fourfold"])
def test_sensitive_echo_redacts_escaped_aliases(alias: str, mode: str) -> None:
    if mode == "x":
        escaped = "".join(f"\\{'x' if ord(c) <= 255 else 'u'}{ord(c):0{2 if ord(c) <= 255 else 4}x}"
                          for c in alias)
    elif mode == "U":
        escaped = "".join(f"\\U{ord(c):08X}" for c in alias)
    elif mode == "first":
        escaped = f"\\u{ord(alias[0]):04x}" + alias[1:]
    else:
        prefix = "\\" * {"all": 1, "double": 2, "fourfold": 4}[mode] + "u"
        escaped = "".join(f"{prefix}{ord(c):04x}" for c in alias)
    assert history._sensitive_echo(f"{escaped}=something", FAKE_SECRET) == "[REDACTED]"
    assert history._sensitive_echo(f'"{escaped}": "something"', FAKE_SECRET) == "[REDACTED]"


def test_redacts_known_values_and_preserves_ordinary_diagnostics() -> None:
    for payload, secret in [
        (FAKE_SECRET.lower(), FAKE_SECRET),
        ("some fake%2bvalue", "FAKE+VALUE"),
        (r'prefix "\uD83D\uDE00" suffix', "😀"),
        ("embedded\x00NUL", ""),
    ]:
        assert history._sensitive_echo(payload, secret) == "[REDACTED]"
    for payload in ("午休前已返回三根", r'C:\new\market\bars.json', "普通响应"):
        assert history._sensitive_echo(payload, FAKE_SECRET) == payload


def test_malformed_body_reports_only_a_fixed_message() -> None:
    item = item_for(end(FRI, 9, 31))
    with pytest.raises(ValueError, match=r"^minute-bars history response must be a list$"):
        history.backfill_history(item, body=f"licence={FAKE_SECRET}")


def test_live_transport_error_redacts_echo_and_suppresses_cause(
    offline_egress: tuple[FakeEgress, today.TodayEgress],
) -> None:
    fake, live = offline_egress
    fake.transport.side_effect = daily_lists.DailyHaltError(f"certificate={FAKE_SECRET}")
    with pytest.raises(daily_lists.DailyHaltError, match=r"^\[REDACTED\]$") as raised:
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, max_calls=1)
    assert str(raised.value) == "[REDACTED]"
    assert raised.value.__suppress_context__
    fake.transport.assert_called_once()


def test_live_oserror_preserves_wire_error_without_retry(
    offline_egress: tuple[FakeEgress, today.TodayEgress],
) -> None:
    fake, live = offline_egress
    fake.transport.side_effect = OSError("fictional send failure")
    with pytest.raises(egress.WireNetworkError, match=r"^transport_or_response_failed_no_retry$"):
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, max_calls=1)
    fake.transport.assert_called_once()


@pytest.mark.parametrize(
    ("error_type", "reason"),
    [
        (egress.WireNetworkError, "uncertain_network_result"),
        (daily_lists.DailyHaltError, "backoff_persist_failed"),
    ],
)
def test_live_egress_error_is_reraised_unchanged(
    offline_egress: tuple[FakeEgress, today.TodayEgress],
    error_type: type[daily_lists.DailyHaltError],
    reason: str,
) -> None:
    fake, live = offline_egress
    error = error_type(reason)
    fake.transport.side_effect = error
    with pytest.raises(error_type, match=f"^{reason}$") as raised:
        history.backfill_history(item_for(end(FRI, 9, 31)), dry_run=False, live=live, max_calls=1)
    assert raised.value is error
    fake.transport.assert_called_once()
