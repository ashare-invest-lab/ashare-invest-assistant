"""隔离临时 PostgreSQL 库中的虚构日线，用于验证收盘读列和聚合。"""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, Engine, insert, text
from sqlalchemy.engine import Row
from tests.backend.unit import test_gdata_c4_overview_pg as c4_overview_pg

from app.aggregates import market_overview as market
from app.aggregates.market_overview import _daily_rows, _tally
from app.aggregates.models import MarketClock
from app.db.tables.market import daily_bars
from app.marketdata import daily_snapshot
from app.schemas.enums import GapReason, MarketSession

pg_engine = c4_overview_pg.pg_engine
BEIJING = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 13)
PREVIOUS_DAY = dt.date(2026, 11, 12)
LICENCE = UUID(int=1)
STOCK_CODE = "999991.SH"
MISSING_VOLUME_CODE = "999992.SH"
ZERO_VOLUME_CODE = "999993.SH"
INDEX_CODE = "999995.SH"


def _seed_daily_rows(
    pg: Connection, trade_date: dt.date, rows: list[dict[str, object]],
) -> None:
    # 直接写入仅用于隔离临时库中的虚构测试夹具。
    pg.execute(
        insert(daily_bars).values(
            trade_date=trade_date,
            adj_type="none",
            source="mairui",
            source_licence_id=LICENCE,
            is_suspended=False,
            close=Decimal("12.34"),
            pre_close=None,
            volume=125,
        ),
        rows,
    )


def test_negative_amount_is_selected_and_reported_in_close_overview(
    pg_engine: Engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    negative_code = "999994.SZ"
    as_of = dt.datetime.combine(DAY, dt.time(17, 20), BEIJING)
    codes = (STOCK_CODE, negative_code)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda *_: LICENCE)
    monkeypatch.setattr(market, "_stock_rows", lambda *_: [{"code": code} for code in codes])
    clock = MarketClock(trade_date=DAY, session=MarketSession.CLOSED)
    with pg_engine.begin() as pg:
        _seed_daily_rows(pg, DAY, [
            {"code": STOCK_CODE, "fetched_at": as_of, "pre_close": 10, "amount": 100},
            {"code": negative_code, "fetched_at": as_of, "pre_close": None, "amount": -10},
        ])
        rows = _daily_rows(pg, codes, LICENCE, DAY, as_of, exact_day=True)
        assert len(rows) == 2
        assert {row.code: row.amount for row in rows if isinstance(row, Row)} == {
            STOCK_CODE: Decimal(100), negative_code: Decimal(-10),
        }
        tally = _tally(rows, close=True, full_market=False, complete=True)
        assert tally.turnover is None

        overview = market.build_market_overview(pg, UUID(int=2), clock, as_of)

    assert overview.turnover_total is None
    assert overview.basis is not None
    assert overview.basis.trading == 2
    assert overview.breadth is not None
    assert overview.breadth.missing_change == 1
    assert {"market.turnover_total", "market.breadth"} <= {
        gap.key for gap in overview.gaps if gap.reason is GapReason.NO_SOURCE
    }


@pytest.mark.parametrize(
    ("exact_day", "trade_date"), [(True, DAY), (False, PREVIOUS_DAY)],
    ids=["exact-day", "fallback"],
)
def test_positive_volume_without_pre_close_counts_toward_turnover(
    pg_engine: Engine, exact_day: bool, trade_date: dt.date,
) -> None:
    fetched_at = dt.datetime.combine(trade_date, dt.time(17, 11), BEIJING)
    as_of = dt.datetime.combine(DAY, dt.time(17, 20), BEIJING)
    with pg_engine.begin() as pg:
        # 直接写入仅用于隔离临时库中的虚构测试夹具。
        pg.execute(
            insert(daily_bars).values(
                trade_date=trade_date,
                adj_type="none",
                source="mairui",
                source_licence_id=LICENCE,
                fetched_at=fetched_at,
                is_suspended=False,
                close=Decimal("12.34"),
                pre_close=None,
            ),
            [
                {"code": STOCK_CODE, "volume": 125, "amount": Decimal("1456.78")},
                {"code": MISSING_VOLUME_CODE, "volume": None, "amount": 2300},
                {"code": ZERO_VOLUME_CODE, "volume": 0, "amount": 0},
                {"code": INDEX_CODE, "volume": 180, "amount": 3400},
            ],
        )
        rows = _daily_rows(
            pg,
            (STOCK_CODE, MISSING_VOLUME_CODE, ZERO_VOLUME_CODE, INDEX_CODE),
            LICENCE,
            DAY,
            as_of,
            exact_day=exact_day,
            index_codes=(INDEX_CODE,),
        )

    assert len(rows) == 1
    row = rows[0]
    assert isinstance(row, Row)
    expected = {
        "code": STOCK_CODE,
        "trade_date": trade_date,
        "fetched_at": fetched_at,
        "close": Decimal("12.34"),
        "volume": Decimal("125"),
        "amount": Decimal("1456.78"),
        "pre_close": None,
    }
    assert {column: row._mapping[column] for column in expected} == expected

    tally = _tally(rows, close=True, full_market=False, complete=True)
    assert tally.turnover == Decimal("1456.78")
    assert tally.trading == 1
    assert tally.direction_count == 0
    assert tally.breadth is not None
    assert tally.breadth.missing_change == 1


@pytest.mark.parametrize(
    ("exact_day", "trade_date"), [(True, DAY), (False, PREVIOUS_DAY)],
    ids=["exact-day", "fallback"],
)
def test_daily_rows_timezone_equivalence_at_as_of(
    pg_engine: Engine, exact_day: bool, trade_date: dt.date,
) -> None:
    """回退夹具模拟前一交易日的终态日线在查询日补到。"""
    utc_code, beijing_code, future_code = "999991.SH", "999992.SH", "999993.SH"
    as_of_beijing = dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)
    as_of_utc = as_of_beijing.astimezone(dt.UTC)
    with pg_engine.begin() as pg:
        _seed_daily_rows(pg, trade_date, [
            {"code": utc_code, "fetched_at": as_of_utc, "amount": 100},
            {"code": beijing_code, "fetched_at": as_of_beijing, "amount": 200},
            {
                "code": future_code,
                "fetched_at": as_of_utc + dt.timedelta(seconds=1),
                "amount": 400,
            },
        ])
        codes = (utc_code, beijing_code, future_code)
        rows_utc = _daily_rows(pg, codes, LICENCE, DAY, as_of_utc, exact_day=exact_day)
        rows_beijing = _daily_rows(pg, codes, LICENCE, DAY, as_of_beijing, exact_day=exact_day)

    assert rows_utc == rows_beijing
    assert len(rows_utc) == 2
    for row, code in zip(rows_utc, (utc_code, beijing_code), strict=True):
        assert isinstance(row, Row)
        assert (row.code, row.trade_date, row.fetched_at) == (code, trade_date, as_of_utc)
    tally = _tally(rows_utc, close=True, full_market=False, complete=True)
    assert tally == _tally(rows_beijing, close=True, full_market=False, complete=True)
    assert tally.turnover == Decimal(300)
    assert tally.breadth is not None
    assert tally.breadth.missing_change == 2


@pytest.mark.parametrize(
    ("exact_day", "trade_date"), [(True, DAY), (False, PREVIOUS_DAY)],
    ids=["exact-day", "fallback"],
)
def test_daily_rows_empty_table_or_codes_has_no_turnover(
    pg_engine: Engine, exact_day: bool, trade_date: dt.date,
) -> None:
    as_of = dt.datetime.combine(DAY, dt.time(17, 20), BEIJING)
    codes = (STOCK_CODE,)
    with pg_engine.begin() as pg:
        no_bars = _daily_rows(pg, codes, LICENCE, DAY, as_of, exact_day=exact_day)
        _seed_daily_rows(pg, trade_date, [
            {"code": STOCK_CODE, "fetched_at": as_of, "amount": 100},
        ])
        assert len(_daily_rows(pg, codes, LICENCE, DAY, as_of, exact_day=exact_day)) == 1
        no_codes = _daily_rows(pg, (), LICENCE, DAY, as_of, exact_day=exact_day)

    for rows in (no_bars, no_codes):
        assert rows == []
        tally = _tally(rows, close=True, full_market=False, complete=False)
        assert tally.breadth is None
        assert tally.turnover is None


@pytest.mark.parametrize(
    ("exact_day", "trade_date"), [(True, DAY), (False, PREVIOUS_DAY)],
    ids=["exact-day", "fallback"],
)
def test_daily_rows_selects_latest_visible_fetch_despite_insert_order(
    pg_engine: Engine, exact_day: bool, trade_date: dt.date,
) -> None:
    older = dt.datetime.combine(DAY, dt.time(17, 10), BEIJING)
    newer = older + dt.timedelta(minutes=2)
    with pg_engine.begin() as pg:
        # 只在隔离临时库移除主键，以便插入同码同日的两个虚构版本。
        pg.execute(text("ALTER TABLE market.daily_bars DROP CONSTRAINT pk_daily_bars"))
        _seed_daily_rows(pg, trade_date, [
            {"code": STOCK_CODE, "fetched_at": newer, "amount": 200},
        ])
        _seed_daily_rows(pg, trade_date, [
            {"code": STOCK_CODE, "fetched_at": older, "amount": 100},
        ])

    with pg_engine.connect() as pg:
        for as_of, fetched_at, amount in (
            (newer, newer, Decimal(200)),
            (newer - dt.timedelta(seconds=1), older, Decimal(100)),
        ):
            row, = _daily_rows(pg, (STOCK_CODE,), LICENCE, DAY, as_of, exact_day=exact_day)
            assert isinstance(row, Row)
            assert (row.code, row.trade_date, row.fetched_at) == (
                STOCK_CODE, trade_date, fetched_at,
            )
            tally = _tally([row], close=True, full_market=False, complete=True)
            assert tally.turnover == amount
            assert tally.breadth is not None
            assert tally.breadth.missing_change == 1
