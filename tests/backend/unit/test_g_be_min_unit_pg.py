"""在隔离 PostgreSQL 的自建 schema 中用虚构夹具验证分时单位投影。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from sqlalchemy import Connection, create_engine, insert, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.schema import CreateSchema

from app.aggregates import t_view
from app.db.tables.market import minute_bars
from app.marketdata.minute_units import UNIT_PENDING

NOW = dt.datetime(2026, 12, 1, 9, 31, tzinfo=t_view.BEIJING)
CODE = "689999.SH"
LICENCE_ID = uuid.UUID(int=1)  # 隔离库专用的虚构归属 ID。


@pytest.fixture
def isolated_pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Connection]:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    try:
        url = make_url(configured)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定回环 PostgreSQL 地址", pytrace=False)
    if url.get_backend_name() != "postgresql" or url.host != "127.0.0.1" or url.query:
        pytest.fail("AIA_TEST_DATABASE_URL 必须是无查询参数的回环 PostgreSQL 地址", pytrace=False)

    schema = "test_g_be_min_unit_" + uuid.uuid4().hex
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        connect_args={"connect_timeout": 2},
        execution_options={"schema_translate_map": {minute_bars.schema: schema}},
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("AIA_TEST_DATABASE_URL 指定的测试 PostgreSQL 无法连接")
        with conn:
            # 建表与造数同一事务，连接退出时回滚整个测试 schema。
            conn.execute(CreateSchema(schema))
            minute_bars.create(conn)
            monkeypatch.setattr(t_view, "_HISTORY", {})
            yield conn
    finally:
        engine.dispose()


def _row(ts: dt.datetime, volume: int, amount: int) -> dict[str, object]:
    return {
        "code": CODE,
        "ts": ts,
        "low": Decimal(12),
        "high": Decimal(12),
        "close": Decimal(12),
        "volume": Decimal(volume),
        "amount": Decimal(amount),
        "source": "mairui",
        "source_licence_id": LICENCE_ID,
    }


@pytest.mark.parametrize(
    ("source_volume", "amount", "shares", "pending"),
    [(10, 12000, 1000, False), (1000, 12000, 1000, False), (10, 4440, 10, True)],
    ids=["手量", "股量", "待核"],
)
def test_today_bars_projects_only_visible_mairui_rows(
    isolated_pg: Connection, source_volume: int, amount: int, shares: int, pending: bool
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW, source_volume, amount),
            _row(NOW + dt.timedelta(minutes=1), 10, 4440),
            _row(NOW, 10, 4440) | {"source": "tdx_local", "source_licence_id": None},
        ],
    )

    bars = t_view.today_bars(isolated_pg, CODE, NOW.date(), NOW)

    assert bars == [t_view.Bar(NOW, Decimal(12), Decimal(shares), Decimal(amount), pending)]


def test_history_volumes_projects_each_day_and_does_not_cache_pending(
    isolated_pg: Connection,
) -> None:
    isolated_pg.execute(
        insert(minute_bars),
        [
            _row(NOW - dt.timedelta(days=offset), volume, amount)
            for offset, (volume, amount) in enumerate(
                [(10, 4440), (10, 12000), (200, 2400), (0, 0), (3, 3600), (400, 4800), (500, 6000)]
            )
        ]
        + [_row(NOW - dt.timedelta(days=1) + dt.timedelta(minutes=1), 2, 2376)],
    )

    history = t_view.history_volumes(isolated_pg, CODE, NOW.date())

    assert history == [Decimal(1200), Decimal(200), None, Decimal(300), Decimal(400)]
    assert t_view.volume_ratio(Decimal(100), 1, history) == (None, UNIT_PENDING)

    isolated_pg.execute(
        update(minute_bars)
        .where(minute_bars.c.ts == NOW - dt.timedelta(days=3))
        .values(volume=50, amount=600)
    )
    assert t_view.history_volumes(isolated_pg, CODE, NOW.date()) == [
        Decimal(1200),
        Decimal(200),
        Decimal(50),
        Decimal(300),
        Decimal(400),
    ]
    assert (CODE, NOW.date()) in t_view._HISTORY
