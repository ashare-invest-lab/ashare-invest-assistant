"""Exercise a real SQLAlchemy Row with fictional literals in isolated PostgreSQL."""

from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.marketdata.realtime_publish import _quote_field, build_quote_data
from sqlalchemy import DateTime, create_engine, literal, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError, SADeprecationWarning


def test_quote_frame_reads_timestamp_from_labeled_row() -> None:
    database_url = os.environ.get("AIA_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PostgreSQL Row 验收")

    stamp = dt.datetime.fromisoformat("2041-05-09T10:00:11+08:00")
    timestamp_label = "t"
    statement = select(
        literal("999993.SH").label("security_code"),
        literal("虚构 ETF").label("name"),
        literal("etf").label("type"),
        literal(Decimal("12.34")).label("price"),
        literal(Decimal("1.25")).label("change_pct"),
        literal(Decimal(2300)).label("amount"),
        literal(stamp, type_=DateTime(timezone=True)).label(timestamp_label),
    )
    url = make_url(database_url).set(drivername="postgresql+psycopg")
    engine = create_engine(url, connect_args={"connect_timeout": 2})
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("隔离 PostgreSQL 无法连接，跳过 Row 验收")
        with conn:
            row = conn.execute(statement).one()
    finally:
        engine.dispose()

    assert _quote_field(row, timestamp_label) == stamp
    with pytest.warns(SADeprecationWarning):
        assert getattr(row, timestamp_label) != stamp

    assert build_quote_data(SimpleNamespace(items=[row])) == {
        "items": [
            {
                "security_code": "999993.SH",
                "name": "虚构 ETF",
                "price": "12.340",
                "change_pct": "1.25",
                "amount": "2300",
                "t": stamp.isoformat(),
            }
        ],
        "data_as_of": stamp.isoformat(),
    }
