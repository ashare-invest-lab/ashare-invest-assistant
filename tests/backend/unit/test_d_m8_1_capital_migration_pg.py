"""D-M8-1 migration guards: nonempty downgrade and capital ledger refusal."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from app.db.tables import licences as licence_tables
from app.db.tables.market import reader_ingest_batches, reader_ingest_receipts, trading_calendar
from app.db.tables.users import users
from app.ingest import capital_versions
from sqlalchemy import create_engine, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.unit
BACKEND = Path(__file__).resolve().parents[3] / "src/backend"
CODE = "999991.SH"
USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000301")
LICENCE_ID = uuid.UUID("00000000-0000-4000-8000-000000000302")


def _dsn() -> str:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    return dsn


def _create_database() -> tuple[str, str]:
    base = make_url(_dsn())
    name = "d_m8_1_mig_" + uuid.uuid4().hex[:10]
    admin = psycopg.connect(
        base.set(database="postgres").render_as_string(hide_password=False), autocommit=True
    )
    try:
        admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        admin.close()
    return name, base.set(database=name).render_as_string(hide_password=False)


def _drop_database(name: str) -> None:
    base = make_url(_dsn())
    admin = psycopg.connect(
        base.set(database="postgres").render_as_string(hide_password=False), autocommit=True
    )
    try:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname=%s AND pid<>pg_backend_pid()",
            (name,),
        )
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        admin.close()


def _alembic(url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "DATABASE_URL": url, "PYTHONPATH": str(BACKEND)}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


@pytest.fixture
def migration_db() -> Iterator[str]:
    name, url = _create_database()
    try:
        up = _alembic(url, "upgrade", "head")
        assert up.returncode == 0, up.stderr[-2000:]
        yield url
    finally:
        _drop_database(name)


def _seed_licence(engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(users).values(
                id=USER_ID,
                username="d_m8_1_mig_" + uuid.uuid4().hex[:8],
                password_hash="x",
                role="user",
                status="approved",
            )
        )
        conn.execute(
            insert(licence_tables.user_data_licences).values(
                id=LICENCE_ID,
                user_id=USER_ID,
                provider="mairui",
                ciphertext=b"x",
                seal_key_version=1,
                licence_hmac=b"y",
                tier="diamond",
                status="active",
                expires_on=dt.date(2029, 9, 11),
            )
        )


def _seed_ledger_only(engine, *, with_version: bool) -> None:
    _seed_licence(engine)
    now = dt.datetime(2026, 6, 15, 20, tzinfo=dt.UTC)
    if with_version:
        days = [dt.date(2026, 6, 15), dt.date(2026, 6, 16)]
        with engine.begin() as conn:
            conn.execute(
                pg_insert(trading_calendar)
                .values([{"date": d, "is_open": True} for d in days])
                .on_conflict_do_nothing(index_elements=[trading_calendar.c.date])
            )
            capital_versions.write_capital_rows(
                conn,
                CODE,
                capital_versions.parse_capital_rows(
                    [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}], code=CODE
                ),
                licence_id=LICENCE_ID,
                now=now,
            )
        return
    batch, receipt = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            insert(reader_ingest_batches).values(
                source="mairui",
                source_licence_id=LICENCE_ID,
                batch_id=batch,
                dataset="capital",
                window_start=dt.date(2026, 6, 15),
                window_end=dt.date(2026, 6, 15),
                registered_at=now,
            )
        )
        conn.execute(
            insert(reader_ingest_receipts).values(
                source="mairui",
                source_licence_id=LICENCE_ID,
                batch_id=batch,
                dataset="capital",
                window_start=dt.date(2026, 6, 15),
                window_end=dt.date(2026, 6, 15),
                receipt_id=receipt,
                endpoint_template="/hsstock/financial/capital/{股票代码}/",
                subject=CODE,
                requested_at=now,
                received_at=now,
                result="ok",
                raw_hash="0" * 64,
                normalization_version="capital-v1",
                committed_at=now,
            )
        )


def test_downgrade_refuses_nonempty_version_table(migration_db: str) -> None:
    engine = create_engine(make_url(migration_db).set(drivername="postgresql+psycopg"))
    try:
        _seed_ledger_only(engine, with_version=True)
    finally:
        engine.dispose()
    down = _alembic(migration_db, "downgrade", "-1")
    assert down.returncode != 0
    assert "nonempty" in (down.stderr + down.stdout).lower()


def test_downgrade_refuses_capital_ledger_without_versions(migration_db: str) -> None:
    engine = create_engine(make_url(migration_db).set(drivername="postgresql+psycopg"))
    try:
        _seed_ledger_only(engine, with_version=False)
    finally:
        engine.dispose()
    down = _alembic(migration_db, "downgrade", "-1")
    assert down.returncode != 0
    assert "nonempty" in (down.stderr + down.stdout).lower()
