"""B1r realtime-first reads use synthetic owner-scoped snapshot rows."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.marketdata import quotes_read
from app.schemas.enums import DataStatus, SecurityType

from tests.backend.unit.test_tb213b_realtime_read import settings_for_test

OWNER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
LICENCE = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1")
CODE = "990000.SH"
NOW = dt.datetime(2030, 6, 11, 2, 1, tzinfo=dt.UTC)
BEIJING = dt.timezone(dt.timedelta(hours=8))


@pytest.fixture
def fixed_quote_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(
        quotes_read,
        "dt",
        SimpleNamespace(
            datetime=Clock, date=dt.date, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC
        ),
    )


class _IdentityConnection:
    def execute(self, _statement: object) -> SimpleNamespace:
        return SimpleNamespace(
            all=lambda: [
                SimpleNamespace(code=CODE, name="Synthetic 990000", type=SecurityType.STOCK)
            ]
        )


def _snapshot(*, ts: dt.datetime, fetched_at: dt.datetime) -> SimpleNamespace:
    return SimpleNamespace(
        code=CODE,
        batch_id=uuid.UUID("cccccccc-cccc-cccc-cccc-ccccccccccc1"),
        revision=0,
        ts=ts,
        fetched_at=fetched_at,
        price=Decimal("12.34"),
        pct_change=Decimal("1.25"),
        volume=Decimal(100),
        amount=Decimal(1234),
    )


def _daily() -> SimpleNamespace:
    return SimpleNamespace(
        code=CODE,
        close=Decimal("11.00"),
        pre_close=Decimal("10.00"),
        trade_date=dt.date(2030, 6, 10),
        fetched_at=dt.datetime(2030, 6, 10, 9, 10, tzinfo=dt.UTC),
        volume=Decimal(80),
        amount=Decimal(880),
    )


def _patch_owner_licence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.marketdata.daily_snapshot.active_licence_id",
        lambda *_args: LICENCE,
    )


@pytest.mark.usefixtures("fixed_quote_clock")
def test_fresh_realtime_snapshot_is_preferred(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot(
        ts=NOW - dt.timedelta(seconds=2), fetched_at=NOW - dt.timedelta(seconds=1)
    )
    _patch_owner_licence(monkeypatch)
    monkeypatch.setattr(
        quotes_read,
        "_realtime_snapshots",
        lambda *_args: {CODE: snapshot},
    )
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_args: {CODE: _daily()})
    monkeypatch.setattr(quotes_read, "_fresh_close_day", lambda *_args: None)

    result = quotes_read.read_quotes(_IdentityConnection(), OWNER, (CODE,), settings_for_test())

    assert result.items[0].price == "12.34"
    assert result.items[0].data_status == DataStatus.FRESH
    # T-A232 §2.3: both fields carry the market timestamp.
    expected_time = snapshot.ts.astimezone(BEIJING).isoformat()
    assert result.items[0].t == expected_time
    assert result.items[0].data_as_of == expected_time


@pytest.mark.usefixtures("fixed_quote_clock")
@pytest.mark.parametrize("fetch_age_s", [89, 1], ids=["old_fetch", "recent_fetch"])
def test_stale_realtime_snapshot_is_returned_as_stale(
    monkeypatch: pytest.MonkeyPatch, fetch_age_s: int
) -> None:
    # T-A232 §1.1: freshness follows t even when this tick was just fetched.
    snapshot = _snapshot(
        ts=NOW - dt.timedelta(seconds=90),
        fetched_at=NOW - dt.timedelta(seconds=fetch_age_s),
    )
    _patch_owner_licence(monkeypatch)
    monkeypatch.setattr(
        quotes_read,
        "_realtime_snapshots",
        lambda *_args: {CODE: snapshot},
    )
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_args: {})

    result = quotes_read.read_quotes(_IdentityConnection(), OWNER, (CODE,), settings_for_test())

    assert result.items[0].price == "12.34"
    assert result.items[0].data_status == DataStatus.STALE


def test_missing_realtime_snapshot_falls_back_to_daily_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_owner_licence(monkeypatch)
    monkeypatch.setattr(quotes_read, "_realtime_snapshots", lambda *_args: {})
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_args: {CODE: _daily()})
    monkeypatch.setattr(quotes_read, "_fresh_close_day", lambda *_args: dt.date(2030, 6, 10))

    result = quotes_read.read_quotes(_IdentityConnection(), OWNER, (CODE,))

    assert result.items[0].price == "11.00"
    assert result.items[0].data_status == DataStatus.FRESH
    assert result.items[0].volume == "80"
