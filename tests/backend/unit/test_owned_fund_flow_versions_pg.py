"""PostgreSQL coverage for the stock endpoint and the shared daily snapshot projection."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.auth.deps import get_engine
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.users import users
from selfchecks.b05_harness import STOCK
from selfchecks.test_readers_4_shared_path import (
    CALENDAR,
    CUTOFF,
    DAY,
    FLOW_KEY,
    OPEN_DAYS,
    SECOND,
    at,
    freeze_http,
    http,
    snapshot,
)
from selfchecks.test_readers_4_shared_path import env as env  # noqa: PLC0414
from sqlalchemy import Connection, Engine, text

from tests.backend.unit.test_minute_bars_today_pg import isolated_pg as isolated_pg  # noqa: PLC0414

_RECEIPTS = """
CREATE TABLE market.reader_ingest_receipts (
    source text, source_licence_id uuid, batch_id uuid, receipt_id uuid, dataset text,
    received_at timestamptz, committed_at timestamptz
)
"""
_VERSIONS = """
CREATE TABLE market.fund_flow_versions (
    source text, source_licence_id uuid, code text, trade_date date, revision integer,
    batch_id uuid, receipt_id uuid, finality_receipt_id uuid,
    first_seen_at timestamptz, fetched_at timestamptz, ingested_at timestamptz,
    available_at timestamptz, source_published_at timestamptz, is_final boolean,
    is_suspended boolean, amount numeric, main_net numeric, super_large_net numeric,
    large_net numeric, medium_net numeric, small_net numeric, main_net_pct numeric
)
"""


@pytest.fixture
def postgres(env: SimpleNamespace, isolated_pg: Engine) -> Engine:
    # Keep the harness's fictional auth/session, while all reads use PostgreSQL.
    with isolated_pg.begin() as conn:
        conn.execute(
            users.insert().values(
                id=env.owners["a"],
                username="anonymous_fixture",
                password_hash="unused",
                role="user",
                status="approved",
            )
        )
        conn.execute(
            user_data_licences.insert().values(
                id=env.licence,
                user_id=env.owners["a"],
                status="active",
                tier="free",
                seal_key_version=1,
                ciphertext=b"",
                licence_hmac=b"fictional-fixture",
            )
        )
        conn.execute(
            securities.insert().values(
                code=STOCK,
                type="stock",
                name="合成股份",
                exchange="SH",
                listing_status="listed",
                master_as_of=at(DAY, 12),
            )
        )
        conn.execute(
            trading_calendar.insert(),
            [{"date": day, "is_open": day.weekday() < 5} for day in CALENDAR],
        )
    env.engine = isolated_pg
    env.app.dependency_overrides[get_engine] = lambda: isolated_pg
    return isolated_pg


def insert_flow(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    *,
    value: int | None = 0,
    **changes: object,
) -> None:
    evidence_at = at(day, 16)
    receipt = uuid.uuid4()
    row = {
        "licence": licence,
        "source": "mairui",
        "code": STOCK,
        "day": day,
        "revision": 1,
        "batch": uuid.uuid4(),
        "receipt": receipt,
        "final_receipt": receipt,
        "seen": evidence_at,
        "fetched": evidence_at,
        "ingested": evidence_at,
        "available": evidence_at,
        "committed": evidence_at,
        "value": value,
        **changes,
    }
    conn.execute(
        text(
            """INSERT INTO market.reader_ingest_receipts VALUES
            (:source, :licence, :batch, :receipt, 'fund_flow', :fetched, :committed)"""
        ),
        row,
    )
    conn.execute(
        text(
            """INSERT INTO market.fund_flow_versions VALUES
            (:source, :licence, :code, :day, :revision, :batch, :receipt, :final_receipt,
             :seen, :fetched, :ingested, :available, NULL, true, false,
             :value, :value, :value, :value, :value, :value, :value)"""
        ),
        row,
    )


def test_complete_window_revision_and_units(
    postgres: Engine, env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    with postgres.begin() as conn:
        conn.execute(text(_RECEIPTS))
        conn.execute(text(_VERSIONS))
        for day in OPEN_DAYS:
            insert_flow(conn, env.licence, day, value=1500 if day == DAY else 0)
        insert_flow(
            conn,
            env.licence,
            DAY,
            value=2700,
            revision=2,
            fetched=CUTOFF,
            ingested=CUTOFF,
            available=CUTOFF,
            committed=CUTOFF,
        )
        insert_flow(
            conn,
            env.licence,
            DAY,
            value=2800,
            revision=3,
            fetched=CUTOFF,
            ingested=CUTOFF,
            available=CUTOFF,
            committed=CUTOFF,
        )
        insert_flow(
            conn, uuid.uuid4(), DAY, value=123456, revision=50, available=CUTOFF
        )
        insert_flow(
            conn,
            env.licence,
            DAY,
            value=123456,
            revision=51,
            source="tdx_local",
            available=CUTOFF,
        )
    for cutoff, expected in ((CUTOFF - SECOND, "1500"), (CUTOFF, "2800")):
        freeze_http(monkeypatch, cutoff)
        items = http(env, "fund-flows")["items"]
        assert [item["trade_date"] for item in items] == [str(day) for day in OPEN_DAYS]
        assert items[0]["main_net"] == "0"
        assert items[-1]["main_net"] == expected
        scalar = snapshot(env, cutoff)[FLOW_KEY]
        assert scalar["unit"] == "yuan"
        assert Decimal(scalar["value"]) == sum(
            Decimal(item["main_net"]) for item in items
        )


@pytest.mark.parametrize(
    "case",
    [
        "no_table",
        "no_column",
        "no_rows",
        "no_fetch",
        "uncommitted",
        "no_final_receipt",
        "before_close",
        "future_available",
        "foreign_licence",
        "different_source",
    ],
)
def test_missing_evidence_stays_no_source(
    postgres: Engine, env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    with postgres.begin() as conn:
        conn.execute(text(_RECEIPTS))
        if case != "no_table":
            conn.execute(text(_VERSIONS))
        if case == "no_column":
            conn.execute(
                text("ALTER TABLE market.fund_flow_versions DROP COLUMN fetched_at")
            )
        elif case not in {"no_table", "no_rows"}:
            changes = {
                "no_fetch": {"fetched": None},
                "uncommitted": {"committed": None},
                "no_final_receipt": {"final_receipt": uuid.uuid4()},
                "before_close": {"fetched": at(DAY, 14), "seen": at(DAY, 14)},
                "future_available": {"available": CUTOFF + SECOND},
                "foreign_licence": {"licence": uuid.uuid4()},
                "different_source": {"source": "tdx_local"},
            }[case]
            licence = changes.pop("licence", env.licence)
            insert_flow(conn, licence, DAY, value=1700, **changes)
    freeze_http(monkeypatch, CUTOFF)
    page = http(env, "fund-flows")
    assert page["items"] == page["sources"] == []
    assert page["data_as_of"] is None
    assert page["gaps"][0]["reason"] == "no_source"
    assert snapshot(env, CUTOFF)[FLOW_KEY]["value"] is None
