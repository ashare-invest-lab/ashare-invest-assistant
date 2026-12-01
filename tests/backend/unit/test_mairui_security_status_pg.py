"""Storage checks for M5/M6 against an isolated migrated PostgreSQL."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from app.db.tables.market import (
    raw_payloads,
    securities,
    security_status_daily,
    trading_calendar,
)
from app.ingest.security_status import StatusRequest
from app.ingest.security_status_store import record_status
from sqlalchemy import Engine, select

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg as isolated_pg  # noqa: PLC0414

CODE = "999991.SH"
CURRENT = dt.date(2026, 11, 30)
PAST = dt.date(2016, 1, 4)
CLOSED = PAST + dt.timedelta(days=1)
SEEN = dt.datetime(2026, 11, 30, 3, tzinfo=dt.UTC)


def seed(eng: Engine) -> None:
    with eng.begin() as conn:
        conn.execute(
            securities.insert().values(
                code=CODE,
                exchange="SH",
                type="stock",
                name="合成证券",
                listing_status="listed",
                list_date=dt.date(2009, 1, 1),
            )
        )
        conn.execute(
            trading_calendar.insert(),
            [
                {"date": day, "is_open": day != CLOSED}
                for day in (CURRENT, PAST, CLOSED)
            ],
        )


def test_m6_does_not_replace_m5_and_never_invents_historical_status(
    isolated_pg: Engine,
):
    seed(isolated_pg)
    with isolated_pg.begin() as conn:
        current = StatusRequest(CODE, "mairui")
        history = StatusRequest(CODE, "mairui_stopprice")
        assert (
            record_status(
                conn,
                current,
                {
                    "od": "20100105",
                    "up": "15.30",
                    "dp": "13.00",
                    "is": 1,
                    "payload_note": "fixture should not enter audit",
                },
                first_seen_at=SEEN,
                credential="fictional-only",
            )
            == 1
        )
        assert (
            record_status(
                conn,
                history,
                [
                    {"t": day.isoformat(), "h": "7.00", "l": "6.00"}
                    for day in (CURRENT, PAST, CLOSED)
                ],
                first_seen_at=SEEN,
                credential="fictional-only",
            )
            == 1
        )
        assert (
            record_status(
                conn,
                history,
                [{"t": PAST.isoformat(), "h": "7.50", "l": "6.00"}],
                first_seen_at=SEEN + dt.timedelta(minutes=1),
                credential="fictional-only",
            )
            == 0
        )
        older, today = conn.execute(
            select(security_status_daily).order_by(security_status_daily.c.trade_date)
        ).all()
        assert (today.trade_date, today.source, today.limit_up) == (
            CURRENT,
            "mairui",
            Decimal("15.30"),
        )
        assert today.suspend_days is None
        assert (
            older.trade_date,
            older.source,
            older.first_seen_at,
            older.limit_up,
        ) == (
            PAST,
            "mairui_stopprice",
            SEEN,
            Decimal("7.00"),
        )
        assert (
            older.list_date
            is older.suspend_days
            is older.float_shares
            is older.total_shares
            is None
        )
        stored_date = conn.scalar(select(securities.c.list_date))
        assert stored_date == dt.date(2009, 1, 1)
        raw = conn.scalar(
            select(raw_payloads.c.body).where(raw_payloads.c.id == today.raw_payload_id)
        )
        assert raw == {"od": "20100105", "up": "15.30", "dp": "13.00", "is": 1}


def test_credential_echo_in_contract_field_is_rejected(isolated_pg: Engine):
    seed(isolated_pg)
    with isolated_pg.begin() as conn:
        with pytest.raises(ValueError, match="unusable security status receipt"):
            record_status(
                conn,
                StatusRequest(CODE, "mairui"),
                {"up": "12.00", "dp": "11.00", "is": "92099179"},
                first_seen_at=SEEN,
                credential="92099179",
            )
        assert conn.scalar(select(raw_payloads.c.id)) is None
        assert conn.scalar(select(security_status_daily.c.code)) is None
