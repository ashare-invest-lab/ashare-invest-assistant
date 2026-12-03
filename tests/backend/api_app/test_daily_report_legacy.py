"""Offline coverage of the public read projection for archived daily reports."""

from __future__ import annotations

import datetime as dt
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

pytestmark = pytest.mark.unit


def test_daily_report_projects_legacy_account_without_cash(backend, make_client, make_settings, monkeypatch):
    from app.auth import deps

    day = dt.date(2026, 10, 30)
    generated = dt.datetime(2026, 10, 30, 10, tzinfo=dt.UTC)
    existing_gap = {"key": "market", "reason": "no_source", "message": "Synthetic market gap"}
    archived = {
        "date": day.isoformat(),
        "generated_at": generated.isoformat(),
        "account_id": str(UUID(int=2)),
        "market": {"regime": None, "regime_position_range": None, "breadth": None, "summary": []},
        "account": {"total_assets": "125.00", "position_pct": None, "pnl_day": None, "position_vs_regime": None},
        "reconciliation": {"status": "not_imported", "as_of": None, "diff_count": 0, "important_count": 0},
        "stocks": [],
        "pending": {"plan_drafts": 0, "active_reasons": 0},
        "explanation": {"source": "template", "text": "Synthetic report", "llm_call_id": None},
        "evidence": [],
        "data_status": "unavailable",
        "data_as_of": None,
        "gaps": [existing_gap],
    }
    frozen = deepcopy(archived)
    row = SimpleNamespace(body=archived, generated_at=generated)
    execute = Mock(return_value=SimpleNamespace(first=lambda: row))
    connection = SimpleNamespace(execute=execute)

    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: SimpleNamespace(user_id=UUID(int=1)))
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: SimpleNamespace(connect=lambda: nullcontext(connection)))
    response = make_client(app=app).get(f"/api/v1/daily-reports/{day.isoformat()}")

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["date"] == day.isoformat()
    assert report["account_id"] == frozen["account_id"]
    assert report["account"] is None
    assert report["gaps"][:1] == frozen["gaps"]
    assert [(gap["key"], gap["reason"]) for gap in report["gaps"][1:]] == [("account", "no_source")]
    assert archived == frozen
    execute.assert_called_once()
    assert execute.call_args.args[0].is_select


@pytest.mark.parametrize(
    "wire",
    [{}, {"amount": None, "close_trade_date": None},
     {"amount": "0.0000", "close_trade_date": "2026-10-30"}],
)
def test_frozen_stock_reader_preserves_only_known_fields(wire):
    from pydantic import TypeAdapter, ValidationError

    from app.api.v1.daily_reports import router
    from app.reports.models import Stock

    base = dict(
        security_code="999991.SH", name="Synthetic", close=None, change_pct=None,
        data_status="unavailable", max_risk_level=None, suggestion_id=None, suggestion=None,
        change_from_previous=None, change_fields=[], highlights=[], invalidation=[], next_watch=[],
    )
    detail = next(route for route in router.routes if route.path.endswith("/{date}"))
    stocks = TypeAdapter(detail.response_model.model_fields["stocks"].annotation)
    original = Stock.model_validate(base).model_dump(mode="json")
    row = {**original, **wire}
    assert stocks.dump_python(stocks.validate_python([row]), mode="json") == [row]
    if wire:
        with pytest.raises(ValidationError):
            Stock.model_validate(row)
    for bad in ({"future_field": 1}, {"amount": "NaN"}, {"close_trade_date": "not-a-date"}):
        with pytest.raises(ValidationError):
            stocks.validate_python([{**row, **bad}])
    with pytest.raises(ValidationError):
        stocks.validate_python([{**original, "amount": None}])


@pytest.mark.parametrize("bad", [{}, {"future_field": 1}, {"amount": "NaN"}])
def test_removed_stock_from_forward_archive_keeps_old_writer_shape(bad):
    from pydantic import ValidationError

    from app.reports.comparison import apply

    day = dt.date(2026, 10, 30)
    archived = {
        "security_code": "999991.SH", "name": "Synthetic", "amount": "0.0000",
        "close_trade_date": day.isoformat(), "close": "5.00", "change_pct": None,
        "data_status": "partial", "max_risk_level": None, "suggestion_id": None, "suggestion": None,
        "change_from_previous": None, "change_fields": [], "highlights": [], "invalidation": [],
        "next_watch": [], **bad,
    }
    frozen = deepcopy(archived)
    conn = Mock()
    conn.execute.side_effect = [
        Mock(scalar_one_or_none=lambda: day),
        Mock(scalar_one_or_none=lambda: {"stocks": [archived]}),
    ]
    rows = []
    if bad:
        with pytest.raises(ValidationError):
            apply(conn, UUID(int=1), day + dt.timedelta(days=1), rows)
        assert rows == []
        assert archived == frozen
        return
    assert apply(conn, UUID(int=1), day + dt.timedelta(days=1), rows)
    assert len(rows) == 1
    assert rows[0]["change_from_previous"] == "removed"
    assert "amount" not in rows[0] and "close_trade_date" not in rows[0]
    assert archived == frozen
