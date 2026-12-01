"""Fictional account reconciliation with an in-memory connection and ASGI routes."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import json
from collections.abc import Sequence
from contextlib import nullcontext
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.aggregates import reconciliation
from app.api.v1 import aggregates, daily_reports
from app.auth import deps
from app.domain import portfolio as pf
from app.importing import pipeline

pytestmark = pytest.mark.unit

OWNER = UUID(int=601)
ACCOUNT = UUID(int=602)
SNAPSHOT = UUID(int=603)
AT = dt.datetime(2026, 11, 18, 10, tzinfo=dt.UTC)
PRIVATE_CODE = "FICTIONAL-CODE"
PRIVATE_NAME = "Fictional Security"
PRIVATE_AMOUNT = "98127.34"
PRIVATE_HOLDER = "FICTIONAL-HOLDER"


def read_connection(status: str | None = None, items: Sequence[SimpleNamespace] = ()) -> Mock:
    conn = Mock()
    conn.execute.side_effect = [
        Mock(
            first=Mock(
                return_value=None
                if status is None
                else SimpleNamespace(id=UUID(int=604), status=status, created_at=AT)
            )
        ),
        Mock(all=Mock(return_value=items)),
    ]
    return conn


@pytest.mark.parametrize("account", [None, ACCOUNT])
def test_no_visible_run(account: UUID | None) -> None:
    conn = read_connection()
    result = reconciliation.read(conn, account, AT)
    assert result == {
        "status": "not_imported",
        "as_of": None,
        "diff_count": 0,
        "important_count": 0,
        "items": [],
        "diff_types": [],
    }
    assert conn.execute.call_count == int(account is not None)


def run_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    lots: dict[str, pf.Lot] | None,
    broker: dict[str, tuple[Decimal, Decimal | None]],
    ours_cash: Decimal | None,
    broker_cash: Decimal | None,
    chain_breaks: int = 0,
) -> tuple[str, list[SimpleNamespace]]:
    if lots is not None:
        monkeypatch.setattr(pipeline, "ledger_entries", lambda *_: [object()])
        monkeypatch.setattr(pf, "replay", lambda _: lots)
    monkeypatch.setattr(pipeline, "last_cash_balance", lambda *_: ours_cash)
    monkeypatch.setattr(pipeline, "_chain_breaks", lambda *_: chain_breaks)
    conn = MagicMock()
    conn.execute.return_value.one.return_value = SimpleNamespace(cash_balance=broker_cash)
    conn.execute.return_value.mappings.return_value = [
        {"security_code": code, "quantity": qty, "broker_cost_price": cost}
        for code, (qty, cost) in broker.items()
    ]
    recorded = pipeline.run_reconciliation(conn, ACCOUNT, SNAPSHOT, trigger="test")
    writes = [call for call in conn.execute.call_args_list if call.args[0].is_insert]
    run = writes[0].args[0].compile().params
    assert run["status"] == recorded["status"]
    rows = [
        SimpleNamespace(**row, name=PRIVATE_NAME, resolution=None)
        for row in (writes[1].args[1] if len(writes) == 2 else [])
    ]
    assert len(rows) == recorded["diff_count"]
    return run["status"], rows


def test_snapshot_without_ledger_stays_not_imported(monkeypatch: pytest.MonkeyPatch) -> None:
    status, rows = run_pipeline(monkeypatch, None, {}, None, Decimal(PRIVATE_AMOUNT))
    assert (status, rows) == ("not_imported", [])
    result = reconciliation.read(read_connection(status, rows), ACCOUNT, AT)
    assert (result["status"], result["diff_count"], result["diff_types"]) == ("not_imported", 0, [])


def test_all_kinds_and_redacted_reconciliation_api(monkeypatch: pytest.MonkeyPatch) -> None:
    one, two = Decimal(1), Decimal(2)
    lots = {
        code: pf.Lot(qty=one, cost_total=one)
        for code in (PRIVATE_CODE, "FICTIONAL-Q2", "FICTIONAL-OURS", "FICTIONAL-COST")
    }
    broker = {
        PRIVATE_CODE: (two, one),
        "FICTIONAL-Q2": (two, one),
        "FICTIONAL-BROKER": (one, one),
        "FICTIONAL-COST": (one, two),
    }
    status, rows = run_pipeline(monkeypatch, lots, broker, Decimal(PRIVATE_AMOUNT), one, 3)
    assert status == "diff"
    rows[0].possible_causes.append(PRIVATE_HOLDER)
    rows.append(SimpleNamespace(**(vars(rows[0]) | {"resolution": {"closed": True}})))
    result = reconciliation.read(read_connection(status, rows), ACCOUNT, AT)
    assert (result["diff_count"], result["important_count"]) == (7, 4)

    expected = [
        {"kind": "cash_chain_break", "count": 1, "important": False},
        {"kind": "cash_gap", "count": 1, "important": False},
        {"kind": "cost_differs", "count": 1, "important": False},
        {"kind": "missing_in_broker", "count": 1, "important": True},
        {"kind": "missing_in_ours", "count": 1, "important": True},
        {"kind": "quantity_mismatch", "count": 2, "important": True},
    ]
    client = api_client(read_connection(status, rows))
    monkeypatch.setattr(aggregates.service, "select_account", lambda *_: ACCOUNT)
    response = client.get("/reconciliation")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "diff"
    assert payload["items"] == result["items"]
    assert PRIVATE_HOLDER in json.dumps(payload["items"])
    assert payload["diff_types"] == expected == result["diff_types"]
    assert sum(entry["count"] for entry in payload["diff_types"]) == result["diff_count"]
    encoded_types = json.dumps(payload["diff_types"])
    for private in (
        PRIVATE_CODE,
        PRIVATE_NAME,
        PRIVATE_AMOUNT,
        PRIVATE_HOLDER,
        str(ACCOUNT),
        "security_code",
    ):
        assert private not in encoded_types

    for row in rows:
        row.resolution = {"closed": True}
    resolved = reconciliation.read(read_connection(status, rows), ACCOUNT, AT)
    assert (resolved["status"], resolved["diff_count"], resolved["important_count"]) == (
        "diff",
        0,
        0,
    )
    assert resolved["diff_types"] == []


@pytest.mark.parametrize(
    ("broker_cost", "ours_cash", "broker_cash"),
    [("2", "8", "8"), (None, "8", "8"), ("2", None, "9"), ("2", "8", None)],
)
def test_matched_with_complete_or_incomplete_evidence(
    monkeypatch: pytest.MonkeyPatch,
    broker_cost: str | None,
    ours_cash: str | None,
    broker_cash: str | None,
) -> None:
    one = Decimal(1)
    status, rows = run_pipeline(
        monkeypatch,
        {PRIVATE_CODE: pf.Lot(qty=one, cost_total=Decimal(2))},
        {PRIVATE_CODE: (one, None if broker_cost is None else Decimal(broker_cost))},
        None if ours_cash is None else Decimal(ours_cash),
        None if broker_cash is None else Decimal(broker_cash),
    )
    assert (status, rows) == ("matched", [])
    result = reconciliation.read(read_connection(status, rows), ACCOUNT, AT)
    assert (result["status"], result["diff_count"], result["diff_types"]) == ("matched", 0, [])


def api_client(conn: Mock) -> TestClient:
    app = FastAPI()
    app.include_router(daily_reports.router)
    app.include_router(aggregates.router)
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=OWNER)
    app.dependency_overrides[deps.get_engine] = lambda: SimpleNamespace(
        connect=lambda: nullcontext(conn)
    )
    app.dependency_overrides[deps.get_settings] = lambda: SimpleNamespace(page_limit_default=20)
    return TestClient(app)


def test_legacy_archive_defaults_without_live_read_or_write() -> None:
    archived = {
        "date": str(AT.date()),
        "generated_at": AT.isoformat(),
        "account_id": str(ACCOUNT),
        "market": {"regime": None, "regime_position_range": None, "breadth": None, "summary": []},
        "account": None,
        "reconciliation": {
            "status": "diff",
            "as_of": AT.isoformat(),
            "diff_count": 1,
            "important_count": 1,
        },
        "stocks": [],
        "pending": {"plan_drafts": 0, "active_reasons": 0},
        "explanation": {"source": "template", "text": "Fictional", "llm_call_id": None},
        "evidence": [],
        "data_status": "unavailable",
        "data_as_of": None,
        "gaps": [],
    }
    before = deepcopy(archived)
    row = SimpleNamespace(body=archived, generated_at=AT, trade_date=AT.date())
    conn = Mock()
    conn.execute.return_value = Mock(first=Mock(return_value=row), all=Mock(return_value=[row]))
    client = api_client(conn)
    listing = client.get("/daily-reports")
    detail = client.get(f"/daily-reports/{AT.date()}")
    assert listing.status_code == detail.status_code == 200
    assert listing.json()["items"][0]["reconciliation_status"] == "diff"
    assert listing.json()["items"][0]["reconciliation"] == detail.json()["reconciliation"]
    projected = detail.json()["reconciliation"]
    assert dt.datetime.fromisoformat(projected.pop("as_of")) == AT
    assert projected == {"status": "diff", "diff_count": 1, "important_count": 1, "diff_types": []}
    assert archived == before
    assert conn.execute.call_count == 2
    for call in conn.execute.call_args_list:
        statement = call.args[0]
        assert statement.is_select
        assert "app.daily_reports" in str(statement)
        assert "reconciliation_runs" not in str(statement)
