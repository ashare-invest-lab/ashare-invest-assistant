"""B1r realtime-first reads use synthetic owner-scoped snapshot rows."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.db.tables.market import trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata import quotes_read
from app.schemas.enums import DataStatus, SecurityType
from sqlalchemy import Select

OWNER = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1")
LICENCE = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1")
CODE = "999991.SH"
CODE_B = "999992.SH"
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
            datetime=Clock,
            date=dt.date,
            time=dt.time,
            timedelta=dt.timedelta,
            UTC=dt.UTC,
        ),
    )


class _IdentityConnection:
    def __init__(self, *snapshots: SimpleNamespace) -> None:
        self.snapshots = snapshots

    def execute(self, statement: Select) -> SimpleNamespace:
        (table,) = statement.get_final_froms()
        params = statement.compile().params
        if table is trading_calendar:
            day = NOW.astimezone(BEIJING).date()
            assert params["date_1"] == day
            columns = list(statement.selected_columns.keys())
            value = True if columns == ["is_open"] else day - dt.timedelta(days=1)
            return SimpleNamespace(scalar_one_or_none=lambda: value)
        codes = params["code_1"]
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


def _snapshot(
    *, ts: dt.datetime, fetched_at: dt.datetime, **overrides: object
) -> SimpleNamespace:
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

    result = quotes_read.read_quotes(_IdentityConnection(), OWNER, (CODE,))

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

    result = quotes_read.read_quotes(_IdentityConnection(), OWNER, (CODE,))

    assert result.items[0].price == "12.34"
    assert result.items[0].data_status == DataStatus.STALE


def test_missing_realtime_snapshot_falls_back_to_daily_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_owner_licence(monkeypatch)
    monkeypatch.setattr(quotes_read, "_realtime_snapshots", lambda *_args: {})
    monkeypatch.setattr(quotes_read, "_daily_closes", lambda *_args: {CODE: _daily()})
    monkeypatch.setattr(
        quotes_read, "_fresh_close_day", lambda *_args: dt.date(2030, 6, 10)
    )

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
    a = _snapshot(
        ts=NOW - dt.timedelta(seconds=6), fetched_at=NOW - dt.timedelta(seconds=3)
    )
    b = _snapshot(
        code=CODE_B,
        batch_id=uuid.UUID(int=2),
        ts=NOW - dt.timedelta(seconds=1),
        fetched_at=NOW,
        price=Decimal("23.45"),
    )
    result = quotes_read.read_quotes(_IdentityConnection(a, b), OWNER, codes)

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
    newer = _snapshot(
        ts=NOW - dt.timedelta(seconds=1), fetched_at=NOW - dt.timedelta(seconds=3)
    )
    older = _snapshot(
        ts=NOW - dt.timedelta(seconds=5), fetched_at=NOW, price=Decimal("11.00")
    )

    (item,) = quotes_read.read_quotes(
        _IdentityConnection(newer, older), OWNER, (CODE,)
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
def test_future_fetch_is_hidden_only_for_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_owner_licence(monkeypatch)
    a = _snapshot(ts=NOW, fetched_at=NOW + dt.timedelta(seconds=1))
    b = _snapshot(code=CODE_B, ts=NOW, fetched_at=NOW)
    hidden, visible = quotes_read.read_quotes(
        _IdentityConnection(a, b), OWNER, (CODE, CODE_B)
    ).items

    assert hidden.data_status == DataStatus.UNAVAILABLE
    assert hidden.price is None
    assert visible.data_status == DataStatus.FRESH
    assert visible.price == str(b.price)


# An isolated PostgreSQL database holds synthetic fixtures for the public GET's SELECTs.
PIT_CODE = "999991.SH"
PIT_DAY = dt.date(2041, 5, 6)


def _at(hour, minute, second=0, *, offset=0):
    return dt.datetime.combine(
        PIT_DAY + dt.timedelta(days=offset),
        dt.time(hour, minute, second),
        BEIJING,
    )


class _QuoteCache:
    def __init__(self, conn):
        self.conn = conn
        self.now = _at(17, 11)

    def quote(self, stamp, *, observed=None, **overrides):
        self.conn.execute(
            quotes_read.quotes_snapshot.insert().values(
                {
                    "code": PIT_CODE,
                    "ts": stamp,
                    "fetched_at": observed or stamp,
                    "price": Decimal(11),
                    "pct_change": Decimal(1),
                    "volume": Decimal(20),
                    "amount": Decimal(220),
                    "source": "mairui",
                    "source_licence_id": LICENCE,
                    "batch_id": uuid.uuid4(),
                    **overrides,
                }
            )
        )

    def close(self, observed, *, offset=0, **overrides):
        self.conn.execute(
            quotes_read.daily_bars.insert().values(
                {
                    "code": PIT_CODE,
                    "trade_date": PIT_DAY + dt.timedelta(days=offset),
                    "adj_type": "none",
                    "source": "mairui",
                    "source_licence_id": LICENCE,
                    "is_suspended": False,
                    "fetched_at": observed,
                    "open": Decimal(13),
                    "high": Decimal(13),
                    "low": Decimal(13),
                    "close": Decimal(13),
                    "pre_close": Decimal(12),
                    "volume": Decimal(30),
                    "amount": Decimal(390),
                    **overrides,
                }
            )
        )

    def receipt(self, batch, requested, finished, **overrides):
        self.conn.execute(
            ingest_request_log.insert().values(
                {
                    "id": batch,
                    "requested_at": requested,
                    "finished_at": finished,
                    "licence_id": LICENCE,
                    "priority": "P0",
                    "requester": "market.intraday",
                    "endpoint_key": "mairui.ssjy_all",
                    "dataset": "quotes_snapshot",
                    "status": "done",
                    "http_status": 200,
                    **overrides,
                }
            )
        )

    def read(self, now=None, *, owner=OWNER, stale_threshold_s=30):
        if now is not None:
            self.now = now
        (item,) = quotes_read.read_quotes(
            self.conn, owner, (PIT_CODE,), stale_threshold_s=stale_threshold_s
        ).items
        return item


@pytest.fixture
def quote_cache(pg_url, monkeypatch):
    from psycopg import connect, sql
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    url = make_url(pg_url)
    assert url.host in {"127.0.0.1", "localhost", "::1"} and url.port != 55432
    assert not url.query
    database = "aia_quote_pit_" + uuid.uuid4().hex
    admin_url = url.set(drivername="postgresql")
    test_url = url.set(drivername="postgresql+psycopg", database=database)

    with connect(
        admin_url.render_as_string(hide_password=False), autocommit=True
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        engine = create_engine(test_url)
        try:
            with engine.connect() as conn:
                conn.execute(text("CREATE SCHEMA market"))
                conn.execute(text("CREATE SCHEMA app"))
                conn.execute(text("CREATE SCHEMA ops"))
                for table in (
                    quotes_read.securities,
                    quotes_read.trading_calendar,
                    quotes_read.daily_bars,
                    quotes_read.quotes_snapshot,
                    ingest_request_log,
                ):
                    table.create(conn)
                conn.execute(
                    text(
                        "CREATE TABLE app.user_data_licence_status (id UUID, user_id UUID, "
                        "status TEXT, deleted_at TIMESTAMPTZ, paused_until TIMESTAMPTZ, expires_on DATE)"
                    )
                )
                conn.execute(
                    text("CREATE TABLE app.user_data_licence_holds (user_id UUID)")
                )
                conn.execute(
                    text(
                        "INSERT INTO app.user_data_licence_status (id,user_id,status) "
                        "VALUES (:licence,:owner,'active')"
                    ),
                    {"licence": LICENCE, "owner": OWNER},
                )
                conn.execute(
                    quotes_read.trading_calendar.insert(),
                    [
                        {"date": PIT_DAY + dt.timedelta(days=n), "is_open": True}
                        for n in (-1, 0, 1)
                    ],
                )
                conn.execute(
                    quotes_read.securities.insert().values(
                        code=PIT_CODE,
                        type="stock",
                        name="合成证券",
                        exchange="SH",
                    )
                )
                cache = _QuoteCache(conn)

                class Clock(dt.datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return cache.now.astimezone(tz)

                monkeypatch.setattr(
                    quotes_read,
                    "dt",
                    SimpleNamespace(
                        datetime=Clock, time=dt.time, timedelta=dt.timedelta, UTC=dt.UTC
                    ),
                )
                yield cache
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))


@pytest.mark.xfail(strict=True, reason="T-M1206-RT-03-F1")
@pytest.mark.parametrize("stale_threshold_s", [8000, 10**9])
def test_confirmed_same_day_close_replaces_expired_intraday_quote(
    quote_cache, stale_threshold_s
):
    tick = _at(14, 59, 45)
    quote_cache.quote(tick)
    quote_cache.close(_at(17, 10))

    before = quote_cache.read(_at(17, 9, 59), stale_threshold_s=stale_threshold_s)
    assert before.price == "11.0000" and before.data_status == DataStatus.FRESH
    assert before.t == tick.isoformat() and before.formal_close_at is None

    # At 17:10 the tick is only 7815 seconds old by wall clock.
    after = quote_cache.read(_at(17, 10), stale_threshold_s=stale_threshold_s)
    assert after.price == "13.0000" and after.data_status == DataStatus.FRESH
    assert after.formal_close_at == _at(15, 0)
    assert after.t == after.data_as_of == _at(15, 0).isoformat()


def test_expired_intraday_quote_reports_daily_fallback(quote_cache):
    quote_cache.quote(_at(9, 15))
    quote_cache.close(_at(17, 10))
    before = quote_cache.read(_at(17, 9))
    assert before.price == "11.0000" and before.data_status == DataStatus.STALE
    after = quote_cache.read(_at(17, 10))
    assert after.price == "13.0000" and after.data_status == DataStatus.FRESH
    assert after.t == after.data_as_of == _at(15, 0).isoformat()
    assert any("盘中行情已过期" in gap.message for gap in after.gaps if gap.message)


def test_formal_same_day_close_skips_redundant_suspension_read(
    quote_cache, monkeypatch
):
    from unittest.mock import Mock

    quote_cache.close(_at(17, 10))
    suspensions = Mock(wraps=quotes_read._suspended_today)
    monkeypatch.setattr(quotes_read, "_suspended_today", suspensions)
    assert quote_cache.read(_at(17, 10)).data_status == DataStatus.FRESH
    suspensions.assert_not_called()


def test_revision_visibility_and_latest_empty_price(quote_cache):
    tick = _at(9, 45)
    quote_cache.quote(tick, observed=_at(9, 45, 1))
    quote_cache.quote(tick, observed=_at(9, 45, 2), revision=1, price=None)
    old = quote_cache.read(_at(9, 45, 1))
    latest = quote_cache.read(_at(9, 45, 2))
    assert old.price == "11.0000"
    assert latest.price is None and latest.t == tick.isoformat()


@pytest.mark.parametrize(
    ("hour", "minute"), [(9, 15), (15, 5)], ids=["intraday", "after_close"]
)
def test_empty_daily_close_does_not_replace_valid_snapshot(quote_cache, hour, minute):
    tick = _at(hour, minute)
    quote_cache.quote(tick)
    quote_cache.close(_at(17, 10, offset=-1), offset=-1)
    quote_cache.close(_at(17, 10), close=None)
    latest = quote_cache.read()
    assert latest.price == "11.0000" and latest.change_pct == "1"
    assert latest.t == latest.data_as_of == tick.isoformat()


def test_late_previous_day_close_does_not_replace_a_stale_intraday_quote(quote_cache):
    tick = _at(9, 15)
    quote_cache.quote(tick)
    quote_cache.close(_at(10, 0), offset=-1)
    assert quote_cache.read(_at(9, 59)).price == "11.0000"
    late = quote_cache.read(_at(10, 0))
    assert late.price == "11.0000" and late.data_status == DataStatus.STALE
    assert late.t == late.data_as_of == tick.isoformat()
    for threshold, status in ((8000, DataStatus.STALE), (10**9, DataStatus.FRESH)):
        after = quote_cache.read(_at(17, 10), stale_threshold_s=threshold)
        assert after.price == "11.0000" and after.data_status == status
        assert after.t == after.data_as_of == tick.isoformat()
        assert after.formal_close_at is None


def test_later_trading_day_close_replaces_older_intraday_quote(quote_cache):
    quote_cache.quote(_at(9, 15), observed=_at(18, 0, offset=1))
    quote_cache.close(_at(17, 10, offset=1), offset=1)
    latest = quote_cache.read(_at(18, 1, offset=1))
    assert latest.price == "13.0000" and latest.t == _at(15, 0, offset=1).isoformat()


def test_fresh_next_day_tick_keeps_priority_over_late_close(quote_cache):
    tick = _at(10, 0, offset=1)
    quote_cache.quote(tick)
    quote_cache.close(_at(10, 0, 2, offset=1))
    fresh = quote_cache.read(_at(10, 0, 3, offset=1))
    assert fresh.price == "11.0000" and fresh.t == tick.isoformat()
    assert fresh.data_status == DataStatus.FRESH and fresh.gaps == []


def test_existing_prior_close_does_not_override_later_stale_quote(quote_cache):
    tick = _at(10, 0)
    quote_cache.close(_at(17, 10, offset=-1), offset=-1)
    quote_cache.quote(tick)
    stale = quote_cache.read(_at(10, 1))
    assert stale.price == "11.0000" and stale.t == tick.isoformat()
    assert stale.data_status == DataStatus.STALE and stale.gaps == []
    for threshold, status in ((8000, DataStatus.STALE), (10**9, DataStatus.FRESH)):
        after = quote_cache.read(_at(17, 10), stale_threshold_s=threshold)
        assert after.price == "11.0000" and after.data_status == status
        assert after.t == after.data_as_of == tick.isoformat()
        assert after.formal_close_at is None


@pytest.mark.parametrize("field", ["volume", "amount"])
def test_latest_realtime_revision_does_not_fill_null_measures(quote_cache, field):
    tick = _at(10, 0)
    quote_cache.quote(tick)
    quote_cache.quote(tick, observed=_at(10, 0, 1), revision=1, **{field: None})
    assert getattr(quote_cache.read(_at(10, 0)), field) is not None
    latest = quote_cache.read(_at(10, 0, 1))
    assert getattr(latest, field) is None and latest.price == "11.0000"


@pytest.mark.parametrize("field", ["volume", "amount"])
def test_formal_close_does_not_backfill_null_measures_from_quote(quote_cache, field):
    quote_cache.quote(_at(9, 15))
    quote_cache.close(_at(17, 10), **{field: None})
    latest = quote_cache.read()
    assert latest.price == "13.0000" and getattr(latest, field) is None


def test_visible_candidates_remain_bound_to_owners_licence(quote_cache):
    foreign = uuid.UUID(int=9)
    quote_cache.quote(_at(9, 15))
    quote_cache.quote(_at(9, 16), source_licence_id=foreign, price=Decimal(99))
    quote_cache.close(_at(17, 10), close=Decimal(99), source_licence_id=foreign)
    quote_cache.close(_at(17, 15), offset=-1)
    assert quote_cache.read(_at(17, 14)).price == "11.0000"
    assert quote_cache.read(_at(17, 15)).price == "11.0000"
    assert (
        quote_cache.read(owner=uuid.UUID(int=8)).data_status == DataStatus.UNAVAILABLE
    )


def test_same_bulk_endpoint_with_intraday_receipt_is_fresh(quote_cache):
    batch = uuid.uuid4()
    quote_cache.quote(
        _at(10, 0),
        observed=_at(10, 0, 1),
        batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    )
    quote_cache.receipt(batch, _at(10, 0), _at(10, 0, 2))
    item = quote_cache.read(_at(10, 0, 3))
    assert item.price == "11.0000" and item.data_status == DataStatus.FRESH
    assert item.gaps == [] and item.t == _at(10, 0).isoformat()


def test_bulk_snapshot_uses_receipt_start_even_if_intraday_call_finishes_after_close(
    quote_cache,
):
    batch = uuid.uuid4()
    mark = _at(15, 0)
    quote_cache.quote(
        mark,
        observed=_at(15, 0, 1),
        batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    )
    quote_cache.receipt(batch, _at(14, 59, 59), _at(15, 0, 2))
    item = quote_cache.read(_at(15, 0, 3))
    assert item.data_status == DataStatus.FRESH and item.gaps == []


@pytest.mark.parametrize(
    "invalid_receipt",
    ["other_batch", "other_licence", "future", "failed", "different_attempt"],
)
def test_bulk_snapshot_ignores_receipts_without_same_batch_evidence(
    quote_cache, invalid_receipt
):
    batch = uuid.uuid4()
    quote_cache.quote(
        _at(10, 0),
        observed=_at(10, 0, 1),
        batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    )
    quote_cache.receipt(
        uuid.uuid4() if invalid_receipt == "other_batch" else batch,
        _at(10, 0, 2 if invalid_receipt == "different_attempt" else 0),
        _at(10, 0, 4 if invalid_receipt == "future" else 2),
        requester="market.close",
        licence_id=uuid.uuid4() if invalid_receipt == "other_licence" else LICENCE,
        status="failed" if invalid_receipt == "failed" else "done",
    )
    item = quote_cache.read(_at(10, 0, 3))
    assert item.data_status == DataStatus.FRESH and item.gaps == []


@pytest.mark.parametrize("endpoint", ["mairui.ssjy_all", "mairui.ssjy"])
def test_post_close_snapshot_is_labelled_until_the_formal_close(quote_cache, endpoint):
    mark = _at(15, 0) if endpoint == "mairui.ssjy_all" else _at(15, 1)
    receipt = mark + dt.timedelta(seconds=1)
    batch = uuid.uuid4()
    quote_cache.quote(
        mark, observed=receipt, batch_id=batch, payload={"endpoint": endpoint}
    )
    if endpoint == "mairui.ssjy_all":
        quote_cache.receipt(batch, mark, receipt, requester="market.close")
    quote_cache.close(receipt + dt.timedelta(seconds=1), offset=-1, close=Decimal(10))
    quote_cache.close(_at(17, 10))
    snapshot = quote_cache.read(receipt + dt.timedelta(seconds=2))
    assert snapshot.price == "11.0000" and snapshot.data_status == DataStatus.STALE
    assert snapshot.t == snapshot.data_as_of == mark.isoformat()
    label = "盘后报价／待日线终值" if endpoint == "mairui.ssjy_all" else "盘后快照"
    assert any(
        label in gap.message and mark.strftime("%Y-%m-%d %H:%M:%S") in gap.message
        for gap in snapshot.gaps
        if gap.message
    )
    official = quote_cache.read(_at(17, 10))
    assert official.price == "13.0000" and official.data_status == DataStatus.FRESH
    assert official.t == _at(15, 0).isoformat()


@pytest.mark.parametrize("source", ["daily_bar", "snapshot"])
def test_confirmed_suspension_has_status_and_no_price(quote_cache, source):
    quote_cache.close(_at(17, 10, offset=-1), offset=-1)
    quote_cache.quote(_at(9, 45), is_suspended=source == "snapshot")
    if source == "daily_bar":
        quote_cache.close(_at(10, 0), close=None, is_suspended=True)
    item = quote_cache.read(_at(10, 1))
    assert item.price is None and item.change_pct is None
    assert item.volume is None and item.amount is None
    assert item.t is None and item.data_as_of is None
    assert item.data_status == DataStatus.UNAVAILABLE
    assert [gap.reason.value for gap in item.gaps] == ["suspended"]


@pytest.mark.parametrize("ownership", ["foreign_licence", "future_fetch"])
def test_unconfirmed_suspension_does_not_hide_visible_snapshot(quote_cache, ownership):
    quote_cache.quote(_at(9, 45))
    quote_cache.close(
        _at(10, 2) if ownership == "future_fetch" else _at(10, 0),
        close=None,
        is_suspended=True,
        source_licence_id=uuid.uuid4() if ownership == "foreign_licence" else LICENCE,
    )
    item = quote_cache.read(_at(10, 1))
    assert item.price == "11.0000" and item.gaps == []


def test_only_intraday_cache_stays_visible(quote_cache):
    tick = _at(10, 0)
    quote_cache.quote(tick)
    assert quote_cache.read(tick).data_status == DataStatus.FRESH
    last = quote_cache.read(_at(10, 1))
    assert last.price == "11.0000" and last.t == tick.isoformat()
    assert last.data_status == DataStatus.STALE and last.gaps == []


def _write_verified_close(quote_cache, stamp):
    batch = uuid.uuid4()
    observed = stamp + dt.timedelta(seconds=1)
    finished = observed + dt.timedelta(seconds=1)
    quote_cache.quote(
        stamp,
        observed=observed,
        batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    )
    quote_cache.receipt(batch, stamp, finished, requester="market.close")
    return finished


@pytest.mark.parametrize(
    ("hour", "minute", "second"),
    [
        (15, 5, 0),
        (15, 30, 27),
        (15, 59, 0),
        (21, 14, 7),
    ],
)
def test_verified_closing_observation_has_distinct_same_day_semantics(
    quote_cache,
    hour,
    minute,
    second,
):
    stamp = _at(hour, minute, second)
    done = _write_verified_close(quote_cache, stamp)
    item = quote_cache.read(done).model_dump(mode="json")
    assert (
        item.get("closing_snapshot_at")
        == item["t"]
        == item["data_as_of"]
        == stamp.isoformat()
    )
    assert item["data_status"] == "stale"
    assert [gap["key"] for gap in item["gaps"]] == ["quotes.close_pending"]
    message = item["gaps"][0]["message"]
    assert (
        "盘后报价／待日线终值" in message
        and stamp.strftime("%Y-%m-%d %H:%M:%S") in message
    )


def test_formal_daily_close_replaces_verified_closing_observation(quote_cache):
    stamp = _at(15, 30, 27)
    _write_verified_close(quote_cache, stamp)
    quote_cache.close(_at(17, 10))
    before = quote_cache.read(_at(17, 9, 59)).model_dump(mode="json")
    assert before.get("closing_snapshot_at") == stamp.isoformat()
    official = quote_cache.read(_at(17, 10)).model_dump(mode="json")
    assert official["price"] == "13.0000" and official["data_status"] == "fresh"
    assert official["t"] == _at(15, 0).isoformat()
    assert "closing_snapshot_at" not in official
    assert official["gaps"] == []


@pytest.mark.parametrize(
    ("stamp_minute", "end_hour", "day_offset"), [(30, 8, 1), (0, 12, 2)]
)
def test_old_verified_closing_observation_is_stale_without_pending_semantics(
    quote_cache,
    stamp_minute,
    end_hour,
    day_offset,
):
    stamp = _at(15, stamp_minute, 27 if stamp_minute else 0)
    _write_verified_close(quote_cache, stamp)
    item = quote_cache.read(_at(end_hour, 0, offset=day_offset)).model_dump(mode="json")
    assert item.get("closing_snapshot_at") == item["t"] == stamp.isoformat()
    assert item["data_status"] == "stale"
    assert all(gap["key"] != "quotes.close_pending" for gap in item["gaps"])


@pytest.mark.parametrize(
    "missing_evidence", ["unfinished", "failed", "http_error", "other_licence"]
)
def test_unverified_bulk_receipt_retains_ordinary_stale_semantics(
    quote_cache, missing_evidence
):
    stamp = _at(15, 30, 27)
    observed = stamp + dt.timedelta(seconds=1)
    finished = observed + dt.timedelta(seconds=1)
    batch = uuid.uuid4()
    quote_cache.quote(
        stamp,
        observed=observed,
        batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    )
    receipt = {
        "unfinished": {"status": "queued"},
        "failed": {"status": "failed"},
        "http_error": {"http_status": 503},
        "other_licence": {"licence_id": uuid.uuid4()},
    }[missing_evidence]
    quote_cache.receipt(
        batch,
        stamp,
        None if missing_evidence == "unfinished" else finished,
        requester="market.close",
        **receipt,
    )
    item = quote_cache.read(finished).model_dump(mode="json")
    assert item["price"] == "11.0000" and item["data_status"] == "stale"
    assert item["t"] == stamp.isoformat() and "closing_snapshot_at" not in item
    assert [gap["key"] for gap in item["gaps"]] == ["quotes.after_hours_snapshot"]

    valid_stamp = stamp + dt.timedelta(minutes=1)
    verified = quote_cache.read(_write_verified_close(quote_cache, valid_stamp))
    assert (
        verified.model_dump(mode="json").get("closing_snapshot_at")
        == valid_stamp.isoformat()
    )
