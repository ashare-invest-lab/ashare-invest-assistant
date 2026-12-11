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
    assert report["gaps"][-1]["message"] == "缺少可核的账户估值依据。"
    assert archived == frozen
    execute.assert_called_once()
    assert execute.call_args.args[0].is_select

    # A specific account valuation reason survives. A day-P&L-only gap still needs a
    # neutral explanation for withholding cash and NAV. Never infer the archive's age.
    for key in ("account", "account.cash", "account.total_assets", "account.pnl_day"):
        specific = {"key": key, "reason": "user_input_missing", "message": "合成缺因"}
        archived["gaps"] = [existing_gap, specific]
        before = deepcopy(archived)
        result = make_client(app=app).get(f"/api/v1/daily-reports/{day.isoformat()}")
        assert result.status_code == 200
        assert result.json()["account"] is None
        expected = before["gaps"].copy()
        if key == "account.pnl_day":
            expected.append(
                {"key": "account", "reason": "no_source", "message": "缺少可核的账户估值依据。"}
            )
        assert result.json()["gaps"] == expected
        assert archived == before


DAILY_BAR_ISSUE_CASES = [
    ("daily_bars_missing:999991.SH", "截止前缺少当日已确认收盘日线。"),
    ("daily_bars_after_asof:999992.SH", "当日收盘日线晚于截止时间到达，未纳入本期分析。"),
    ("daily_bars_not_final:999993.SH", "截止前当日日线尚未确认为收盘终值，未纳入本期分析。"),
    ("daily_bars_not_ready", "截止前本人当日收盘日线尚未就绪。"),
]


def _synthetic_archived_report(
    day: dt.date, generated: dt.datetime, gaps: list[dict[str, str]]
) -> dict[str, object]:
    return {
        "date": day.isoformat(),
        "generated_at": generated.isoformat(),
        "account_id": str(UUID(int=2)),
        "market": {"regime": None, "regime_position_range": None, "breadth": None, "summary": []},
        "account": None,
        "reconciliation": {
            "status": "not_imported",
            "as_of": None,
            "diff_count": 0,
            "important_count": 0,
        },
        "stocks": [],
        "pending": {"plan_drafts": 0, "active_reasons": 0},
        "explanation": {"source": "template", "text": "Synthetic report", "llm_call_id": None},
        "evidence": [],
        "data_status": "unavailable",
        "data_as_of": None,
        "gaps": gaps,
    }


@pytest.mark.parametrize(("issue", "expected"), DAILY_BAR_ISSUE_CASES)
def test_pipeline_gap_message_maps_daily_bar_issues(backend, issue: str, expected: str) -> None:
    from app.reports.service import pipeline_gap_message

    assert pipeline_gap_message(issue) == expected


@pytest.mark.parametrize(
    "issue",
    [
        "active_instances_missing",
        "version_unavailable",
        "runtime_lifecycle_blocked:999994.SH",
        "daily_bar_conflict:999995.SH:2026-11-30",
        "daily_bars_not_ready:999991.SH",
        "daily_bars_missing",
        "",
    ],
)
def test_pipeline_gap_message_keeps_strategy_copy_for_non_daily_bar_issues(
    backend, issue: str
) -> None:
    from app.reports.service import LEGACY_STRATEGY_GAP_MESSAGE, pipeline_gap_message

    assert pipeline_gap_message(issue) == LEGACY_STRATEGY_GAP_MESSAGE


@pytest.mark.parametrize(("issue", "expected"), DAILY_BAR_ISSUE_CASES)
@pytest.mark.parametrize(
    "now",
    [
        dt.datetime(2026, 10, 30, 9, 30, tzinfo=dt.UTC),
        dt.datetime(2026, 10, 30, 17, 30, tzinfo=dt.timezone(dt.timedelta(hours=8))),
    ],
)
def test_report_build_writes_daily_bar_and_strategy_gap_messages(
    backend, monkeypatch, issue: str, expected: str, now: dt.datetime
) -> None:
    from app.aggregates import reconciliation
    from app.marketdata import daily_snapshot
    from app.reports import close_limits, index_regime, market_close, service

    day = dt.date(2026, 10, 30)
    owner = UUID(int=1)
    inserted: dict[str, object] = {}
    final_status: list[str] = []

    def execute(stmt, _params=None):
        sql = str(stmt)
        if "pg_advisory_xact_lock" in sql:
            return SimpleNamespace()
        if "watchlist_items" in sql:
            return SimpleNamespace(scalars=list)
        if "securities" in sql:
            return []
        if "pipeline_runs" in sql:
            return SimpleNamespace(
                scalar_one_or_none=lambda: {"issues": [issue, "active_instances_missing"]}
            )
        if "plan_drafts" in sql or "non_executable_reasons" in sql:
            return SimpleNamespace(scalar_one=lambda: 0)
        if "max(" in sql and "daily_reports.revision" in sql:
            return SimpleNamespace(scalar_one=lambda: 0)
        if "INSERT INTO" in sql and "daily_reports" in sql:
            inserted.update(stmt.compile().params)
            return SimpleNamespace()
        if "UPDATE" in sql and "daily_reports" in sql:
            final_status.append(str(stmt.compile().params["status"]))
            return SimpleNamespace()
        if "daily_reports" in sql:
            return SimpleNamespace(first=lambda: None)
        raise AssertionError(f"unexpected SQL: {sql}")

    monkeypatch.setattr(service, "select_account", lambda _c, _u, _a: None)
    monkeypatch.setattr(
        reconciliation,
        "read",
        lambda _c, _i, _n: {
            "status": "not_imported",
            "as_of": None,
            "diff_count": 0,
            "important_count": 0,
        },
    )
    monkeypatch.setattr(daily_snapshot, "active_licence_id", lambda _c, _u, _n: None)
    monkeypatch.setattr(index_regime, "read", lambda _c, _l, _d, _t: index_regime.IndexRegime())
    monkeypatch.setattr(close_limits, "read", lambda *_a, **_kw: {})
    monkeypatch.setattr(service, "apply_comparison", lambda _c, _u, _d, _s: False)
    monkeypatch.setattr(market_close, "freeze", lambda _c, _u, _d, _n: None)

    service.build(SimpleNamespace(execute=execute), owner, day, now)

    assert final_status == ["partial"]
    by_key = {gap["key"]: gap["message"] for gap in inserted["body"]["gaps"]}
    assert by_key[f"pipeline.{issue}"] == expected
    assert by_key["pipeline.active_instances_missing"] == service.LEGACY_STRATEGY_GAP_MESSAGE
    assert inserted["gaps"] == inserted["body"]["gaps"]


@pytest.mark.parametrize(("issue", "expected"), DAILY_BAR_ISSUE_CASES)
@pytest.mark.parametrize(
    "generated",
    [
        dt.datetime(2026, 10, 30, 9, 30, tzinfo=dt.UTC),
        dt.datetime(2026, 10, 30, 17, 30, tzinfo=dt.timezone(dt.timedelta(hours=8))),
    ],
)
def test_daily_report_projects_legacy_daily_bar_pipeline_gaps_without_mutating_archive(
    backend, make_client, make_settings, monkeypatch, issue: str, expected: str, generated: dt.datetime
) -> None:
    from app.api.v1.daily_reports import project_legacy_pipeline_gaps
    from app.auth import deps
    from app.reports.service import LEGACY_STRATEGY_GAP_MESSAGE

    day = dt.date(2026, 10, 30)
    target_gap = {"key": f"pipeline.{issue}", "reason": "no_source", "message": LEGACY_STRATEGY_GAP_MESSAGE}
    strategy_gap = {
        "key": "pipeline.active_instances_missing",
        "reason": "no_source",
        "message": LEGACY_STRATEGY_GAP_MESSAGE,
    }
    archived = _synthetic_archived_report(day, generated, [target_gap, strategy_gap])
    frozen = deepcopy(archived)
    row = SimpleNamespace(body=archived, generated_at=generated)
    execute = Mock(return_value=SimpleNamespace(first=lambda: row))
    connection = SimpleNamespace(execute=execute)

    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: SimpleNamespace(user_id=UUID(int=1)))
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: SimpleNamespace(connect=lambda: nullcontext(connection)))
    response = make_client(app=app).get(f"/api/v1/daily-reports/{day.isoformat()}")

    assert response.status_code == 200, response.text
    assert response.json()["gaps"] == [
        {"key": f"pipeline.{issue}", "reason": "no_source", "message": expected},
        strategy_gap,
    ]
    assert archived == frozen
    assert target_gap["message"] == LEGACY_STRATEGY_GAP_MESSAGE
    execute.assert_called_once()
    assert execute.call_args.args[0].is_select

    projected = project_legacy_pipeline_gaps([target_gap, strategy_gap])
    assert projected[0] is not target_gap
    assert projected[0]["message"] == expected
    assert projected[1] is strategy_gap
    assert archived == frozen


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("pipeline.daily_bars_missing:999991.SH", "自定义日线缺失说明"),
        ("pipeline.daily_bars_after_asof:999992.SH", "自定义日线晚到说明"),
        ("pipeline.daily_bars_not_final:999993.SH", "自定义日线未终值说明"),
        ("pipeline.daily_bars_not_ready", "自定义日线未就绪说明"),
        ("pipeline.active_instances_missing", "策略装配缺口；未填造置信度、止损或正式卡批准。"),
        ("pipeline.daily_bar_conflict:999994.SH:2026-10-30", "策略装配缺口；未填造置信度、止损或正式卡批准。"),
        ("pipeline.daily_bars_not_ready:999991.SH", "策略装配缺口；未填造置信度、止损或正式卡批准。"),
        ("market", "策略装配缺口；未填造置信度、止损或正式卡批准。"),
    ],
)
def test_daily_report_rejects_misprojection_for_custom_and_strategy_gaps(
    backend, make_client, make_settings, monkeypatch, key: str, message: str
) -> None:
    from app.auth import deps

    day = dt.date(2026, 10, 30)
    generated = dt.datetime(2026, 10, 30, 10, tzinfo=dt.UTC)
    original_gap = {"key": key, "reason": "no_source", "message": message}
    archived = _synthetic_archived_report(day, generated, [original_gap])
    frozen = deepcopy(archived)
    row = SimpleNamespace(body=archived, generated_at=generated)
    execute = Mock(return_value=SimpleNamespace(first=lambda: row))
    connection = SimpleNamespace(execute=execute)

    app = backend.main.create_app(make_settings())
    monkeypatch.setitem(app.dependency_overrides, deps.current_auth, lambda: SimpleNamespace(user_id=UUID(int=1)))
    monkeypatch.setitem(app.dependency_overrides, deps.get_engine, lambda: SimpleNamespace(connect=lambda: nullcontext(connection)))
    response = make_client(app=app).get(f"/api/v1/daily-reports/{day.isoformat()}")

    assert response.status_code == 200, response.text
    assert response.json()["gaps"] == [original_gap]
    assert archived == frozen
    execute.assert_called_once()
    assert execute.call_args.args[0].is_select


def test_project_legacy_pipeline_gaps_handles_empty_and_malformed_entries(backend) -> None:
    from app.api.v1.daily_reports import project_legacy_pipeline_gaps

    assert project_legacy_pipeline_gaps([]) == []
    malformed = [{"key": None, "reason": "no_source", "message": "策略装配缺口；未填造置信度、止损或正式卡批准。"}]
    frozen = deepcopy(malformed)
    projected = project_legacy_pipeline_gaps(malformed)
    assert projected == frozen
    assert projected[0] is malformed[0]
