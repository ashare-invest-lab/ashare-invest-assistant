"""B1r realtime-first reads use synthetic owner-scoped snapshot rows."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.marketdata import quotes_read
from app.schemas.enums import DataStatus, SecurityType
from sqlalchemy import Select

from tests.backend.unit.test_tb213b_realtime_read import settings_for_test

OWNER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
LICENCE = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1")
CODE = "990000.SH"
CODE_B = "990001.SH"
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
    def __init__(self, *snapshots: SimpleNamespace) -> None:
        self.snapshots = snapshots

    def execute(self, statement: Select) -> SimpleNamespace:
        (table,) = statement.get_final_froms()
        codes = statement.compile().params["code_1"]
        if table is quotes_read.securities:
            rows = [
                SimpleNamespace(code=c, name=f"Synthetic {c}", type=SecurityType.STOCK)
                for c in codes
            ]
        elif table is quotes_read.quotes_snapshot:
            # Return future rows too, so the reader must enforce its Python cutoff.
            rows = [row for row in self.snapshots if row.code in codes]
        else:
            assert table is quotes_read.daily_bars
            rows = []
        return SimpleNamespace(all=lambda: rows)


def _snapshot(*, ts: dt.datetime, fetched_at: dt.datetime, **overrides: object) -> SimpleNamespace:
    row = SimpleNamespace(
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
    vars(row).update(overrides)
    return row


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


@pytest.mark.usefixtures("fixed_quote_clock")
@pytest.mark.parametrize("codes", [(CODE,), (CODE, CODE_B)], ids=["single", "combined"])
def test_realtime_keeps_visible_snapshot_per_code(
    monkeypatch: pytest.MonkeyPatch, codes: tuple[str, ...]
) -> None:
    _patch_owner_licence(monkeypatch)
    a = _snapshot(ts=NOW - dt.timedelta(seconds=6), fetched_at=NOW - dt.timedelta(seconds=3))
    b = _snapshot(
        code=CODE_B,
        batch_id=uuid.UUID(int=2),
        ts=NOW - dt.timedelta(seconds=1),
        fetched_at=NOW,
        price=Decimal("23.45"),
    )
    result = quotes_read.read_quotes(
        _IdentityConnection(a, b), OWNER, codes, settings=settings_for_test()
    )

    assert [item.security_code for item in result.items] == list(codes)
    expected = {CODE: a, CODE_B: b}
    for item in result.items:
        row = expected[item.security_code]
        assert item.price == str(row.price)
        assert item.data_status == DataStatus.FRESH
        assert item.t == item.data_as_of == row.ts.astimezone(BEIJING).isoformat()


@pytest.mark.usefixtures("fixed_quote_clock")
def test_late_arriving_older_tick_does_not_replace_newer_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_owner_licence(monkeypatch)
    newer = _snapshot(ts=NOW - dt.timedelta(seconds=1), fetched_at=NOW - dt.timedelta(seconds=3))
    older = _snapshot(ts=NOW - dt.timedelta(seconds=5), fetched_at=NOW, price=Decimal("11.00"))

    (item,) = quotes_read.read_quotes(
        _IdentityConnection(newer, older), OWNER, (CODE,), settings=settings_for_test()
    ).items

    assert item.price == str(newer.price)
    assert item.t == item.data_as_of == newer.ts.astimezone(BEIJING).isoformat()


def test_realtime_uses_one_complete_visible_revision() -> None:
    ts = NOW - dt.timedelta(seconds=4)
    winner = _snapshot(
        ts=ts,
        fetched_at=NOW - dt.timedelta(seconds=1),
        revision=2,
        price=Decimal("14.00"),
        pct_change=Decimal("-0.50"),
        amount=None,
        volume=Decimal(280),
    )
    lower_revision = _snapshot(ts=ts, fetched_at=NOW, revision=1)
    older_tick = _snapshot(
        ts=ts - dt.timedelta(seconds=1), fetched_at=winner.fetched_at, revision=3
    )
    older_fetch = _snapshot(
        ts=ts - dt.timedelta(seconds=2), fetched_at=ts + dt.timedelta(seconds=1)
    )
    conn = _IdentityConnection(older_fetch, winner, lower_revision, older_tick)

    assert quotes_read._realtime_snapshots(conn, (CODE,), LICENCE, NOW)[CODE] is winner


@pytest.mark.usefixtures("fixed_quote_clock")
def test_future_fetch_is_hidden_only_for_its_code(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_owner_licence(monkeypatch)
    a = _snapshot(ts=NOW, fetched_at=NOW + dt.timedelta(seconds=1))
    b = _snapshot(code=CODE_B, ts=NOW, fetched_at=NOW)
    hidden, visible = quotes_read.read_quotes(
        _IdentityConnection(a, b), OWNER, (CODE, CODE_B), settings=settings_for_test()
    ).items

    assert hidden.data_status == DataStatus.UNAVAILABLE
    assert hidden.price is None
    assert visible.data_status == DataStatus.FRESH
    assert visible.price == str(b.price)
