"""M4 index PIT storage and formal reads, using only fictional identities."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.db.tables.market import (
    daily_bars,
    index_daily_bar_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.marketdata.daily_bars import DailyBar, upsert_index_daily_bars
from app.marketdata.index_bars import IndexClose, final_at, market_regime, read_regime
from psycopg import sql
from sqlalchemy import Connection, Engine, create_engine, func, insert, select
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[3]
DAY = dt.date(2026, 11, 30)
STAMP = final_at(DAY) + dt.timedelta(minutes=15)
INDEX, MISSING = "999991.SH", "999992.SH"
LICENCE, OTHER = uuid.UUID(int=402), uuid.UUID(int=403)
DAYS = [
    DAY - dt.timedelta(days=i)
    for i in reversed(range(140))
    if (DAY - dt.timedelta(days=i)).weekday() < 5
][-61:]


def test_f50_warmup_and_missing_current() -> None:
    rows = [IndexClose(day, Decimal(n + 10), STAMP) for n, day in enumerate(DAYS)]
    assert market_regime(DAYS[-45:], rows[-45:]).reason == "index_warmup_insufficient"
    assert market_regime(DAYS[-46:], rows[-46:]).value == "uptrend"
    assert market_regime(DAYS, rows[:-1]).reason == "missing_current_index_bar"
    full = market_regime(DAYS, rows)
    assert full.value == "uptrend"
    assert full.sessions == 61


def test_f50_needs_two_consecutive_sessions_to_switch() -> None:
    rising = [IndexClose(day, Decimal(100) + Decimal(n) / 100, STAMP) for n, day in enumerate(DAYS[:-3])]
    low = [IndexClose(day, Decimal(1), STAMP) for day in DAYS[-3:]]
    assert market_regime(DAYS[:-2], [*rising, low[0]]).value == "uptrend"
    assert market_regime(DAYS[:-1], [*rising, *low[:2]]).value == "downtrend"
    assert market_regime(DAYS, [*rising, low[0], low[2]]).value == "uptrend"
    flat = [IndexClose(day, Decimal(10), STAMP) for day in DAYS]
    assert market_regime(DAYS, flat).value == "range"


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, Config]]:
    setting = os.getenv("AIA_TEST_DATABASE_URL")
    if not setting:
        pytest.fail("AIA_TEST_DATABASE_URL must point to isolated PostgreSQL")
    url = make_url(setting)
    if url.host not in {"127.0.0.1", "::1", "localhost"} or url.port == 55432:
        pytest.fail("use a disposable loopback PostgreSQL port")
    name = "m4_" + uuid.uuid4().hex
    ident = sql.Identifier(name)
    with psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True,
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
        config = Config(str(ROOT / "src/backend/alembic.ini"))
        monkeypatch.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
        try:
            command.upgrade(config, "head")
            yield engine, config
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))


def seed(conn: Connection) -> None:
    conn.execute(insert(securities).values(
        code=INDEX, type="index", name="fictional index", exchange="SH",
    ))
    conn.execute(insert(trading_calendar), [
        {"date": day, "is_open": day in DAYS}
        for day in (DAYS[0] + dt.timedelta(days=n) for n in range((DAY - DAYS[0]).days + 1))
    ])


def bar(code: str, price: Decimal) -> DailyBar:
    return DailyBar(code, DAY, "none", price, price, price, price, None, None, None, False)


def receipt(conn: Connection, seen_at: dt.datetime) -> uuid.UUID:
    marker = uuid.uuid4().hex
    return conn.scalar(insert(raw_payloads).values(
        endpoint="/hsindex/history/{code}/d/", params_hash=marker, body_hash=marker,
        fetched_at=seen_at, status="ok", body=[],
    ).returning(raw_payloads.c.id))


def write(conn: Connection, price: Decimal, seen_at: dt.datetime, *, code: str = INDEX):
    return upsert_index_daily_bars(
        conn, [bar(code, price)], code=code, licence_id=LICENCE,
        receipt_id=receipt(conn, seen_at), seen_at=seen_at,
    )


def test_observed_revisions_survive_a_b_a_and_cutoffs(db) -> None:
    engine, config = db
    early = final_at(DAY) - dt.timedelta(seconds=1)
    with engine.begin() as conn:
        seed(conn)
        assert write(conn, Decimal(10), early) == (0, 0)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0
        assert read_regime(conn, LICENCE, DAY, early, code=INDEX).reason == "index_not_final_at_cutoff"

        original = STAMP
        assert write(conn, Decimal(10), original) == (1, 1)
        assert write(conn, Decimal(10), original) == (0, 0)
        corrected = original + dt.timedelta(days=1)
        assert write(conn, Decimal(50), corrected) == (1, 1)
        restored = corrected + dt.timedelta(days=1)
        assert write(conn, Decimal(10), restored) == (1, 1)

    with engine.connect() as conn:
        revisions = conn.execute(select(index_daily_bar_versions).order_by(
            index_daily_bar_versions.c.seen_at
        )).all()
        assert [row.close for row in revisions] == [Decimal(10), Decimal(50), Decimal(10)]
        assert read_regime(conn, LICENCE, DAY, original, code=INDEX).reason == "index_warmup_insufficient"
        assert read_regime(conn, LICENCE, DAY, original - dt.timedelta(microseconds=1), code=INDEX).reason == "missing_current_index_bar"
        assert read_regime(conn, LICENCE, DAY, original, code=INDEX).input_hash != read_regime(conn, LICENCE, DAY, corrected, code=INDEX).input_hash
        assert read_regime(conn, OTHER, DAY, restored, code=INDEX).reason == "missing_current_index_bar"
        assert conn.scalar(select(daily_bars.c.close).where(daily_bars.c.source == "mairui_index")) == Decimal(10)

    with engine.begin() as conn, pytest.raises(ValueError, match="index_revision_timestamp_conflict"):
        write(conn, Decimal(40), restored)
    with pytest.raises(RuntimeError, match="retained mairui_index history"):
        command.downgrade(config, "-1")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 3


def test_writer_rejects_naive_time_and_unverified_identity(db) -> None:
    engine, _ = db
    with engine.begin() as conn:
        seed(conn)
        with pytest.raises(ValueError, match="index_seen_at_must_be_aware"):
            write(conn, Decimal(10), STAMP.replace(tzinfo=None))
        with pytest.raises(ValueError, match="index_security_identity_unverified"):
            write(conn, Decimal(10), STAMP, code=MISSING)
        assert conn.scalar(select(func.count()).select_from(index_daily_bar_versions)) == 0


def test_empty_migration_downgrade_and_upgrade(db) -> None:
    engine, config = db
    command.downgrade(config, "-1")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is None
    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert conn.scalar(select(func.to_regclass("market.index_daily_bar_versions"))) is not None
