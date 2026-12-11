"""Selecting an owner's visible income statement versions (0300 read step 2).

Disposable loopback PostgreSQL migrated by Alembic; fictional users and licences, the fictitious
codes 999991.SH to 999993.SH and made-up amounts. The evidence is recorded through the product
entry ``record_income_receipt``; only rows that break one of the reader's own conditions are
inserted directly, to show that the reader refuses them.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from app.api.v1.security_financials import FinancialPeriod as FinancialPeriodShape
from app.db.tables.market import (
    financial_report_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
    securities,
    trading_calendar,
)
from app.marketdata import financial_report_receipts as receipts
from app.marketdata import owned_readers as readers
from app.marketdata.owned_financial_versions import (
    latest_np_yoy_scalars,
    select_financial_versions,
)
from app.marketdata.subresource_read import project_read
from app.reports import dimensions
from app.schemas.enums import DataProvider, DataStatus, GapReason, ReportPeriod
from sqlalchemy import Connection, Engine, text

from tests.backend.unit.test_financial_report_versions_protection_pg import _owner
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

UTC = dt.UTC
STOCK, OTHER, UNKNOWN = "999991.SH", "999992.SH", "999993.SH"
DAY, MINUTE = dt.timedelta(days=1), dt.timedelta(minutes=1)
Q3, LAST_Q3 = dt.date(2026, 9, 30), dt.date(2025, 9, 30)
DISCLOSED, LAST_DISCLOSED, LATER_DISCLOSED = (
    dt.date(2026, 10, 27),
    dt.date(2025, 10, 28),
    dt.date(2026, 11, 4),
)
FIRST_DAY, SECOND_DAY, THIRD_DAY = (
    dt.date(2025, 10, 29),
    dt.date(2026, 10, 29),
    dt.date(2026, 11, 5),
)
READY = dt.datetime(2026, 11, 30, 8, tzinfo=UTC)
BETWEEN = dt.datetime(2026, 3, 1, tzinfo=UTC)
JUST_BEFORE = dt.timedelta(seconds=1)


def _times(day: dt.date) -> dict[str, dt.datetime]:
    """A response requested at 02:00 UTC, received a minute later, committed at 02:06."""
    requested = dt.datetime.combine(day, dt.time(2), tzinfo=UTC)
    return {
        "requested_at": requested,
        "received_at": requested + MINUTE,
        "ingested_at": requested + 6 * MINUTE,
    }


def _obtained(day: dt.date) -> dt.datetime:
    return _times(day)["ingested_at"]


def _row(period_end: dt.date, announce: dt.date, profit: str) -> dict[str, str]:
    return {"jzrq": period_end.isoformat(), "plrq": announce.isoformat(), "gsmgsyzzdjlr": profit}


def _body(*rows: dict[str, str]) -> bytes:
    return json.dumps(list(rows)).encode("utf-8")


@pytest.fixture
def market(isolated_pg: Engine) -> Engine:
    with isolated_pg.begin() as conn:
        conn.execute(securities.insert().values([
            {"code": code, "type": "stock", "name": f"fictional {code}", "exchange": "SH",
             "listing_status": "listed", "master_as_of": READY}
            for code in (STOCK, OTHER)
        ]))
        day = dt.date(2025, 9, 1)
        rows = []
        while day <= dt.date(2026, 11, 30):
            rows.append({"date": day, "is_open": day.weekday() < 5})
            day += DAY
        conn.execute(trading_calendar.insert().values(rows))
    return isolated_pg


@pytest.fixture
def evidence(isolated_pg: Engine, market: Engine) -> SimpleNamespace:
    with isolated_pg.begin() as conn:
        owner, lid = _owner(conn)
        # Last year's value was obtained in 2025; this year's arrived with a later response.
        receipts.record_income_receipt(
            conn, licence_id=lid, code=STOCK, body=_body(_row(LAST_Q3, LAST_DISCLOSED, "80")),
            **_times(FIRST_DAY),
        )
        receipts.record_income_receipt(
            conn, licence_id=lid, code=STOCK,
            body=_body(_row(Q3, DISCLOSED, "100"), _row(LAST_Q3, LAST_DISCLOSED, "80")),
            **_times(SECOND_DAY),
        )
    return SimpleNamespace(engine=isolated_pg, owner=owner, licence=lid)


def _select(
    conn: Connection, licence: uuid.UUID | None, as_of: dt.datetime, *codes: str, **window: Any
) -> list[readers.FinancialVersion]:
    scope = readers.ReadScope(uuid.uuid4(), licence, as_of)
    return list(select_financial_versions(
        conn, scope, codes or (STOCK,), as_of=as_of, window=readers.FinancialWindow(**window)
    ))


def _facts(versions: list[readers.FinancialVersion]) -> list[tuple[dt.date, Decimal | None, bool]]:
    return [(v.period_end, v.values["net_profit"].value, v.is_restated) for v in versions]


def _craft(
    conn: Connection, licence: uuid.UUID, day: dt.date = SECOND_DAY, **parts: dict[str, Any]
) -> None:
    """One income version of the third quarter under ``licence`` with one condition broken."""
    batch_id, receipt_id, committed = uuid.uuid4(), uuid.uuid4(), _obtained(day)
    ledger = {
        "source": "mairui", "source_licence_id": licence, "batch_id": batch_id,
        "dataset": "financial_report", "window_start": day, "window_end": day,
    }
    conn.execute(reader_ingest_batches.insert().values(
        **{**ledger, "registered_at": committed - 6 * MINUTE, **parts.get("batch", {})}
    ))
    conn.execute(reader_ingest_receipts.insert().values(**{
        **ledger, "receipt_id": receipt_id, "endpoint_template": receipts.ENDPOINT_TEMPLATE,
        "subject": STOCK, "requested_at": committed - 6 * MINUTE,
        "received_at": committed - 5 * MINUTE, "result": "ok", "raw_hash": "ab" * 32,
        "normalization_version": "fixture", "committed_at": committed, **parts.get("receipt", {}),
    }))
    conn.execute(financial_report_versions.insert().values(**{
        "source": "mairui", "source_licence_id": licence, "revision": 1, "batch_id": batch_id,
        "receipt_id": receipt_id, "id": uuid.uuid4(), "code": STOCK,
        "issuer_id": "hsstock:999991.SH", "security_class": "hsstock", "report_type": "income",
        "report_period": "q3", "period_end": Q3, "announce_date": DISCLOSED,
        "is_restated": False, "currency": "CNY", "amount_unit": "yuan",
        "payload": {"gsmgsyzzdjlr": "77"}, "payload_hash": "cd" * 32,
        "observation_key": "crafted", "first_seen_at": committed - 5 * MINUTE,
        "fetched_at": committed - 5 * MINUTE, "ingested_at": committed,
        "available_from": committed, **parts.get("version", {}),
    }))


def test_each_period_reads_only_once_its_own_evidence_is_in(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    announces = {DISCLOSED, LAST_DISCLOSED}
    with isolated_pg.connect() as conn:
        # Days beyond the calendar do not move an announcement's opening.
        assert readers._financial_openings(conn, announces, READY + 5 * DAY) == (
            readers._financial_openings(conn, announces, READY)
        )
        both = _select(conn, evidence.licence, READY)
        assert _facts(both) == [(Q3, Decimal("100"), False), (LAST_Q3, Decimal("80"), False)]
        assert [v.announce_date for v in both] == [DISCLOSED, LAST_DISCLOSED]
        assert [v.available_at for v in both] == [_obtained(SECOND_DAY), _obtained(FIRST_DAY)]
        # Between the two responses only last year's value had been obtained.
        assert _facts(_select(conn, evidence.licence, BETWEEN)) == [(LAST_Q3, Decimal("80"), False)]
        # A second before a receipt was committed, its version was not readable yet.
        first, second = _obtained(FIRST_DAY), _obtained(SECOND_DAY)
        assert _select(conn, evidence.licence, first - JUST_BEFORE) == []
        assert _facts(_select(conn, evidence.licence, first)) == [(LAST_Q3, Decimal("80"), False)]
        assert _facts(_select(conn, evidence.licence, second - JUST_BEFORE)) == [
            (LAST_Q3, Decimal("80"), False),
        ]


def test_only_the_owner_s_rows_of_the_asked_period_are_read(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.begin() as conn:
        _, stranger = _owner(conn)
    with isolated_pg.connect() as conn:
        assert _select(conn, stranger, READY) == []
        assert _select(conn, None, READY) == []
        assert _select(conn, evidence.licence, READY, OTHER) == []
        assert _select(conn, evidence.licence, READY, periods=("fy",)) == []
        assert _facts(_select(conn, evidence.licence, READY, period_end=dt.date(2025, 12, 31))) == [
            (LAST_Q3, Decimal("80"), False),
        ]


def test_a_later_disclosure_replaces_the_value_from_its_own_evidence_on(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.begin() as conn:
        receipts.record_income_receipt(
            conn, licence_id=evidence.licence, code=STOCK,
            body=_body(_row(Q3, LATER_DISCLOSED, "101")), **_times(THIRD_DAY),
        )
    later = _obtained(THIRD_DAY)
    with isolated_pg.connect() as conn:
        assert _facts(_select(conn, evidence.licence, READY)) == [
            (Q3, Decimal("101"), True),
            (LAST_Q3, Decimal("80"), False),
        ]
        assert _select(conn, evidence.licence, READY)[0].available_at == later
        # Until that disclosure was obtained, the earlier version was what the owner could see.
        assert _facts(_select(conn, evidence.licence, later - JUST_BEFORE)) == [
            (Q3, Decimal("100"), False),
            (LAST_Q3, Decimal("80"), False),
        ]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ({}, [(Q3, Decimal("77"), False)]),
        ({"receipt": {"subject": OTHER}}, []),
        ({"receipt": {"endpoint_template": "/hsstock/financial/balance/{code}"}}, []),
        ({"receipt": {"result": "failed"}}, []),
        ({"receipt": {"committed_at": None}}, []),
        ({"batch": {"dataset": "fund_flow"}}, []),
        ({"version": {"currency": "HKD"}}, [(Q3, None, False)]),
    ],
    ids=[
        "control", "another_security", "another_statement", "failed_receipt",
        "uncommitted_receipt", "another_batch_dataset", "another_currency",
    ],
)
def test_versions_backed_by_another_receipt_or_unit_stay_unread(
    isolated_pg: Engine, market: Engine,
    parts: dict[str, Any], expected: list[tuple[dt.date, Decimal | None, bool]],
) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _craft(conn, lid, **parts)
    with isolated_pg.connect() as conn:
        assert _facts(_select(conn, lid, READY)) == expected


def test_two_issuers_of_one_period_are_a_conflict(isolated_pg: Engine, market: Engine) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        _craft(conn, lid)
        _craft(conn, lid, THIRD_DAY, version={"issuer_id": "another-issuer"})
    with isolated_pg.connect() as conn:
        assert _select(conn, lid, READY) == []


def test_a_missing_amount_leaves_the_value_empty(isolated_pg: Engine, market: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, lid = _owner(conn)
        receipts.record_income_receipt(
            conn, licence_id=lid, code=STOCK,
            body=_body(
                _row(LAST_Q3, LAST_DISCLOSED, "-"),
                {"jzrq": Q3.isoformat(), "plrq": DISCLOSED.isoformat()},
            ),
            **_times(SECOND_DAY),
        )
    with isolated_pg.connect() as conn:
        # The vendor sent no amount: the period is readable, its value stays empty. Both rows
        # come from one response, so the selector does not order them.
        assert sorted(_facts(_select(conn, lid, READY)), reverse=True) == [
            (Q3, None, False), (LAST_Q3, None, False),
        ]


def test_without_the_reader_tables_or_their_columns_nothing_is_read(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    # A database that predates a reader table, or lacks one of its columns, reads nothing.
    with isolated_pg.begin() as conn:
        conn.execute(text("DROP TABLE market.reader_ingest_receipts CASCADE"))
        conn.execute(text("CREATE TABLE market.reader_ingest_receipts (source text)"))
    with isolated_pg.connect() as conn:
        assert _select(conn, evidence.licence, READY) == []
    with isolated_pg.begin() as conn:
        conn.execute(text(
            "DROP TABLE market.financial_report_versions, market.reader_ingest_receipts, "
            "market.reader_ingest_batches"
        ))
    with isolated_pg.connect() as conn:
        assert _select(conn, evidence.licence, READY) == []


def test_financial_result_names_a_version_conflict_and_keeps_the_base(
    isolated_pg: Engine, market: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.begin() as conn:
        _, lid = _owner(conn)
        receipts.record_income_receipt(
            conn, licence_id=lid, code=STOCK, body=_body(_row(Q3, DISCLOSED, "100")),
            **_times(SECOND_DAY),
        )
    scope = readers.ReadScope(evidence.owner, lid, READY)
    with isolated_pg.connect() as conn:
        rows = _select(conn, lid, READY)
        [base] = readers._unavailable(conn, scope, (STOCK,), "financials", READY).values()
        announced = dt.date(2026, 10, 26)
        conflict = readers._financial_result(
            base, scope, [*rows, replace(rows[0], version_id="another-version")],
            {DISCLOSED: _obtained(SECOND_DAY)}, readers.FinancialWindow(), READY,
        )
        # Two versions of one period that cannot be ordered consume its slot.
        assert (conflict.items, conflict.gaps) == (
            (), (readers.ReadGap(f"financials.{Q3}", GapReason.NO_SOURCE, "财报版本冲突"),),
        )
        unopened = readers._financial_result(
            base, scope, rows, {announced: _obtained(SECOND_DAY)}, readers.FinancialWindow(), READY
        )
        assert unopened is base


def test_read_financials_projects_the_periods_and_names_what_is_missing(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.connect() as conn:
        reads = readers.read_financials(
            conn, readers.ReadScope(evidence.owner, evidence.licence, READY), [STOCK, UNKNOWN],
            as_of=READY, window=readers.FinancialWindow(limit=1),
        )
    stock = reads[STOCK]
    assert (stock.coverage, stock.status, stock.reason) == (
        "partial", DataStatus.PARTIAL, GapReason.NO_SOURCE,
    )
    [item] = stock.items
    assert (item.period_end, item.report_period, item.announce_date, item.available_from) == (
        Q3, ReportPeriod.Q3, DISCLOSED, dt.date(2026, 10, 28),
    )
    # Both periods of the pair are visible, so the comparison figure is a qualified number.
    assert (item.is_restated, item.net_profit, item.net_profit_yoy_pct, item.revenue) == (
        False, Decimal("100"), Decimal("25"), None,
    )
    # Each field without a qualified number is named.
    assert [gap.key for gap in stock.gaps] == [
        f"financials.{Q3}.{name}"
        for name in readers._FINANCIAL_UNITS
        if name not in {"net_profit", "net_profit_yoy_pct"}
    ]
    assert {gap.message for gap in stock.gaps} == {"缺少合格数值"}
    assert stock.data_as_of == _obtained(SECOND_DAY)
    assert [(p.provider, p.endpoint, p.fetched_at, p.licence_id) for p in stock.provenance] == [
        (DataProvider.MAIRUI, None, _times(SECOND_DAY)["received_at"], evidence.licence)
    ]
    assert stock.provenance[0].evidence_id == item.value_evidence["net_profit"].version_id
    assert (reads[UNKNOWN].coverage, reads[UNKNOWN].items) == ("unavailable", ())
    [projected] = project_read(stock, FinancialPeriodShape)["items"]
    assert (projected["period_end"], projected["net_profit"], projected["net_profit_yoy_pct"]) == (
        "2026-09-30", "100", "25",
    )


def _scalars(
    conn: Connection, owner: uuid.UUID, licence: uuid.UUID, as_of: dt.datetime, *codes: str
) -> dict[str, list[dict[str, Any]]]:
    return latest_np_yoy_scalars(conn, owner, licence, codes or (STOCK,), as_of=as_of)


def _dimension(
    conn: Connection, items: list[dict[str, Any]], cutoff: dt.datetime
) -> tuple[Any, str | None, dt.datetime | None, list[dict[str, str]], dict[str, Any]]:
    """The daily-report scalar reader, with the catalog entry this feature declares."""
    return dimensions.scalar(
        conn,
        {
            "cutoff": cutoff,
            "day": cutoff.astimezone(readers.BEIJING).date(),
            "registry": {"f.np_yoy_latest": {"unit": "pct"}},
            "scalars": items,
        },
        "f.np_yoy_latest",
    )


def test_the_latest_figure_carries_both_periods_and_their_provenance(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.connect() as conn:
        versions = {v.period_end: v for v in _select(conn, evidence.licence, READY)}
        [item] = _scalars(conn, evidence.owner, evidence.licence, READY)[STOCK]
        value, unit, at, gaps, basis = _dimension(conn, [item], READY)
    current, prior = versions[Q3], versions[LAST_Q3]
    figure = current.values["net_profit_yoy_pct"]
    assert (figure.value, figure.unit) == (Decimal("25"), "pct")
    assert figure.dependency_available_at == (current.available_at, prior.available_at)
    assert (item["feature_key"], item["key"], item["unit"], item["value"]) == (
        "f.np_yoy_latest", "f.np_yoy_latest", "pct", "25",
    )
    assert item["basis"] == {
        "period": Q3.isoformat(),
        "plrq": DISCLOSED.isoformat(),
        "versions": [current.version_id, prior.version_id],
        "pit_basis": "next_trading_day(plrq) 09:30",
        "calc_version": "np-yoy-pit-v1",
        "first_seen_at": max(current.first_seen_at, prior.first_seen_at).isoformat(),
        "available_from": max(current.available_at, prior.available_at).isoformat(),
    }
    assert item["available_at"] == item["basis"]["available_from"]
    # The report reader proves the seven keys and returns the figure without a gap.
    assert (value, unit, gaps, basis) == ("25", "pct", [], item["basis"])
    assert at is not None


def test_a_missing_or_non_positive_prior_period_is_an_upstream_null(
    isolated_pg: Engine, market: Engine
) -> None:
    with isolated_pg.begin() as conn:
        owner, lid = _owner(conn)
        # This security has only this year's period: no prior period was ever obtained.
        receipts.record_income_receipt(
            conn, licence_id=lid, code=OTHER, body=_body(_row(Q3, DISCLOSED, "100")),
            **_times(SECOND_DAY),
        )
        # This one's prior period reported no profit at all.
        receipts.record_income_receipt(
            conn, licence_id=lid, code=STOCK,
            body=_body(_row(LAST_Q3, LAST_DISCLOSED, "0"), _row(Q3, DISCLOSED, "100")),
            **_times(THIRD_DAY),
        )
    with isolated_pg.connect() as conn:
        items = latest_np_yoy_scalars(conn, owner, lid, (STOCK, OTHER), as_of=READY)
        _, _, _, missing_gaps, _ = _dimension(conn, items[OTHER], READY)
        _, _, _, zero_gaps, _ = _dimension(conn, items[STOCK], READY)
    required = {
        "period", "plrq", "versions", "pit_basis", "calc_version", "first_seen_at", "available_from",
    }
    for item, reason in (
        (items[OTHER][0], "prior_period_unavailable"),
        (items[STOCK][0], "prior_net_profit_not_positive"),
    ):
        assert item["value"] is None and item["basis"]["null_reason"] == reason
        # The provenance stays complete, so the report names the upstream reason.
        assert required <= item["basis"].keys()
        assert all(item["basis"][key] for key in required)
    assert [gap["message"] for gap in missing_gaps] == ["六维事实缺口：upstream_null_reason"]
    assert [gap["message"] for gap in zero_gaps] == ["六维事实缺口：upstream_null_reason"]


def test_a_statement_captured_after_the_report_window_stays_out_of_it(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    late = dt.datetime(2026, 11, 30, 10, tzinfo=UTC)  # 18:00 Beijing, after the 17:30 window
    with isolated_pg.begin() as conn:
        receipts.record_income_receipt(
            conn, licence_id=evidence.licence, code=OTHER,
            body=_body(_row(LAST_Q3, LAST_DISCLOSED, "80"), _row(Q3, DISCLOSED, "100")),
            requested_at=late, received_at=late + MINUTE, ingested_at=late + 6 * MINUTE,
        )
    window = dt.datetime.combine(dt.date(2026, 11, 30), dt.time(17, 30), readers.BEIJING)
    with isolated_pg.connect() as conn:
        assert _scalars(conn, evidence.owner, evidence.licence, window, OTHER) == {}
        later = _scalars(
            conn, evidence.owner, evidence.licence, window + dt.timedelta(hours=2), OTHER
        )
    assert [item["value"] for item in later[OTHER]] == ["25"]


def test_a_later_disclosure_replaces_the_figure_from_its_own_evidence_on(
    isolated_pg: Engine, evidence: SimpleNamespace
) -> None:
    with isolated_pg.begin() as conn:
        receipts.record_income_receipt(
            conn, licence_id=evidence.licence, code=STOCK,
            body=_body(_row(Q3, LATER_DISCLOSED, "101")), **_times(THIRD_DAY),
        )
    with isolated_pg.connect() as conn:
        [item] = _scalars(conn, evidence.owner, evidence.licence, READY)[STOCK]
    # The restated current period replaces the figure; the prior period stays as it was.
    assert item["value"] == "26.25"
    assert item["basis"]["plrq"] == LATER_DISCLOSED.isoformat()
