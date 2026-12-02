"""Check the actual /today holding read with synthetic minute and auction evidence."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from app.db.tables.licences import user_data_licences
from app.db.tables.market import minute_bars, securities, trading_calendar
from app.db.tables.users import users
from app.ingest import minute_bars_today
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.backend.unit import test_be_1710a_s1_terminal as s1
from tests.backend.unit import test_slice1_dailyuse as slice1
from tests.backend.unit.test_be_1710a_s1_terminal import (  # noqa: F401
    CODE,
    DAY,
    block_upstream,
    business_config,
    clock,
    db_engine,
    rows,
)

AT = slice1.at(DAY, "17:25")
OTHER_CODE = "999995.SH"
CONFIRMED = "开盘竞价有成交，做 T 指标待核"
PENDING = "开盘竞价量额归属待核"
NO_TRADES = "今日无成交"


@pytest.fixture
def auction_rows(monkeypatch, request):
    # Its holding, account and licence are shared with the normal /today tests.
    # Each case below supplies its own closing evidence (or leaves it absent).
    monkeypatch.setattr(s1, "seed_daily", lambda *_: None)
    monkeypatch.setattr(minute_bars_today, "market_of", lambda _: "SH")
    return request.getfixturevalue("rows")


def _grid(day):
    return [
        slice1.at(day, beginning) + dt.timedelta(minutes=i)
        for beginning in ("09:31", "13:01") for i in range(120)
    ]


def _minute(stamp, licence, volume=0, amount=0, *, final=False):
    return dict(code=CODE, ts=stamp, source="mairui", source_licence_id=licence,
                revision=0, fetched_at=stamp, is_final=final, open=17, high=17,
                low=17, close=17, volume=volume, amount=amount)


def _second_licence(conn):
    owner, licence = uuid.uuid4(), uuid.uuid4()
    conn.execute(insert(users).values(
        id=owner, username=f"today_auction_{owner.hex[:14]}", password_hash="unused",
        role="user", status="approved",
    ))
    conn.execute(insert(user_data_licences).values(
        id=licence, user_id=owner, status="active", ciphertext=b"\x00",
        licence_hmac=uuid.uuid4().bytes, seal_key_version=1, tier="annual",
    ))
    return licence


def _seed_case(rows, case):
    conn, licence = rows.conn, rows.licence
    partial_minutes = case.startswith("partial_minutes")
    days = [DAY - dt.timedelta(days=i) for i in range(1, 6)]
    calendar = pg_insert(trading_calendar)
    conn.execute(calendar.on_conflict_do_update(
        index_elements=[trading_calendar.c.date], set_={"is_open": True},
    ), [{"date": day, "is_open": True} for day in days])
    conn.execute(insert(minute_bars), [
        _minute(stamp, licence, 100, 1700, final=True)
        for day in days for stamp in (_grid(day)[:120] if case == "missing_history" and day == days[0] else _grid(day))
    ])

    other = _second_licence(conn) if case in {"foreign_auction", "foreign_minutes"} else licence
    ordinary = [_minute(stamp, other if case == "foreign_minutes" else licence) for stamp in _grid(DAY)]
    if partial_minutes:
        ordinary = ordinary[:120]
    if case == "ordinary_trade":
        for bar in ordinary:
            bar.update(volume=100, amount=1700)
    elif case in {"included", "unknown_regular_unit"}:
        ordinary[0].update(volume=300, amount=5100)
        if case == "unknown_regular_unit":
            ordinary[1].update(volume=3, amount=5100)
    conn.execute(insert(minute_bars), ordinary)

    code = OTHER_CODE if case == "other_security" else CODE
    if code == OTHER_CODE:
        conn.execute(insert(securities).values(
            code=code, type="stock", name="虚构对照证券", exchange="SH", listing_status="listed",
        ))
    day = days[0] if case == "other_day" else DAY
    if case != "no_auction":
        zero_auction = case == "partial_minutes_zero_auction"
        opening = minute_bars_today.parse_today(code, day, [{
            "t": slice1.at(day, "09:30").isoformat(), "o": 17, "h": 17, "l": 17, "c": 17,
            "v": 0 if zero_auction else 17 if case == "unknown_auction_unit" else 3,
            "a": 0 if zero_auction else 5100,
        }])
        assert opening.rejected == 0
        assert minute_bars_today._write_bars(
            conn, opening.bars, licence_id=other if case == "foreign_auction" else licence,
            fetched_at=slice1.at(day, "11:31" if partial_minutes else "17:20"),
        ) == 1

    if case != "no_final_close" and not partial_minutes:
        total = 24300 if case == "ordinary_trade" else 300
        bar = DailyBar(
            code=CODE, trade_date=DAY, adj_type="none", open=Decimal(17), high=Decimal(17),
            low=Decimal(17), close=Decimal(17), pre_close=Decimal(17), volume=Decimal(total),
            amount=Decimal(total * 17), is_suspended=False,
        )
        result = upsert_daily_bars(
            conn, DailyBarsResult(bars=[bar]), source="mairui", licence_id=licence,
            fetched_at=slice1.at(DAY, "16:00" if case == "early_close" else "17:20"),
        )
        assert result.inserted == 1


@pytest.mark.parametrize(("case", "vwap", "ratio", "vwap_gap", "ratio_gap"), [
    ("confirmed", None, None, CONFIRMED, CONFIRMED),
    ("missing_history", None, None, CONFIRMED, f"量比所需历史分时 {DAY - dt.timedelta(days=1)} 缺 120 根"),
    ("foreign_auction", None, None, NO_TRADES, NO_TRADES),
    ("foreign_minutes", None, None, None, None),
    ("other_day", None, None, NO_TRADES, NO_TRADES),
    ("other_security", None, None, NO_TRADES, NO_TRADES),
    ("ordinary_trade", "17.00", "1.00", None, None),
    ("included", "17.00", "0.01", None, None),
    ("no_final_close", None, None, PENDING, PENDING),
    ("early_close", None, None, PENDING, PENDING),
    ("unknown_auction_unit", None, None, PENDING, PENDING),
    ("unknown_regular_unit", None, None, "单位待核", "单位待核"),
    ("no_auction", None, None, NO_TRADES, NO_TRADES),
    ("partial_minutes_no_final_close", None, None, PENDING, PENDING),
    ("partial_minutes_zero_auction", None, None, NO_TRADES, NO_TRADES),
])
def test_today_opening_auction_hint(auction_rows, clock, business_config, case, vwap, ratio, vwap_gap, ratio_gap):
    partial_minutes = case.startswith("partial_minutes")
    clock.now = slice1.at(DAY, "12:15") if partial_minutes else AT
    _seed_case(auction_rows, case)
    body = s1.api_get(auction_rows, business_config, "/today")
    view, = [row["t_view"] for row in body["focus"]["items"] if row["security_code"] == CODE]
    assert (view["vwap"], view["volume_ratio"], view["dev_pct"]) == (
        vwap, ratio, "0.0000" if vwap is not None else None,
    )
    metric_gaps = [(gap["key"], gap["reason"], gap["message"]) for gap in view["gaps"]
                   if gap["key"] in {"t_view.vwap", "t_view.volume_ratio"}]
    actual = {key: message for key, reason, message in metric_gaps if reason == "no_source"}
    expected = {key: message for key, message in (("t_view.vwap", vwap_gap), ("t_view.volume_ratio", ratio_gap))
                if message is not None}
    print(f"{case}: vwap={view['vwap']} ratio={view['volume_ratio']} gaps={metric_gaps}")
    assert len(metric_gaps) == len(expected) and actual == expected
    if case == "foreign_minutes":
        assert (view["data_status"], view["as_of"]) == ("unavailable", None)
        assert any(gap["message"] == "今日分时数据未取到" for gap in view["gaps"])
    else:
        assert dt.datetime.fromisoformat(view["as_of"]) == slice1.at(
            DAY, "11:30" if partial_minutes else "15:00",
        )
