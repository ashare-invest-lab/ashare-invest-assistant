"""在隔离临时 PostgreSQL 库验证虚构日线的版本选择。"""

# ruff: noqa: S101
import datetime as dt
from decimal import Decimal

from sqlalchemy import Engine, text

from app.aggregates.market_overview import _daily_rows
from tests.backend.unit.test_gdata_c4_overview_pg import pg_engine as pg_engine
from tests.backend.unit.test_m1206_mo03_daily_rows_pg import (
    DAY,
    LICENCE,
    PREVIOUS_DAY,
    STOCK_CODE,
    _seed_daily_rows,
)


def test_daily_rows_picks_newest_when_older_version_was_inserted_first(pg_engine: Engine) -> None:
    older = dt.datetime.fromisoformat("2026-11-13T17:11:00+08:00")
    newer = dt.datetime.fromisoformat("2026-11-13T17:12:00+08:00")
    as_of_values = (
        dt.datetime.fromisoformat("2026-11-13T09:12:00Z"),
        dt.datetime.fromisoformat("2026-11-13T17:12:00+08:00"),
    )
    with pg_engine.begin() as pg:
        # 仅在隔离临时库移除主键，容纳同码同日的两条虚构版本。
        pg.execute(text("ALTER TABLE market.daily_bars DROP CONSTRAINT pk_daily_bars"))
        for trade_date in (DAY, PREVIOUS_DAY):
            _seed_daily_rows(pg, trade_date, [
                {"code": STOCK_CODE, "fetched_at": older, "amount": 100},
            ])
            _seed_daily_rows(pg, trade_date, [
                {"code": STOCK_CODE, "fetched_at": newer, "amount": 200},
            ])

    with pg_engine.connect() as pg:
        for exact_day, trade_date in ((True, DAY), (False, PREVIOUS_DAY)):
            for as_of in as_of_values:
                row, = _daily_rows(pg, (STOCK_CODE,), LICENCE, DAY, as_of, exact_day=exact_day)
                assert row._mapping["trade_date"] == trade_date
                assert row._mapping["fetched_at"] == newer
                assert row._mapping["amount"] == Decimal("200")
