"""Fictional fixtures in a disposable database on the isolated test PostgreSQL."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from collections.abc import Iterator
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.engine import make_url

from app.db.tables.market import minute_bars
from app.ingest.minute_bars_today import _write_bars, parse_today


@pytest.fixture
def isolated_pg() -> Iterator[Engine]:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    if (
        (url := make_url(configured)).query
        or (url.host, url.port, url.database, url.username) != ("127.0.0.1", 55432, "aia", "aia")
    ):
        pytest.skip("仅使用 127.0.0.1:55432 隔离测试 PostgreSQL")
    admin_url = url.set(drivername="postgresql")
    try:
        admin = psycopg.connect(
            admin_url.render_as_string(hide_password=False), connect_timeout=2, autocommit=True
        )
    except psycopg.OperationalError:
        pytest.skip("127.0.0.1:55432 测试 PostgreSQL 无法连接")
    name = "test_minute_today_" + uuid.uuid4().hex
    database = sql.Identifier(name)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE SCHEMA market"))
                minute_bars.create(conn)
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {}").format(database))


def test_writes_owned_minute_bars_and_preserves_revisions(isolated_pg: Engine) -> None:
    day = dt.date(2026, 12, 1)
    code = "689999.SH"
    licence_id = uuid.UUID(int=1)  # Fictional ownership ID for isolated PG only.
    row = {"t": "202612010931", "o": 11, "h": 12, "l": 10, "c": "11.5", "v": 37, "a": 426}
    fetched_at = dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC)
    later = fetched_at + dt.timedelta(minutes=1)
    for content, observed_at, expected in [
        (row, fetched_at, 1),
        (row | {"c": "11.5000"}, later, 0),
        (row | {"c": "11.75"}, later, 1),
        (row, later, 0),
    ]:
        parsed = parse_today(code, day, [content])
        with isolated_pg.begin() as conn:
            written = _write_bars(conn, parsed.bars, licence_id=licence_id, fetched_at=observed_at)
            assert written == expected
    with isolated_pg.connect() as conn:
        versions = conn.execute(select(minute_bars).order_by(minute_bars.c.revision)).all()
    assert [(v.revision, v.close, v.fetched_at) for v in versions] == [
        (0, Decimal("11.5"), fetched_at), (1, Decimal("11.75"), later)
    ]
    assert all(v.source == "mairui" and v.source_licence_id == licence_id for v in versions)
    assert all(v.volume == Decimal(37) and v.is_final is False for v in versions)
    assert all(re.fullmatch(r"[0-9a-f]{64}", v.content_fingerprint) for v in versions)
    assert len({v.content_fingerprint for v in versions}) == 2
