"""PostgreSQL coverage for the stock endpoint and the shared daily snapshot projection."""

from __future__ import annotations

import datetime as dt
import uuid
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
    OPEN_DAYS,
    PERIOD,
    PROFIT_KEY,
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
    received_at timestamptz, committed_at timestamptz, requested_at timestamptz,
    endpoint_template text, subject text, result text, raw_hash text, window_start date, window_end date
)
"""
_VERSIONS = """
CREATE TABLE market.financial_report_versions (
    id uuid, source text, source_licence_id uuid, code text, revision integer,
    issuer_id text, security_class text, period_end date, report_type text,
    report_period text, announce_date date, is_restated boolean, supersedes_id uuid,
    batch_id uuid, receipt_id uuid, first_seen_at timestamptz, fetched_at timestamptz,
    ingested_at timestamptz, available_from timestamptz, source_published_at timestamptz,
    currency text, amount_unit text, payload jsonb
)
"""


@pytest.fixture
def postgres(env: SimpleNamespace, isolated_pg: Engine) -> Engine:
    # Keep the harness's fictional auth/session, while all reads use PostgreSQL.
    with isolated_pg.begin() as conn:
        conn.execute(
            text("""
            CREATE TABLE market.reader_ingest_batches (
                source text, source_licence_id uuid, batch_id uuid, dataset text,
                registered_at timestamptz, window_start date, window_end date)
        """)
        )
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


def insert_financial(
    conn: Connection,
    licence: uuid.UUID,
    *,
    value: str | None = "1500",
    **changes: object,
) -> uuid.UUID:
    announcement = DAY - dt.timedelta(days=1)
    evidence_at = at(announcement, 16)
    report_id = uuid.uuid4()
    row = {
        "id": report_id,
        "licence": licence,
        "source": "mairui",
        "code": STOCK,
        "revision": 1,
        "announce": announcement,
        "restated": False,
        "supersedes": None,
        "currency": "CNY",
        "unit": "yuan",
        "batch": uuid.uuid4(),
        "receipt": uuid.uuid4(),
        "seen": evidence_at,
        "fetched": evidence_at,
        "ingested": evidence_at,
        "available": evidence_at,
        "committed": evidence_at,
        "value": value,
        "period": PERIOD,
        "endpoint": "/hsstock/financial/income/{code}",
        "subject": STOCK,
        "result": "ok",
        "hash": "a" * 64,
        "batch_dataset": "financial_report",
        "dataset": "financial_report",
        **changes,
    }
    conn.execute(
        text("""INSERT INTO market.reader_ingest_batches VALUES
            (:source, :licence, :batch, :batch_dataset, :fetched, :period, :period)"""),
        row,
    )
    conn.execute(
        text(
            """INSERT INTO market.reader_ingest_receipts VALUES
            (:source, :licence, :batch, :receipt, :dataset, :fetched, :committed,
             :fetched, :endpoint, :subject, :result, :hash, :period, :period)"""
        ),
        row,
    )
    conn.execute(
        text(
            """INSERT INTO market.financial_report_versions VALUES
            (:id, :source, :licence, :code, :revision, 'issuer-fixture', 'A', :period, 'income',
             'q3', :announce, :restated, :supersedes, :batch, :receipt, :seen, :fetched,
             :ingested, :available, NULL, :currency, :unit,
             jsonb_build_object('gsmgsyzzdjlr', CAST(:value AS text)))"""
        ),
        row,
    )
    return report_id


def test_announcement_gate_and_visible_restatement(
    postgres: Engine, env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    before_open = at(DAY, 9, 30) - SECOND
    with postgres.begin() as conn:
        conn.execute(text(_RECEIPTS))
        conn.execute(text(_VERSIONS))
        original = insert_financial(conn, env.licence, value="0")
        insert_financial(
            conn,
            env.licence,
            value="2700.50",
            revision=2,
            restated=True,
            supersedes=original,
            fetched=CUTOFF,
            ingested=CUTOFF,
            available=CUTOFF,
            committed=CUTOFF,
        )
        insert_financial(conn, uuid.uuid4(), value="99999", revision=50)
        insert_financial(
            conn, env.licence, value="99999", source="tdx_local", revision=51
        )
    for cutoff, expected in (
        (before_open, None),
        (CUTOFF - SECOND, "0"),
        (CUTOFF, "2700.5"),
    ):
        freeze_http(monkeypatch, cutoff)
        page = http(env, "financials")
        scalar = snapshot(env, cutoff)[PROFIT_KEY]
        assert scalar["unit"] == "yuan"
        assert scalar["value"] == expected
        if expected is None:
            assert page["items"] == []
        else:
            assert len(page["items"]) == 1
            assert page["items"][0]["net_profit"] == expected
            assert page["items"][0]["available_from"] == DAY.isoformat()
            assert page["items"][0]["is_restated"] is (cutoff == CUTOFF)
            if cutoff == CUTOFF:
                assert (
                    dt.datetime.fromisoformat(page["sources"][0]["fetched_at"])
                    == CUTOFF
                )


def test_twenty_open_day_cutoffs_keep_one_report_period(
    postgres: Engine, env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    announced = OPEN_DAYS[0] - dt.timedelta(days=1)
    receipt_commit = at(OPEN_DAYS[0], 16)
    with postgres.begin() as conn:
        conn.execute(
            trading_calendar.insert(),
            [{"date": announced, "is_open": False}],
        )
        conn.execute(text(_RECEIPTS))
        conn.execute(text(_VERSIONS))
        first = at(announced, 16)
        insert_financial(
            conn,
            env.licence,
            announce=announced,
            seen=first,
            fetched=first,
            ingested=first,
            available=first,
            committed=receipt_commit,
        )
    freeze_http(monkeypatch, receipt_commit - SECOND)
    assert http(env, "financials")["gaps"][0]["reason"] == "no_source"
    for day in OPEN_DAYS:
        cutoff = at(day, 18)
        freeze_http(monkeypatch, cutoff)
        (item,) = http(env, "financials")["items"]
        assert (
            item["net_profit"] == snapshot(env, cutoff)[PROFIT_KEY]["value"] == "1500"
        )
        assert item["available_from"] == OPEN_DAYS[0].isoformat()


@pytest.mark.parametrize(
    "case",
    [
        "no_table",
        "no_column",
        "no_rows",
        "no_announcement",
        "no_first_seen",
        "no_fetch",
        "no_ingest",
        "uncommitted",
        "foreign_licence",
        "different_source",
        "calendar_gap",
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
                text(
                    "ALTER TABLE market.financial_report_versions DROP COLUMN ingested_at"
                )
            )
        elif case not in {"no_table", "no_rows"}:
            if case == "calendar_gap":
                conn.execute(
                    trading_calendar.delete().where(trading_calendar.c.date == DAY)
                )
            changes = {
                "no_announcement": {"announce": None},
                "no_first_seen": {"seen": None},
                "no_fetch": {"fetched": None},
                "no_ingest": {"ingested": None},
                "uncommitted": {"committed": None},
                "foreign_licence": {"licence": uuid.uuid4()},
                "different_source": {"source": "tdx_local"},
            }.get(case, {})
            insert_financial(conn, **({"licence": env.licence} | changes))
    freeze_http(monkeypatch, CUTOFF)
    page = http(env, "financials")
    assert page["items"] == []
    assert page["sources"] == []
    assert page["data_as_of"] is None
    assert page["gaps"][0]["reason"] == "no_source"
    assert snapshot(env, CUTOFF)[PROFIT_KEY]["value"] is None


@pytest.mark.parametrize(
    "change", [{"unit": "wan_yuan"}, {"supersedes": None}, {"value": None}]
)
def test_visible_restatement_does_not_fall_back(
    postgres: Engine,
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    change: dict,
) -> None:
    with postgres.begin() as conn:
        conn.execute(text(_RECEIPTS))
        conn.execute(text(_VERSIONS))
        original = insert_financial(conn, env.licence)
        revision = {"revision": 2, "restated": True, "supersedes": original}
        insert_financial(conn, env.licence, **(revision | change))
    freeze_http(monkeypatch, CUTOFF)
    (item,) = http(env, "financials")["items"]
    assert item["net_profit"] is None
    assert snapshot(env, CUTOFF)[PROFIT_KEY]["value"] is None


@pytest.mark.parametrize(
    "bad_receipt",
    [
        {"result": "failed"},
        {"subject": "999992.SZ"},
        {"endpoint": "/hsstock/financial/balance/{code}"},
        {"hash": None},
        {"batch_dataset": "fund_flow"},
        {"dataset": "fund_flow"},
    ],
)
def test_ineligible_correction_hides_period_after_it_becomes_visible(
    postgres: Engine,
    env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    bad_receipt: dict,
) -> None:
    with postgres.begin() as conn:
        conn.execute(text(_RECEIPTS))
        conn.execute(text(_VERSIONS))
        original = insert_financial(conn, env.licence, value="0")
        insert_financial(
            conn,
            env.licence,
            value="120",
            revision=2,
            restated=True,
            supersedes=original,
            fetched=CUTOFF,
            ingested=CUTOFF,
            available=CUTOFF,
            committed=CUTOFF,
            **bad_receipt,
        )
    freeze_http(monkeypatch, CUTOFF - SECOND)
    assert http(env, "financials")["items"][0]["net_profit"] == "0"
    freeze_http(monkeypatch, CUTOFF)
    page = http(env, "financials")
    assert page["items"] == [] and page["sources"] == []
    assert page["data_as_of"] is None and page["gaps"][0]["reason"] == "no_source"
    assert snapshot(env, CUTOFF)[PROFIT_KEY]["value"] is None
