"""T-B246 offline acceptance cases for the review-page backend.

依 #438@0ee067b4 §7.8.1 / RV-06 和 G-FIX-1128b2，trade_ids 冻结版本保存时点
（calculation_as_of）可见且尚未作废的本人成交 ID。
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from app.api.v1.reviews import ReviewCreate
from app.config_files import RiskControlsConfig
from app.feedback.plans import Facts, Plan, Trade
from app.reviews import service
from app.risk import rc1
from app.risk.evaluation import Inputs, assessed
from app.schemas.enums import EpistemicType
from app.signals.models import Stops
from app.suggestions.risk import RiskContext
from app.tracking.engine import BEIJING, close_at, due_date, evaluate

OWNER = uuid.UUID(int=246)
ACCOUNT = uuid.UUID(int=247)
CODE = "600000.SH"
AT = dt.datetime(2026, 1, 5, 16, tzinfo=BEIJING)


def risk_config() -> RiskControlsConfig:
    root = Path(__file__).resolve().parents[3]
    return RiskControlsConfig.model_validate(
        yaml.safe_load((root / "config/risk_controls.yaml").read_text())
    )


def _rc6_control(facts: Facts, config: RiskControlsConfig) -> dict[str, Any]:
    source = Inputs(
        ACCOUNT,
        RiskContext(
            observations={},
            regime=None,
            t_leg=None,
            sector_memberships=None,
            trade_action=None,
            plan_action=None,
            invalidated=None,
            plan_stop_loss=None,
        ),
        None,
        False,
        [],
        owner_id=OWNER,
        security_code=CODE,
        rc6=facts,
    )
    _, controls = assessed(
        config,
        source,
        action="hold",
        horizon="short",
        stops=Stops(stop_loss=None, take_profit=None, time_stop_days=None),
        at=AT,
    )
    return next(item for item in controls if item["control"] == "plan_violation")


def test_rv04_rc6_disconnected_checks_are_unknown_and_keep_all_gaps() -> None:
    facts = Facts(OWNER, ACCOUNT, CODE, (), (), AT, True)
    rc6_control = _rc6_control(facts, risk_config())
    assert rc6_control["state"] == "unknown"
    assert {item["key"] for item in rc6_control["gaps"]} >= {
        "plan_check_not_connected:held_after_invalidation",
        "plan_check_not_connected:buy_without_stop",
        "plan_check_not_connected:buy_during_wait",
    }


def test_rv04_unknown_rc6_is_not_projected_as_passed_or_ok() -> None:
    facts = Facts(OWNER, ACCOUNT, CODE, (), (), AT, True)
    rc6_control = _rc6_control(facts, risk_config())
    assert rc6_control["state"] == "unknown"
    assert rc6_control["state"] not in {"ok", "disabled"}
    # Candidate/reason projection must not treat this unknown control as passed.
    assert rc6_control["enabled"] is True


@pytest.fixture
def over_plan_facts() -> Facts:
    start = AT.replace(hour=9)
    executed = AT.replace(hour=10)
    plan = Plan(
        "synthetic-plan", OWNER, ACCOUNT, CODE, "buy", Decimal(100), start, None, start
    )
    trade = Trade(
        "synthetic-trade", OWNER, ACCOUNT, CODE, "buy", Decimal(200), executed, executed
    )
    return Facts(OWNER, ACCOUNT, CODE, (plan,), (trade,), AT, True)


def test_rv04_rc6_flag_with_disconnected_checks_is_triggered(
    over_plan_facts: Facts,
) -> None:
    control = _rc6_control(over_plan_facts, risk_config())
    assert control["enabled"] is True
    assert control["flags"]
    assert {gap["key"] for gap in control["gaps"]} == {
        "plan_check_not_connected:held_after_invalidation",
        "plan_check_not_connected:buy_without_stop",
        "plan_check_not_connected:buy_during_wait",
    }
    assert control["state"] == "triggered"


def test_rv04_disabled_rc6_has_no_gaps(over_plan_facts: Facts) -> None:
    config = risk_config()
    disabled = config.rc6_plan_violation.model_copy(update={"enabled": False})
    control = _rc6_control(
        over_plan_facts, config.model_copy(update={"rc6_plan_violation": disabled})
    )
    assert control["state"] == "disabled"
    assert control["gaps"] == []


def test_rv05_rc1_event_uses_observed_intraday_and_close_times() -> None:
    intraday_at = dt.datetime(2026, 1, 5, 10, 30, tzinfo=BEIJING)
    intraday = rc1.Facts(
        mode="intraday",
        observed_at=intraday_at,
        fetched_at=intraday_at,
        last=Decimal(9),
        ex_rights=False,
        calendar={intraday_at.date(): True},
    )
    flags, evidence, _ = rc1.assess(
        Stops(stop_loss=Decimal("9.5"), take_profit=None, time_stop_days=None),
        intraday,
        intraday_at,
    )
    event = next(item for item in evidence if item.key == "rc1.event_at:stop_loss")
    assert flags and event.value == intraday_at.isoformat()

    close_at_point = dt.datetime(2026, 1, 5, 15, tzinfo=BEIJING)
    close = rc1.Facts(
        mode="close",
        observed_at=close_at_point,
        fetched_at=close_at_point,
        low=Decimal(9),
        high=Decimal(11),
        ex_rights=False,
        calendar={close_at_point.date(): True},
    )
    _, evidence, _ = rc1.assess(
        Stops(stop_loss=Decimal("9.5"), take_profit=None, time_stop_days=None),
        close,
        dt.datetime(2026, 1, 5, 16, tzinfo=BEIJING),
    )
    event = next(item for item in evidence if item.key == "rc1.event_at:stop_loss")
    assert event.value == close_at_point.isoformat()


def test_rv05_tracking_exit_is_t1_close_and_t1_evidence_remains() -> None:
    created = dt.datetime(2026, 1, 1, 10, tzinfo=BEIJING)
    calendar = {
        dt.date(2026, 1, 1): True,
        dt.date(2026, 1, 2): True,
        dt.date(2026, 1, 3): True,
    }
    result = evaluate(
        conclusion={
            "strategy_version_id": uuid.UUID(int=1),
            "instance_id": uuid.UUID(int=2),
            "action": "hold",
            "security_code": CODE,
        },
        created=created,
        period=1,
        calendar=calendar,
        instrument={"bars": [], "factors": []},
        benchmark={"bars": []},
        factors=[],
        facts={"2026-01-02": {"is_suspended": None, "limit_locked_down": None}},
        forced_hold=None,
        now=dt.datetime(2026, 1, 2, 16, tzinfo=BEIJING),
        minutes=[],
    )
    due = due_date(created, 1, calendar)
    assert due is not None and result.exit_at == close_at(due)
    assert result.exit_at >= close_at(due)
    assert {item.key for item in result.evidence} >= {
        "t1.is_suspended",
        "t1.limit_locked_down",
    }
    assert {item.key for item in result.gaps} >= {
        "t1.is_suspended",
        "t1.limit_locked_down",
    }


def _trade(number: int, voided_at: dt.datetime | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.UUID(int=number),
        account_id=ACCOUNT,
        security_code=CODE,
        trade_date=dt.date(2026, 1, 2),
        side="buy",
        quantity=Decimal(10),
        net_amount=Decimal("-101.50"),
        traded_at=dt.datetime(2026, 1, 2, 10, tzinfo=dt.UTC),
        created_at=dt.datetime(2026, 1, 2, 10, tzinfo=dt.UTC),
        source="manual",
        import_batch_id=None,
        voided_at=voided_at,
        epistemic_type="execution",
        commission=Decimal("1.00"),
        stamp_tax=Decimal("0.00"),
        transfer_fee=Decimal("0.50"),
        other_fee=Decimal("0.00"),
    )


@pytest.mark.parametrize(
    ("cutoff_kwargs", "expected_cutoff"),
    [
        pytest.param(
            {"calculation_as_of": dt.datetime(2026, 1, 4)},
            dt.datetime(2026, 1, 4, tzinfo=dt.UTC),
            id="explicit-cutoff",
        ),
        pytest.param({}, AT, id="default-now"),
    ],
)
def test_rv06_trade_link_validation_uses_void_cutoff(
    monkeypatch: pytest.MonkeyPatch,
    cutoff_kwargs: dict[str, dt.datetime],
    expected_cutoff: dt.datetime,
) -> None:
    monkeypatch.setattr(service, "_now", lambda: AT)
    trade = _trade(11, None)
    conn = Mock()
    conn.execute.return_value.all.return_value = [trade]

    assert service._validate_links(
        conn,
        OWNER,
        plan_id=None,
        security_code=CODE,
        plan_version_ids=[],
        trade_ids=[trade.id],
        **cutoff_kwargs,
    ) == (CODE, None)

    compiled = conn.execute.call_args.args[0].compile()
    column = "app.trades.voided_at"
    assert f"AND ({column} IS NULL OR {column} > :voided_at_1)" in str(compiled)
    assert compiled.params["voided_at_1"] == expected_cutoff


@pytest.mark.parametrize(
    ("epistemic_type", "reason"),
    [
        (EpistemicType.EXECUTION, "not_yet_available"),
        (EpistemicType.HYPOTHESIS, "not_execution"),
    ],
)
def test_rv06_trade_link_validation_excludes_invisible_trades(
    epistemic_type: EpistemicType, reason: str
) -> None:
    visible = _trade(14, None)
    invisible = _trade(15, None)
    invisible.created_at = AT + dt.timedelta(seconds=1)
    invisible.epistemic_type = epistemic_type
    conn = Mock()
    conn.execute.return_value.all.return_value = [visible, invisible]
    excluded: list[dict[str, str]] = []

    assert service._validate_links(
        conn,
        OWNER,
        plan_id=None,
        security_code=CODE,
        plan_version_ids=[],
        trade_ids=[invisible.id, visible.id, invisible.id],
        calculation_as_of=AT,
        excluded_trades=excluded,
    ) == (CODE, None)
    assert excluded == [{"trade_id": str(invisible.id), "reason": reason}]


def test_rv06_create_freezes_visible_trade_ids_and_exclusion_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_now", lambda: AT)
    first, late, unproven, last = (_trade(number, None) for number in range(16, 20))
    late.created_at = AT + dt.timedelta(seconds=1)
    unproven.import_batch_id = uuid.UUID(int=20)
    batch = SimpleNamespace(
        id=unproven.import_batch_id,
        user_id=OWNER,
        account_id=ACCOUNT,
        committed_at=None,
    )
    body = ReviewCreate(
        security_code=CODE,
        period_start=dt.date(2026, 1, 1),
        period_end=AT.date(),
        trade_ids=[last.id, unproven.id, late.id, unproven.id, first.id],
    )
    trades = Mock()
    trades.all.return_value = [first, late, unproven, last]
    batches = Mock()
    batches.all.return_value = [batch]
    result = Mock()
    result.first.return_value = None
    result.one.return_value = SimpleNamespace(id=uuid.UUID(int=21))

    def execute(statement: object) -> Mock:
        text = str(statement)
        if "app.trades" in text:
            return trades
        if "app.import_batches" in text:
            return batches
        return result

    conn = Mock()
    conn.execute.side_effect = execute
    service.create(conn, OWNER, body)

    inserts = {
        statement.table.name: statement.compile().params
        for (statement,), _ in conn.execute.call_args_list
        if statement.is_insert
    }
    version = inserts["review_versions"]
    snapshot = inserts["data_snapshots"]["items"]
    expected = [
        {"trade_id": str(row.id), "reason": "not_yet_available"}
        for row in (unproven, late)
    ]
    assert version["trade_ids"] == [last.id, first.id]
    assert snapshot["outcome_snapshot"]["trade_ids"] == [str(last.id), str(first.id)]
    assert snapshot["excluded_trade_ids"] == expected
    assert any(
        gap["key"] == "trades.import_commit_unproven" for gap in snapshot["gaps"]
    )

    late.created_at = AT
    batch.committed_at = AT
    conn.reset_mock()
    result.first.return_value = SimpleNamespace(items=snapshot)
    replayed = service.version_body(
        conn, OWNER, SimpleNamespace(**version, created_at=AT)
    )
    assert replayed["trade_ids"] == [str(last.id), str(first.id)]
    assert replayed["excluded_trade_ids"] == expected
    assert conn.execute.call_count == 1


def test_rv06_void_cutoff_and_fee_snapshot_are_frozen() -> None:
    cutoff = dt.datetime(2026, 1, 4, tzinfo=dt.UTC)
    before = _trade(10, dt.datetime(2026, 1, 3, tzinfo=dt.UTC))
    after = _trade(11, dt.datetime(2026, 1, 5, tzinfo=dt.UTC))
    visible, _ = service._visible_trade_rows(
        [before, after], cutoff, dt.date(2026, 1, 1), dt.date(2026, 1, 5)
    )
    assert [row.id for row in visible] == [after.id]
    evidence = service._trade_evidence(after)
    assert evidence is not None
    assert evidence["fee_snapshot"]["fee_total"] == "1.50"
    assert evidence["fee_snapshot"]["net_amount"] == "-101.50"
    assert evidence["fee_snapshot"]["label"] == "未验证"
    assert "applicable_rate" not in evidence["fee_snapshot"]

    class Connection:
        def execute(self, statement: object) -> Any:
            text = str(statement)
            if "trading_calendar" in text:
                return SimpleNamespace(
                    first=lambda: SimpleNamespace(
                        date=dt.date(2026, 1, 5), is_open=True
                    )
                )
            if "daily_bars" in text:
                return SimpleNamespace(all=list)
            return SimpleNamespace(all=lambda: [after])

    snapshot = service._snapshot_items(
        dt.date(2026, 1, 1),
        dt.date(2026, 1, 5),
        None,
        [],
        [],
        True,
        conn=Connection(),
        owner=OWNER,
        trade_ids=[after.id],
        calculation_as_of=cutoff,
    )
    assert snapshot["fee_snapshots"][0]["trade_id"] == str(after.id)
    assert snapshot["fee_snapshots"][0]["fee_total"] == "1.50"
    assert "applicable_rate" not in snapshot["fee_snapshots"][0]


def test_rv05_rc1_event_is_independent_of_t1_exit() -> None:
    buy_day = dt.datetime(2026, 1, 5, 10, 30, tzinfo=BEIJING)
    flags, evidence, _ = rc1.assess(
        Stops(stop_loss=Decimal("9.5"), take_profit=None, time_stop_days=None),
        rc1.Facts(
            mode="intraday",
            observed_at=buy_day,
            fetched_at=buy_day,
            last=Decimal(9),
            ex_rights=False,
            calendar={buy_day.date(): True},
        ),
        buy_day,
    )
    event = next(item for item in evidence if item.key == "rc1.event_at:stop_loss")
    calendar = {
        dt.date(2026, 1, 5): True,
        dt.date(2026, 1, 6): True,
        dt.date(2026, 1, 7): True,
    }
    due = due_date(buy_day, 1, calendar)
    assert flags and due is not None
    assert event.value == buy_day.isoformat()
    assert close_at(due) > buy_day
    assert due == dt.date(2026, 1, 6)


def test_rv06_missing_fee_evidence_nulls_fee_metrics() -> None:
    cutoff = dt.datetime(2026, 1, 4, tzinfo=dt.UTC)
    row = _trade(12, None)
    row.commission = None
    row.stamp_tax = None
    row.transfer_fee = None
    row.other_fee = None
    row.net_amount = None

    class Connection:
        def execute(self, statement: object) -> Any:
            text = str(statement)
            if "trading_calendar" in text:
                return SimpleNamespace(
                    first=lambda: SimpleNamespace(
                        date=dt.date(2026, 1, 5), is_open=True
                    )
                )
            if "daily_bars" in text:
                return SimpleNamespace(all=list)
            return SimpleNamespace(all=lambda: [row])

    snapshot = service._snapshot_items(
        dt.date(2026, 1, 1),
        dt.date(2026, 1, 5),
        None,
        [],
        [],
        True,
        conn=Connection(),
        owner=OWNER,
        trade_ids=[row.id],
        calculation_as_of=cutoff,
    )
    assert snapshot["fee_snapshots"][0]["fee_total"] is None
    assert snapshot["fee_snapshots"][0]["label"] == "未验证"
    assert snapshot["outcome_metrics"]["holding_return"]["value"] is None
    assert any(
        gap.get("reason") == "no_source" and "holding_return" in str(gap.get("key"))
        for gap in snapshot.get("gaps", [])
    )


def test_rv06_partial_fee_snapshot_has_no_total() -> None:
    row = _trade(13, None)
    row.other_fee = None

    snapshot = service._fee_snapshot(row)

    assert snapshot["commission"] == "1.00"
    assert snapshot["other_fee"] is None
    assert snapshot["fee_total"] is None
    assert snapshot["fee_evidence_available"] is False
