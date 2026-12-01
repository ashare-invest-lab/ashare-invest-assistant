"""Synthetic M5/M6 requests and point-in-time observation parsing."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from app.ingest.security_status import StatusRequest, parse_status

CODE = "999991.SH"
PAST = dt.date(2016, 1, 4)
TODAY = dt.date(2026, 11, 30)
SEEN = dt.datetime(2026, 11, 29, 18, tzinfo=dt.UTC)


def test_current_status_uses_beijing_observation_day():
    request = StatusRequest(CODE, "mairui")
    assert request.path == f"/hsstock/instrument/{CODE}"
    assert request.query == ""
    (row,) = parse_status(
        request,
        {"od": "20100105", "up": "14.82", "dp": "10.10", "is": 1},
        first_seen_at=SEEN,
    )
    assert row.trade_date == TODAY
    assert row.first_seen_at == SEEN
    assert row.limit_up == Decimal("14.82")
    assert row.limit_down == Decimal("10.10")
    assert row.list_date == dt.date(2010, 1, 5)


def test_full_history_accepts_authorized_rows_earlier_than_strategy_start():
    request = StatusRequest(CODE, "mairui_stopprice")
    assert request.path == f"/hsstock/stopprice/history/{CODE}"
    assert request.query == ""
    (row,) = parse_status(
        request,
        [{"t": PAST.isoformat(), "h": "2.15", "l": "1.90"}],
        first_seen_at=SEEN,
    )
    assert row.trade_date == PAST
    assert row.first_seen_at == SEEN
    assert row.limit_up == Decimal("2.15")
    assert row.list_date is None


def test_bounded_rolling_run_and_duplicate_rows():
    request = StatusRequest(CODE, "mairui_stopprice", PAST, TODAY)
    assert request.query == "?st=20160104&et=20261130"
    row = {"t": PAST.isoformat(), "h": "2.15", "l": "1.90"}
    assert len(parse_status(request, [row, row], first_seen_at=SEEN)) == 1
    with pytest.raises(ValueError, match="conflicting"):
        parse_status(request, [row, row | {"h": "2.16"}], first_seen_at=SEEN)


@pytest.mark.parametrize("value", [True, -1, "NaN", "Infinity", "invalid"])
def test_malformed_limit_values_are_rejected(value):
    request = StatusRequest(CODE, "mairui_stopprice")
    with pytest.raises(ValueError, match="limit price"):
        parse_status(
            request,
            [{"t": PAST.isoformat(), "h": value, "l": None}],
            first_seen_at=SEEN,
        )


def test_history_does_not_accept_future_or_outside_window_rows():
    request = StatusRequest(CODE, "mairui_stopprice", PAST, TODAY)
    for day in (TODAY + dt.timedelta(days=1), PAST - dt.timedelta(days=1)):
        with pytest.raises(ValueError, match="outside request"):
            parse_status(
                request,
                [{"t": day.isoformat(), "h": "2.15", "l": "1.90"}],
                first_seen_at=SEEN,
            )


def test_m5_refuses_a_historical_request():
    with pytest.raises(ValueError, match="valid date range"):
        StatusRequest(CODE, "mairui", PAST, TODAY)
