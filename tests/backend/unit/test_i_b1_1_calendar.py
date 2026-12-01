"""I-B1-1 M1 calendar ingest: three acceptance checks on isolated PostgreSQL.

Fixtures are fictional calendar years (2091-2094); no stock codes are needed.
Mairui HTTP is replaced by the egress fake transport; no real request is made.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.db.tables.market import raw_payloads, trading_calendar
from app.ingest import egress, trading_calendar as calendar_ingest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.unit

YEARS = (2091, 2092, 2093)
NEXT_YEAR = 2094
LICENCE_ID = uuid.UUID("00000000-0000-4000-8000-000000000101")
USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000102")
BODIES = {
    2091: ["20910102", "20910103", "20910104"],
    2092: ["20920102", "20920229", "20921231"],
    2093: ["20930102", "20930103"],
}
NOW = dt.datetime(2026, 12, 1, 19, 0, tzinfo=dt.UTC)
NOW2 = dt.datetime(2026, 12, 2, 19, 0, tzinfo=dt.UTC)


@pytest.fixture
def engine():
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    url = make_url(dsn).set(drivername="postgresql+psycopg")
    eng = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
    try:
        try:
            with eng.connect():
                pass
        except OperationalError:
            pytest.skip("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PostgreSQL")
        yield eng
    finally:
        with eng.begin() as conn:
            conn.execute(
                delete(trading_calendar).where(
                    trading_calendar.c.date.between(dt.date(2091, 1, 1), dt.date(2094, 12, 31))
                )
            )
            hashes = [
                hashlib.sha256(str(year).encode("ascii")).hexdigest()
                for year in (*YEARS, NEXT_YEAR)
            ]
            conn.execute(delete(raw_payloads).where(raw_payloads.c.params_hash.in_(hashes)))
        eng.dispose()


def _fake_egress(monkeypatch: pytest.MonkeyPatch, bodies: dict[int, list[str]]):
    clock = [0.0]

    def monotonic() -> float:
        return clock[0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(egress.time, "monotonic", monotonic)
    monkeypatch.setattr(egress.time, "sleep", sleep)
    monkeypatch.setattr(egress, "_lease_is_valid", lambda *_: True)
    monkeypatch.setattr(egress, "_admit", lambda **_: (None, None, None))
    core = Mock()
    core.next_call.side_effect = lambda _: SimpleNamespace(
        licence_id=LICENCE_ID, item=core.submit.call_args.args[-1]
    )
    lease = SimpleNamespace(held=True)
    calls: list[str] = []

    def transport(path: str, _secret: str, _query: str = "", decimal: bool = False):
        calls.append(path)
        match = re.fullmatch(r"/tcalendar/list/([0-9]{4})/", path)
        assert match is not None, path
        year = int(match.group(1))
        if year not in bodies:
            return 404, {"error": "not found"}
        return 200, bodies[year]

    return core, lease, transport, calls


def _collect(engine, monkeypatch, bodies, years, *, now=NOW):
    core, lease, transport, calls = _fake_egress(monkeypatch, bodies)
    results = calendar_ingest.collect_years(
        engine,
        years,
        lease=lease,
        core=core,
        licence_id=LICENCE_ID,
        user_id=USER_ID,
        secret="",
        clock=lambda: now,
        transport=transport,
        stop=Path("/nonexistent/STOP"),
        halt=Path("/nonexistent/HALT"),
    )
    return results, calls


def _count(conn, where) -> int:
    return int(conn.scalar(select(func.count()).select_from(trading_calendar).where(where)) or 0)


def test_three_year_fixture_counts(engine, monkeypatch):
    results, calls = _collect(engine, monkeypatch, BODIES, YEARS)
    assert [r.status for r in results] == ["written", "written", "written"]
    assert calls == [f"/tcalendar/list/{year}/" for year in YEARS]
    with engine.connect() as conn:
        for year in YEARS:
            start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
            between = trading_calendar.c.date.between(start, end)
            assert _count(conn, between) == (end - start).days + 1
            assert _count(conn, between & trading_calendar.c.is_open.is_(True)) == len(BODIES[year])
        sources = conn.scalars(
            select(trading_calendar.c.source)
            .where(trading_calendar.c.date.between(dt.date(2091, 1, 1), dt.date(2093, 12, 31)))
            .distinct()
        ).all()
        assert sources == ["mairui"]


def test_next_year_404_is_unpublished(engine, monkeypatch):
    results, calls = _collect(engine, monkeypatch, BODIES, (NEXT_YEAR,))
    assert calls == [f"/tcalendar/list/{NEXT_YEAR}/"]
    assert results[0].status == "unpublished"
    assert results[0].open_days == 0
    with engine.connect() as conn:
        assert (
            _count(
                conn,
                trading_calendar.c.date.between(
                    dt.date(NEXT_YEAR, 1, 1), dt.date(NEXT_YEAR, 12, 31)
                ),
            )
            == 0
        )
        raw = conn.scalars(
            select(raw_payloads.c.status).where(
                raw_payloads.c.params_hash
                == hashlib.sha256(str(NEXT_YEAR).encode("ascii")).hexdigest()
            )
        ).all()
        assert raw == ["404"]


def test_repeat_collection_keeps_first_seen_at(engine, monkeypatch):
    _collect(engine, monkeypatch, BODIES, (2093,))
    with engine.connect() as conn:
        before = {
            row.date: row.first_seen_at
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.first_seen_at,
                ).where(trading_calendar.c.date.between(dt.date(2093, 1, 1), dt.date(2093, 12, 31)))
            )
        }
    _collect(engine, monkeypatch, BODIES, (2093,))
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                trading_calendar.c.date,
                trading_calendar.c.first_seen_at,
                trading_calendar.c.is_open,
            )
            .where(trading_calendar.c.date.between(dt.date(2093, 1, 1), dt.date(2093, 12, 31)))
            .order_by(trading_calendar.c.date)
        ).all()
        assert len(rows) == 365
        assert {row.date: row.first_seen_at for row in rows} == before
        assert [row.date for row in rows if row.is_open] == [
            dt.date.fromisoformat(f"{value[:4]}-{value[4:6]}-{value[6:]}") for value in BODIES[2093]
        ]
        raw_count = conn.scalar(
            select(func.count())
            .select_from(raw_payloads)
            .where(raw_payloads.c.params_hash == hashlib.sha256(b"2093").hexdigest())
        )
        assert raw_count == 2


def test_revision_updates_first_seen_at_and_keeps_raw_versions(engine, monkeypatch):
    _collect(engine, monkeypatch, BODIES, (2093,), now=NOW)
    changed = {2093: ["20930102", "20930104"]}
    _collect(engine, monkeypatch, changed, (2093,), now=NOW2)
    with engine.connect() as conn:
        rows = {
            row.date: row
            for row in conn.execute(
                select(
                    trading_calendar.c.date,
                    trading_calendar.c.is_open,
                    trading_calendar.c.first_seen_at,
                ).where(trading_calendar.c.date.between(dt.date(2093, 1, 1), dt.date(2093, 12, 31)))
            )
        }
        assert rows[dt.date(2093, 1, 2)].first_seen_at == NOW
        assert rows[dt.date(2093, 1, 3)].is_open is False
        assert rows[dt.date(2093, 1, 3)].first_seen_at == NOW2
        assert rows[dt.date(2093, 1, 4)].is_open is True
        assert rows[dt.date(2093, 1, 4)].first_seen_at == NOW2
        raw_count = conn.scalar(
            select(func.count())
            .select_from(raw_payloads)
            .where(raw_payloads.c.params_hash == hashlib.sha256(b"2093").hexdigest())
        )
        assert raw_count == 2
