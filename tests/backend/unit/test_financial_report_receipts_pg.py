"""Income statement receipts recorded under the owner's own licence (0300 same-licence ingestion).

Disposable loopback PostgreSQL migrated by Alembic; every row is a synthetic fixture: fictional
users and licences, a fictional issuer, the fictitious code 999991.SH and made-up amounts. The
responses imitate the vendor's income statement rows (``jzrq`` period end, ``plrq`` disclosure
date, ``gsmgsyzzdjlr`` year-to-date parent net profit in yuan); nothing calls the vendor. The
history cases (new periods, other revisions, owners, purge) sit in
``test_financial_report_receipts_history_pg.py`` and import these helpers.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from app.db.tables.market import (
    financial_report_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
)
from app.marketdata import financial_report_receipts as receipts
from sqlalchemy import Connection, Engine, func, select, text

from tests.backend.unit.test_financial_report_versions_protection_pg import _owner
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

UTC = dt.UTC
CODE = "999991.SH"
REQUESTED = dt.datetime(2026, 10, 29, 2, tzinfo=UTC)
RECEIVED = REQUESTED + dt.timedelta(minutes=1)
INGESTED = RECEIVED + dt.timedelta(minutes=5)
DAY = dt.timedelta(days=1)
TIMES = {"requested_at": REQUESTED, "received_at": RECEIVED, "ingested_at": INGESTED}
LATER_TIMES = {name: moment + DAY for name, moment in TIMES.items()}
H1, LAST_Q3, FY, Q3 = (
    dt.date(2026, 6, 30),
    dt.date(2025, 9, 30),
    dt.date(2025, 12, 31),
    dt.date(2026, 9, 30),
)
DISCLOSED = dt.date(2026, 10, 27)
LATER_DISCLOSED = dt.date(2026, 11, 5)
LAST_DISCLOSED = dt.date(2025, 10, 28)


def _row(
    period_end: dt.date | str, announce: dt.date | str | None, profit: object, **fields: object
) -> dict[str, object]:
    row: dict[str, object] = {"jzrq": period_end, "gsmgsyzzdjlr": profit, "jlr": "150"}
    if announce is not None:
        row["plrq"] = announce
    return {**row, **fields}


def _body(*rows: dict[str, object]) -> bytes:
    plain = [
        {key: value.isoformat() if isinstance(value, dt.date) else value for key, value in row.items()}
        for row in rows
    ]
    return json.dumps(plain, ensure_ascii=False).encode("utf-8")


def _record(conn: Connection, lid: uuid.UUID, body: bytes, **changes: Any) -> receipts.Recorded:
    options = {**TIMES, "licence_id": lid, "code": CODE, "body": body, **changes}
    return receipts.record_income_receipt(conn, **options)


def _versions(conn: Connection, lid: uuid.UUID) -> list[dict[str, Any]]:
    c = financial_report_versions.c
    rows = conn.execute(
        select(financial_report_versions)
        .where(c.source_licence_id == lid)
        .order_by(c.period_end, c.revision)
    ).mappings()
    return [dict(row) for row in rows]


def _ledger(conn: Connection) -> tuple[int, int]:
    return (
        conn.scalar(select(func.count()).select_from(reader_ingest_batches)),
        conn.scalar(select(func.count()).select_from(reader_ingest_receipts)),
    )


def test_parse_keeps_disclosed_rows_and_drops_the_rest() -> None:
    body = _body(
        _row(Q3, DISCLOSED, "100.50", tags=["a", 1.5]),
        _row(LAST_Q3, LAST_DISCLOSED, 80),
        _row(H1, dt.date(2026, 8, 20), 44516880421.86),
        _row(FY, FY, "1"),
        _row(dt.date(2026, 3, 31), dt.date(2026, 3, 1), "7"),
        _row(dt.date(2024, 9, 30), None, "9"),
        _row(dt.date(2024, 6, 30), dt.date(2024, 8, 28), "-"),
        _row("20231231", "20240329", "5"),
    )
    rows = receipts.parse_income_receipt(body)
    assert [(row.period_end, row.announce_date, row.parent_net_profit) for row in rows] == [
        (dt.date(2023, 12, 31), dt.date(2024, 3, 29), Decimal("5")),
        (dt.date(2024, 6, 30), dt.date(2024, 8, 28), None),
        (LAST_Q3, LAST_DISCLOSED, Decimal("80")),
        (H1, dt.date(2026, 8, 20), Decimal("44516880421.86")),
        (Q3, DISCLOSED, Decimal("100.50")),
    ]
    # The position is the row's place in the response; a JSON number keeps every digit.
    assert [row.position for row in rows] == [7, 6, 1, 2, 0]
    assert rows[3].payload["gsmgsyzzdjlr"] == "44516880421.86"
    assert rows[4].payload == {
        "jzrq": "2026-09-30", "plrq": "2026-10-27", "gsmgsyzzdjlr": "100.50",
        "jlr": "150", "tags": ["a", "1.5"],
    }
    assert receipts.parse_income_receipt(b"[]") == ()


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"not json", "receipt_not_json"),
        (b'{"data": []}', "receipt_not_a_list"),
        (b"[1]", "row_not_an_object"),
        (b'[{"plrq": "2026-10-27"}]', "period_end_missing"),
        (b'[{"jzrq": "2026-09-31", "plrq": "2026-10-27"}]', "period_end_not_a_date"),
        (b'[{"jzrq": "2026-09-30", "plrq": "27/10/2026"}]', "announce_date_not_a_date"),
        (b'[{"jzrq": "2026-09-15", "plrq": "2026-10-27"}]', "period_end_not_a_quarter_end"),
        (
            b'[{"jzrq": "2026-09-30", "plrq": "2026-10-27", "gsmgsyzzdjlr": "about 100"}]',
            "parent_net_profit_not_numeric",
        ),
        (
            b'[{"jzrq": "2026-09-30", "plrq": "2026-10-27", "gsmgsyzzdjlr": true}]',
            "parent_net_profit_not_numeric",
        ),
        (
            b'[{"jzrq": "2026-09-30", "plrq": "2026-10-27", "gsmgsyzzdjlr": NaN}]',
            "parent_net_profit_not_numeric",
        ),
        (_body(_row(Q3, DISCLOSED, "100"), _row(Q3, DISCLOSED, "101")), "conflicting_rows_for_one_period"),
    ],
)
def test_parse_refuses_what_cannot_be_recorded(body: bytes, reason: str) -> None:
    with pytest.raises(receipts.IncomeReceiptError, match=rf"^{reason}$"):
        receipts.parse_income_receipt(body)


def test_one_response_leaves_one_batch_one_receipt_and_one_version_per_period(
    isolated_pg: Engine,
) -> None:
    body = _body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80", jlr="90"))
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        recorded = _record(conn, lid, body)
        assert (recorded.inserted, recorded.revised, recorded.unchanged) == (2, 0, 0)
        assert _ledger(conn) == (1, 1)
        receipt = dict(conn.execute(select(reader_ingest_receipts)).mappings().one())
        assert (receipt["batch_id"], receipt["receipt_id"]) == (recorded.batch_id, recorded.receipt_id)
        assert (receipt["source"], receipt["source_licence_id"], receipt["dataset"]) == (
            "mairui", lid, "financial_report",
        )
        # The endpoint takes no period, so the request window is the request's own day.
        assert (receipt["window_start"], receipt["window_end"]) == (REQUESTED.date(),) * 2
        assert (receipt["endpoint_template"], receipt["subject"], receipt["result"]) == (
            receipts.ENDPOINT_TEMPLATE, CODE, "ok",
        )
        assert (receipt["requested_at"], receipt["received_at"], receipt["committed_at"]) == (
            REQUESTED, RECEIVED, INGESTED,
        )
        assert (receipt["raw_hash"], receipt["normalization_version"], receipt["paused_at"]) == (
            hashlib.sha256(body).hexdigest(), "income-v1", None,
        )
        last_year, this_year = _versions(conn, lid)
        # The response lists this year first; the position is the row's place in the response.
        for stored, period, announce, profit, position in (
            (last_year, LAST_Q3, LAST_DISCLOSED, "80", 1),
            (this_year, Q3, DISCLOSED, "100", 0),
        ):
            assert (stored["period_end"], stored["announce_date"], stored["report_period"]) == (
                period, announce, "q3",
            )
            assert (stored["revision"], stored["is_restated"], stored["supersedes_id"]) == (1, False, None)
            assert (stored["source"], stored["code"], stored["report_type"]) == ("mairui", CODE, "income")
            # The source names no issuer and no share class, and it proves no accounting basis.
            assert (stored["issuer_id"], stored["security_class"]) == ("hsstock:999991.SH", "hsstock")
            assert (
                stored["accounting_basis_id"], stored["consolidation_scope_basis"],
                stored["restatement_chain_id"],
            ) == (None, None, None)
            assert (stored["currency"], stored["amount_unit"]) == ("CNY", "yuan")
            assert (stored["batch_id"], stored["receipt_id"]) == (recorded.batch_id, recorded.receipt_id)
            assert (stored["first_seen_at"], stored["fetched_at"]) == (RECEIVED, RECEIVED)
            assert (stored["ingested_at"], stored["available_from"], stored["source_published_at"]) == (
                INGESTED, INGESTED, None,
            )
            assert stored["payload"]["gsmgsyzzdjlr"] == profit
            canonical = json.dumps(
                stored["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            assert stored["payload_hash"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            assert stored["observation_key"] == f"{CODE}:{period}:{receipt['raw_hash']}:{position}"
        assert this_year["payload"] == {
            "jzrq": "2026-09-30", "plrq": "2026-10-27", "gsmgsyzzdjlr": "100", "jlr": "150",
        }
        assert recorded.versions == (
            receipts.IncomeVersion(LAST_Q3, LAST_DISCLOSED, 1, last_year["id"]),
            receipts.IncomeVersion(Q3, DISCLOSED, 1, this_year["id"]),
        )


def test_recorded_versions_satisfy_the_formal_reader_s_receipt_conditions(
    isolated_pg: Engine,
) -> None:
    body = _body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80"))
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, body, endpoint_template="/hsstock/financial/income/{code.市场}/")
        # The receipt conditions of the formal reader (G-BE-READERS-4 #727), written out in SQL.
        matched = conn.scalar(text("""
            SELECT count(*) FROM market.financial_report_versions v
            JOIN market.reader_ingest_receipts r
              ON r.source = v.source AND r.source_licence_id = v.source_licence_id
             AND r.batch_id = v.batch_id AND r.receipt_id = v.receipt_id
            JOIN market.reader_ingest_batches b
              ON b.source = r.source AND b.source_licence_id = r.source_licence_id
             AND b.batch_id = r.batch_id
            WHERE r.dataset = 'financial_report' AND r.result = 'ok' AND r.subject = v.code
              AND v.code ~ '^[0-9]{6}\\.(SH|SZ)$'
              AND r.endpoint_template IN (
                  '/hsstock/financial/income/{code}', '/hsstock/financial/income/{code}/',
                  '/hsstock/financial/income/{code.市场}', '/hsstock/financial/income/{code.市场}/',
                  '/hsstock/financial/income/{股票代码}', '/hsstock/financial/income/{股票代码}/')
              AND r.raw_hash ~ '^[0-9A-Fa-f]{64}$'
              AND b.dataset = r.dataset AND b.registered_at <= r.requested_at
              AND r.requested_at <= r.received_at
              AND b.window_start <= r.window_start AND r.window_start <= r.window_end
              AND r.window_end <= b.window_end
              AND v.period_end < v.announce_date
              AND v.first_seen_at <= v.fetched_at AND v.fetched_at <= v.ingested_at
              AND v.ingested_at <= v.available_from
              AND r.received_at = v.fetched_at AND r.committed_at >= r.received_at
              AND v.is_restated IS NOT NULL AND v.revision > 0
              AND v.payload->>'gsmgsyzzdjlr' IS NOT NULL
        """))
        assert matched == len(_versions(conn, lid)) == 2


def test_the_same_response_again_writes_nothing(isolated_pg: Engine) -> None:
    body = _body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80"))
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        first = _record(conn, lid, body)
        before = _versions(conn, lid)
        again = _record(conn, lid, body, **LATER_TIMES)
        assert (again.inserted, again.revised, again.unchanged) == (0, 0, 2)
        assert (again.batch_id, again.receipt_id) == (first.batch_id, first.receipt_id)
        assert _versions(conn, lid) == before
        assert _ledger(conn) == (1, 1)


def test_a_later_disclosure_of_a_period_becomes_its_next_revision(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80")))
        original = _versions(conn, lid)[1]
        restated = _record(
            conn, lid,
            _body(_row(Q3, LATER_DISCLOSED, "101"), _row(LAST_Q3, LAST_DISCLOSED, "80")),
            **LATER_TIMES,
        )
        assert (restated.inserted, restated.revised, restated.unchanged) == (0, 1, 1)
        kept, earlier, later = _versions(conn, lid)
        assert earlier == original
        assert (later["period_end"], later["announce_date"], later["payload"]["gsmgsyzzdjlr"]) == (
            Q3, LATER_DISCLOSED, "101",
        )
        assert (later["revision"], later["is_restated"], later["supersedes_id"]) == (2, True, original["id"])
        assert later["receipt_id"] == restated.receipt_id != earlier["receipt_id"]
        assert (kept["revision"], earlier["revision"]) == (1, 1)


def test_a_response_that_adds_no_version_writes_no_ledger_rows(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, LATER_DISCLOSED, "101")))
        before, ledger = _versions(conn, lid), _ledger(conn)
        unchanged = 0
        for later in (
            _body(_row(Q3, LATER_DISCLOSED, "101", jlr="151")),
            _body(_row(Q3, DISCLOSED, "100"), _row(Q3, LATER_DISCLOSED, "101")),
            _body(_row(FY, FY, "1")),
            _body(),
        ):
            same = _record(conn, lid, later, **LATER_TIMES)
            assert (same.inserted, same.revised, same.batch_id, same.receipt_id) == (0, 0, None, None)
            unchanged += same.unchanged
        # Another cell changed on a known row; the vendor still lists the older disclosure;
        # a placeholder row only; an empty response. None of them is a new version.
        assert unchanged == 3
        assert _versions(conn, lid) == before
        assert _ledger(conn) == ledger


def test_a_second_different_response_on_the_same_day_is_refused(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _record(conn, lid, _body(_row(Q3, DISCLOSED, "100")))
        before = _versions(conn, lid)
        with pytest.raises(receipts.IncomeReceiptError, match="^receipt_request_already_recorded$"):
            with conn.begin_nested():
                _record(conn, lid, _body(_row(Q3, DISCLOSED, "101")))
        assert _versions(conn, lid) == before
        assert _ledger(conn) == (1, 1)
        # The next day is another request.
        later = _record(conn, lid, _body(_row(Q3, DISCLOSED, "101")), **LATER_TIMES)
        assert (later.inserted, later.revised) == (0, 1)
        assert _ledger(conn) == (2, 2)


@pytest.mark.parametrize(
    "changes",
    [
        {"code": "920991.BJ"},
        {"code": "999991"},
        {"endpoint_template": "/hsstock/financial/balance/{code}"},
        {"requested_at": REQUESTED.replace(tzinfo=None)},
        {"received_at": RECEIVED.replace(tzinfo=None)},
        {"ingested_at": INGESTED.replace(tzinfo=None)},
        {"received_at": REQUESTED - dt.timedelta(seconds=1)},
        {"ingested_at": RECEIVED - dt.timedelta(seconds=1)},
        {"licence_id": uuid.uuid4()},
    ],
)
def test_refused_inputs_write_nothing(isolated_pg: Engine, changes: dict[str, Any]) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        with pytest.raises(receipts.IncomeReceiptError):
            with conn.begin_nested():
                _record(conn, lid, _body(_row(Q3, DISCLOSED, "100")), **changes)
        assert _versions(conn, lid) == []
        assert _ledger(conn) == (0, 0)
