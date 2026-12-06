"""隔离临时 PostgreSQL 库中的虚构日线，用于验证收盘读列和聚合。"""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine, insert
from sqlalchemy.engine import Row

from app.aggregates.market_overview import _daily_rows, _tally
from app.db.tables.market import daily_bars
from tests.backend.unit.test_gdata_c4_overview_pg import pg_engine as pg_engine

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = dt.date(2026, 11, 13)
PREVIOUS_DAY = dt.date(2026, 11, 12)
LICENCE = UUID(int=1)
STOCK_CODE = "999991.SH"
MISSING_VOLUME_CODE = "999992.SH"
ZERO_VOLUME_CODE = "999993.SH"
INDEX_CODE = "999995.SH"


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
