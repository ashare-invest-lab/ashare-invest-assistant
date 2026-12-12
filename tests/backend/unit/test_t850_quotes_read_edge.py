"""#850 独立复验。仅使用隔离 PG 的虚构行情，夹具回滚或删除自建的临时库。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import DateTime, delete, func, insert, literal, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DataError

from app.db.tables.licences import user_data_licences
from app.db.tables.market import quotes_snapshot, securities, trading_calendar
from app.marketdata import quotes_read
from app.marketdata.quotes_read import QuoteItem
from tests.backend.unit import test_daily_bars_consumer_c2 as c2
from tests.backend.unit import test_rt03_adj01_quotes_pg as adj01
from tests.backend.unit.test_rt03_adj01_quotes_pg import (
    DAY,
    ETF,
    HOLIDAY,
    PREVIOUS,
    WATCH,
    WEEKEND,
    World,
    at,
    instant,
)

business_config = adj01.business_config
world = adj01.world
isolated_world = c2.world

SECOND, THIRD, FOURTH = "999992.SH", "999993.SH", "999994.SH"


@pytest.mark.parametrize(
    ("day", "clock", "observed_day", "observed", "expected"),
    [
        (DAY, "11:29:59", DAY, "11:29:29", "fresh"),
        (DAY, "11:30:00", DAY, "11:29:29", "stale"),
        (DAY, "11:30:01", DAY, "11:29:30", "fresh"),
        (DAY, "13:00:00", DAY, "11:29:30", "stale"),
        (DAY, "15:00:00", DAY, "14:59:30", "fresh"),
        (DAY, "15:00:01", DAY, "14:59:30", "fresh"),
        (DAY, "09:15:00", PREVIOUS, "14:59:30", "fresh"),
        (DAY, "09:29:00", PREVIOUS, "14:59:29", "stale"),
        (WEEKEND, "09:15:00", DAY, "14:59:30", "fresh"),
        (HOLIDAY, "09:29:00", DAY, "14:59:30", "fresh"),
    ],
)
def test_age_at_exact_session_boundary(
    world: World, day: dt.date, clock: str, observed_day: dt.date, observed: str, expected: str,
) -> None:
    stamp = at(observed_day, observed)
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(day, clock)
    item = world.quote()
    assert (Decimal(item["price"]), instant(item["t"]), item["data_status"]) == (
        Decimal(14), stamp, expected,
    )


def test_missing_current_calendar_is_not_previous_close(world: World) -> None:
    day = world.conn.scalar(select(func.max(trading_calendar.c.date)))
    assert day is not None
    previous = day + dt.timedelta(days=1)
    world.conn.execute(insert(trading_calendar).values(date=previous, is_open=True))
    stamp = at(previous, "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(previous + dt.timedelta(days=1), "09:15:00")
    item = world.quote()
    assert (instant(item["t"]), item["data_status"]) == (stamp, "stale")


def test_open_day_with_no_previous_session_uses_now(world: World) -> None:
    first = world.conn.scalar(select(func.min(trading_calendar.c.date)))
    assert first is not None
    day = first - dt.timedelta(days=1)
    world.conn.execute(insert(trading_calendar).values(date=day, is_open=True))
    stamp = at(day - dt.timedelta(days=1), "14:59:45")
    world.snapshot(WATCH, stamp, stamp, 14)
    world.now = at(day, "09:15:00")
    item = world.quote()
    assert (instant(item["t"]), item["data_status"]) == (stamp, "stale")


@pytest.mark.parametrize("invalid", [1, "true", None])
def test_reference_rejects_non_boolean_calendar_markers(invalid: object) -> None:
    conn = Mock()
    conn.execute.return_value.scalar_one_or_none.return_value = invalid
    assert quotes_read._reference_time(conn, at(DAY, "09:15:00")) is None
    conn.execute.assert_called_once()


@pytest.mark.parametrize("stamp_text", [None, "09:59:45", "01:59:45Z", "09:59:45+08:00"])
def test_quote_visibility_requires_an_aware_fetched_at(
    stamp_text: str | None,
) -> None:
    now = at(DAY, "10:00:00")
    stamp = at(DAY, "09:59:45")
    received = None if stamp_text is None else dt.datetime.fromisoformat(f"{DAY}T{stamp_text}")
    row = SimpleNamespace(
        code=WATCH, ts=stamp, fetched_at=received, batch_id=uuid.uuid4(), revision=0,
    )
    conn = Mock()
    conn.execute.return_value.all.return_value = [row]
    result = quotes_read._realtime_snapshots(conn, (WATCH,), uuid.uuid4(), now)
    assert result == ({WATCH: row} if received == stamp else {})


@pytest.mark.parametrize("stamp_text", ["09:10:00Z", "17:10:00+08:00"])
def test_formal_daily_read_compares_equivalent_instants(world: World, stamp_text: str) -> None:
    finality = at(DAY, "17:10:00")
    received = dt.datetime.fromisoformat(f"{DAY}T{stamp_text}")
    world.daily(WATCH, DAY, received, 19)
    world.now = finality - dt.timedelta(microseconds=1)
    assert world.quote()["price"] is None
    world.now = finality
    item = world.quote()
    assert Decimal(item["price"]) == 19
    assert instant(item["t"]) == at(DAY, "15:00:00")


@pytest.mark.parametrize(
    ("close", "expected_price", "expected_day"),
    [
        ("NaN", "13.0000", PREVIOUS), (None, "13.0000", PREVIOUS),
        ("0", "0.0000", DAY), ("-3", "-3.0000", DAY), ("4.2501", "4.2501", DAY),
    ],
)
def test_latest_schema_valid_daily_close(
    world: World, close: str | None, expected_price: str, expected_day: dt.date,
) -> None:
    world.now = at(DAY, "17:10:00")
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10:00"), 13)
    world.daily(WATCH, DAY, world.now, close)
    item = world.quote()
    assert (item["price"], instant(item["t"])) == (expected_price, at(expected_day, "15:00:00"))


@pytest.mark.parametrize("close", ["Infinity", "-Infinity", "invalid"])
def test_unrepresentable_daily_close_cannot_replace_previous(world: World, close: str) -> None:
    world.now = at(DAY, "17:10:00")
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10:00"), 13)
    error = InvalidOperation if close == "invalid" else DataError
    with pytest.raises(error), world.conn.begin_nested():
        world.daily(WATCH, DAY, world.now, close)
    assert world.quote()["price"] == "13.0000"


@pytest.mark.parametrize("pre_close", [None, 0, -1, "NaN"])
def test_invalid_previous_close_keeps_price_but_clears_ratio(
    world: World, pre_close: int | str | None,
) -> None:
    world.now = at(DAY, "17:10:00")
    world.daily(WATCH, DAY, world.now, 16, pre_close=pre_close)
    item = world.quote()
    assert (item["price"], item["change_pct"], item["data_status"]) == ("16.0000", None, "fresh")


@pytest.mark.parametrize(
    ("close", "pre_close", "expected"),
    [
        ("200.0001", "200", "0.0001"), ("199.9999", "200", "-0.0001"),
        ("200.0005", "200", "0.0003"), ("200.0001", "201", "-0.4975"),
        ("100000.0001", "100000", "0.0000"),
        ("9999999999999999.9999", "0.0001", "9999999999999999999800.0000"),
    ],
)
def test_daily_pct_uses_decimal_half_up(
    world: World, close: str, pre_close: str, expected: str,
) -> None:
    world.now = at(DAY, "17:10:00")
    world.daily(WATCH, DAY, world.now, close, pre_close=pre_close)
    result = world.quote()["change_pct"]
    assert Decimal(result) == Decimal(expected)
    assert len(result.partition(".")[2]) <= 4


def test_wall_clock_expires_snapshot_for_formal_takeover(world: World) -> None:
    quote = at(DAY, "14:59:45")
    world.snapshot(WATCH, quote, at(DAY, "17:09:58"), 14)
    world.daily(WATCH, DAY, at(DAY, "17:10:00"), 21)
    world.now = at(DAY, "17:09:59")
    assert Decimal(world.quote()["price"]) == 14
    world.now = at(DAY, "17:10:00")
    item = world.quote()
    assert Decimal(item["price"]) == 21
    assert instant(item["t"]) == at(DAY, "15:00:00")


@pytest.mark.parametrize(
    ("tick_pct", "expected_tick_pct"),
    [
        ("5.1234567", "5.1235"),
        # 先舍入到五位再舍入到四位会误得 5.1235。
        ("5.1234499", "5.1234"),
    ],
)
def test_etf_pct_preserves_tick_then_rounds_from_raw_close(
    world: World, tick_pct: str, expected_tick_pct: str,
) -> None:
    world.conn.execute(pg_insert(securities).values(
        code=ETF, type="etf", name="虚构 ETF", exchange="SH",
    ).on_conflict_do_nothing())
    tick = at(DAY, "14:59:45")
    world.conn.execute(insert(quotes_snapshot).values(
        code=ETF, ts=tick, fetched_at=tick, price=Decimal("7.8754"),
        pct_change=Decimal(tick_pct), source="mairui", source_licence_id=world.licence,
        batch_id=uuid.uuid4(),
    ))
    world.daily(ETF, DAY, at(DAY, "17:10:00"), "7.8754", pre_close="7.5")
    world.now = tick
    realtime = world.quote(ETF)
    assert (realtime["price"], realtime["change_pct"]) == ("7.875", expected_tick_pct)
    world.now = at(DAY, "17:10:00")
    formal = world.quote(ETF)
    assert (formal["price"], formal["change_pct"]) == ("7.875", "5.0053")


@pytest.mark.parametrize(
    ("licence_status", "expected"),
    [("active", "not_yet_published"), ("expired", "data_licence_unavailable"),
     (None, "data_licence_unavailable")],
)
def test_empty_cache_preserves_licence_precedence(
    world: World, licence_status: str | None, expected: str,
) -> None:
    licence = user_data_licences.c.id == world.licence
    if licence_status is None:
        world.conn.execute(delete(user_data_licences).where(licence))
    elif licence_status != "active":
        world.conn.execute(update(user_data_licences).where(licence).values(status=licence_status))
    item = world.quote()
    assert item["data_status"] == "unavailable"
    assert [gap["reason"] for gap in item["gaps"]] == [expected]
    assert all(item[key] is None for key in adj01.NULL_QUOTE_FIELDS)
    assert world.ingest_count() == 0


def test_mixed_realtime_daily_and_empty_stay_per_code(world: World) -> None:
    codes = [THIRD, WATCH, SECOND, FOURTH]
    world.conn.execute(pg_insert(securities).on_conflict_do_nothing(), [
        {"code": code, "name": f"虚构 {code}", "type": "stock", "exchange": "SH"}
        for code in codes if code != WATCH
    ])
    world.snapshot(WATCH, at(DAY, "14:59:45"), at(DAY, "14:59:45"), 14)
    world.daily(THIRD, DAY, at(DAY, "17:10:00"), 21)
    world.snapshot(FOURTH, at(DAY, "14:59:59"), at(DAY, "17:11:00"), 44)
    world.now = at(DAY, "17:10:00")
    items = world.get("/quotes", codes=",".join([*codes, WATCH]))["items"]
    assert [item["security_code"] for item in items] == codes
    prices = [Decimal(item["price"]) if item["price"] else None for item in items]
    assert prices == [21, 14, None, None]
    assert [item["data_status"] for item in items] == [
        "fresh", "fresh", "unavailable", "unavailable",
    ]


def test_concurrent_reads_use_independent_query_instants(isolated_world: SimpleNamespace) -> None:
    engine = isolated_world.engine
    tick = dt.datetime.combine(c2.DAY, dt.time(11, 29, 30), quotes_read.BEIJING)
    with engine.begin() as conn:
        securities.create(conn)
        quotes_snapshot.create(conn)
        conn.execute(insert(securities).values(
            code=WATCH, name="虚构证券", type="stock", exchange="SH",
        ))
        conn.execute(insert(quotes_snapshot).values(
            code=WATCH, ts=tick, fetched_at=tick, price=14, source="mairui",
            source_licence_id=c2.LID, batch_id=uuid.uuid4(),
        ))

    def read(now: dt.datetime) -> QuoteItem:
        with engine.connect() as conn:
            return quotes_read.read_quotes(conn, c2.OWNER, (WATCH,), as_of=now).items[0]

    query_times = [tick + dt.timedelta(minutes=30), tick + dt.timedelta(hours=2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        items = list(pool.map(read, query_times))
    assert [item.data_status for item in items] == ["fresh", "stale"]
    assert [(item.t, item.price) for item in items] == [(tick.isoformat(), "14.0000")] * 2


def test_pg_timestamp_without_offset_has_no_preserved_provenance(world: World) -> None:
    naive = at(DAY, "17:10:00").replace(tzinfo=None)
    assert naive.utcoffset() is None
    # Once stored as timestamptz, the session applied an offset. Only the instant survives.
    stamp = literal(naive, type_=DateTime()).cast(DateTime(timezone=True))
    observed = world.conn.scalar(select(stamp))
    assert observed is not None
    assert observed.utcoffset() is not None


def test_large_threshold_lets_formal_close_take_over_at_finality(world: World) -> None:
    tick = at(DAY, "14:59:45")
    final = at(DAY, "17:10:00")
    world.snapshot(WATCH, tick, tick, 14)
    world.daily(WATCH, DAY, final, 21)
    result = quotes_read.read_quotes(
        world.conn, world.owner, (WATCH,), stale_threshold_s=8000, as_of=final,
    ).items[0]
    # F1：当日正式行可见后，墙钟龄阈值不再阻碍接管。
    assert (result.price, result.data_status, instant(result.t)) == (
        "21.0000", "fresh", at(DAY, "15:00:00"),
    )


def test_preopen_daily_fallback_is_stale(world: World) -> None:
    world.daily(WATCH, PREVIOUS, at(PREVIOUS, "17:10:00"), 16)
    world.now = at(DAY, "09:20:00")
    result = world.quote()
    assert (result["price"], result["data_status"], instant(result["t"])) == (
        "16.0000", "stale", at(PREVIOUS, "15:00:00"),
    )


def test_late_realtime_receipt_leaves_realtime_gap_after_daily_takeover(world: World) -> None:
    tick = at(DAY, "14:59:45")
    world.now = at(DAY, "17:15:00")
    world.snapshot(WATCH, tick, world.now, 14)
    world.daily(WATCH, DAY, world.now, 21)
    result = world.quote()
    assert (result["price"], result["data_status"], instant(result["t"])) == (
        "21.0000", "fresh", at(DAY, "15:00:00"),
    )
    assert [(gap["key"], gap["reason"]) for gap in result["gaps"]] == [
        ("quotes.realtime", "no_source"),
    ]


def test_rest_published_fields_at_intrasession_and_formal_close(world: World) -> None:
    tick = at(DAY, "14:59:45")
    final = at(DAY, "17:10:00")
    world.snapshot(WATCH, tick, tick, 14)
    world.daily(WATCH, DAY, final, 21)
    today_keys = (adj01.TERMINAL_FIELDS - {"account", "rows", "truncated"}) | {
        "market", "focus", "pending_plan_drafts", "released_reasons", "risk_flags",
        "invalidations_today", "daily_report", "reconciliation", "alerts",
        "plan_triggers", "data_gaps", "evidence",
    }
    quote_keys = {"price", "change_pct", "amount", "t"}
    for now, expected_extra in ((tick, set()), (final, {"formal_close_at"})):
        world.now = now
        assert set(world.quote()) == adj01.QUOTE_FIELDS
        terminal = world.get("/terminal", scope="watchlist")
        today = world.get("/today")
        assert set(terminal) == adj01.TERMINAL_FIELDS
        assert set(today) == today_keys
        (terminal_row,) = terminal["rows"]
        (today_row,) = today["focus"]["items"]
        assert set(terminal_row) == adj01.TERMINAL_ROW_FIELDS
        assert set(today_row) == adj01.TERMINAL_ROW_FIELDS | {"t_view"}
        assert set(terminal_row["quote"]) == quote_keys | expected_extra
        assert set(today_row["quote"]) == quote_keys | expected_extra
