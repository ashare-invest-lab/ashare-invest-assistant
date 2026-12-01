"""D-M8-1 capital writer: PIT, first-backfill, revisions and missing values."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from pathlib import Path
from decimal import Decimal

import pytest
from app.db.tables import licences as licence_tables
from app.db.tables.market import (
    reader_ingest_batches,
    reader_ingest_receipts,
    security_capital_version_observations,
    security_capital_versions,
    trading_calendar,
)
from app.db.tables.users import users
from app.ingest import capital_versions, egress
from app.ingest.upstream import Signal
from app.cli import delete_user_data
from sqlalchemy import Connection, create_engine, delete, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.unit
CODE = "999991.SH"
LICENCE_ID = uuid.UUID("00000000-0000-4000-8000-000000000201")
USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000202")
NOW = dt.datetime(2026, 6, 15, 20, 0, tzinfo=dt.UTC)
BJ = dt.timezone(dt.timedelta(hours=8))


@pytest.fixture
def conn() -> Iterator[Connection]:
    import os

    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    url = make_url(dsn).set(drivername="postgresql+psycopg")
    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
    try:
        try:
            connection = engine.connect()
        except OperationalError:
            pytest.skip("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL")
        transaction = connection.begin()
        try:
            connection.execute(
                insert(users).values(
                    id=USER_ID,
                    username="d_m8_1_" + uuid.uuid4().hex[:8],
                    password_hash="x",
                    role="user",
                    status="approved",
                )
            )
            connection.execute(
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
            start, end = dt.date(2025, 12, 1), dt.date(2026, 12, 31)
            days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
            connection.execute(
                pg_insert(trading_calendar)
                .values([{"date": d, "is_open": d.weekday() < 5} for d in days])
                .on_conflict_do_nothing(index_elements=[trading_calendar.c.date])
            )
            yield connection
        finally:
            transaction.rollback()
            connection.close()
            engine.dispose()
    finally:
        pass


def _rows(*items: dict[str, str]) -> list[capital_versions.CapitalRow]:
    return capital_versions.parse_capital_rows(list(items), code=CODE)


def _write(conn: Connection, items: list[dict[str, str]], *, now=NOW, **kwargs):
    return capital_versions.write_capital_rows(
        conn,
        CODE,
        _rows(*items),
        licence_id=LICENCE_ID,
        now=now,
        **kwargs,
    )


def _versions(conn: Connection) -> list[dict[str, object]]:
    return [
        dict(row)
        for row in conn.execute(
            select(security_capital_versions)
            .where(security_capital_versions.c.code == CODE)
            .order_by(security_capital_versions.c.revision)
        ).mappings()
    ]


def test_write_capital_rows_sets_pit_and_first_backfill(conn: Connection) -> None:
    item = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    written = _write(conn, [item], now=NOW)
    assert len(written) == 1
    row = _versions(conn)[0]
    assert row["zgb"] == Decimal("1000000000")
    assert row["pit_basis"] == []
    assert row["is_first_backfill"] is False
    assert row["pit_visible_from"] == dt.datetime(2026, 6, 16, 9, 30, tzinfo=BJ)
    assert row["plrq"] == dt.date(2026, 6, 15)


def test_first_backfill_uses_deadline_and_keeps_ledger_gate(conn: Connection) -> None:
    item = {"bdrq": "20251231", "plrq": "20251231", "zgb": "800000000"}
    written = _write(
        conn,
        [item],
        now=dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.UTC),
        first_backfill=True,
        backfill_day=dt.date(2026, 12, 1),
    )
    assert written
    row = _versions(conn)[0]
    assert row["is_first_backfill"] is True
    assert row["pit_basis"] == ["capital_deadline"]
    assert row["pit_visible_from"] == dt.datetime(2026, 5, 1, 9, 30, tzinfo=BJ)
    assert row["available_from"] >= row["ingested_at"]


def test_repeated_observation_is_idempotent_and_new_value_revises(conn: Connection) -> None:
    item = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}
    assert len(_write(conn, [item])) == 1
    assert len(_write(conn, [item])) == 0
    changed = {"bdrq": "20260615", "plrq": "20260615", "zgb": "1050000000"}
    assert (
        len(
            _write(
                conn,
                [changed],
                now=NOW + dt.timedelta(minutes=1),
                window_end=NOW.date() + dt.timedelta(days=1),
            )
        )
        == 1
    )
    rows = _versions(conn)
    assert [row["revision"] for row in rows] == [1, 2]
    assert [row["zgb"] for row in rows] == [Decimal("1000000000"), Decimal("1050000000")]


def test_same_pit_conflict_candidates_are_both_retained(conn: Connection) -> None:
    first = {"bdrq": "20260615", "plrq": "20260615", "zgb": "900000000"}
    second = {"bdrq": "20260615", "plrq": "20260615", "zgb": "950000000"}
    _write(conn, [first])
    _write(conn, [second], window_end=NOW.date() + dt.timedelta(days=1))
    rows = _versions(conn)
    assert [row["revision"] for row in rows] == [1, 2]
    assert rows[0]["pit_visible_from"] == rows[1]["pit_visible_from"]
    assert rows[0]["zgb"] != rows[1]["zgb"]


def test_missing_plrq_and_zgb_are_not_written_as_readable_versions(conn: Connection) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "-", "zgb": "1000000000"}])
    _write(conn, [{"bdrq": "20260616", "plrq": "20260616", "zgb": "-"}])
    rows = _versions(conn)
    assert len(rows) == 1
    assert rows[0]["bdrq"] == dt.date(2026, 6, 16)
    assert rows[0]["zgb"] is None
    assert conn.execute(select(security_capital_version_observations)).first() is not None
    assert conn.execute(select(reader_ingest_batches)).first() is not None
    assert conn.execute(select(reader_ingest_receipts)).first() is not None


def test_capital_versions_are_append_only_and_allowlisted(conn: Connection) -> None:
    _write(conn, [{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}])
    version_id = _versions(conn)[0]["id"]
    with pytest.raises(Exception):
        with conn.begin_nested():
            conn.execute(
                update(security_capital_versions)
                .where(security_capital_versions.c.id == version_id)
                .values(zgb=Decimal("1"))
            )
    with pytest.raises(Exception):
        with conn.begin_nested():
            conn.execute(
                delete(security_capital_versions).where(
                    security_capital_versions.c.id == version_id
                )
            )
    assert (
        "market.security_capital_versions",
        "trg_security_capital_versions_immutable",
        "app.reject_mutation",
    ) in delete_user_data.TRIGGER_ALLOWLIST
    assert (
        "market.security_capital_version_observations",
        "trg_security_capital_version_observations_immutable",
        "app.reject_mutation",
    ) in delete_user_data.TRIGGER_ALLOWLIST


def test_collect_capital_uses_registered_seam(conn: Connection, monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    def fake_get(**kwargs: object) -> egress.EgressResult:
        calls.append(kwargs)
        return egress.EgressResult(
            status=200,
            body=[{"bdrq": "20260615", "plrq": "20260615", "zgb": "1000000000"}],
            signal=Signal.OK,
            transitions=[],
        )

    monkeypatch.setattr(egress, "mairui_get", fake_get)
    monkeypatch.setattr(capital_versions, "write_capital_rows", lambda *a, **k: [])
    result = capital_versions.collect_capital(
        conn.engine,
        CODE,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        lease=None,
        core=None,
        secret="",
        clock=lambda: NOW,
        sender=lambda *a, **k: (200, []),
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    assert result == []
    assert calls and calls[0]["path"] == "/hsstock/financial/capital/999991.SH/"
