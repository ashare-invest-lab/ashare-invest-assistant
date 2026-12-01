"""The report factor projection cannot change daily strategy inputs."""

from __future__ import annotations

# ruff: noqa: S101
import datetime as dt
import uuid
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, Mock

import pytest

from app.config import Settings
from app.workers import daily

CODE = "999991.SH"
DAY = dt.date(2026, 1, 2)


class EvaluationReachedError(Exception):
    """Stop before unrelated evaluation and archiving work."""


@pytest.mark.parametrize("source", ["mairui", "off"])
def test_report_factor_evidence_stays_out_of_strategy_evaluation(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    identifier = uuid.UUID(int=1)
    replay_factors = [{"date": DAY.isoformat(), "value": "1"}]
    instrument = {"security_code": CODE, "factors": replay_factors}
    existing_scalar = {"feature_key": "f.amount", "value": "12"}
    instrument["scalars"] = [existing_scalar]
    schema = daily.VERSION if source == "off" else "owned-daily-v1"
    if source != "off":
        instrument["scalars"].append({"feature_key": "f.is_limit_up_close", "value": False,
                                      "basis": {"close_limit_receipt": "fictional"}})
        instrument["factor_evidence"] = {"version_ids": [str(identifier)]}
    snapshot = SimpleNamespace(
        id=identifier, items={"schema_version": schema, "instruments": [instrument]}
    )
    instance = SimpleNamespace(
        account_id=None, derived_strategy_version_id=None, strategy_version_id=identifier,
        id=identifier, scope="security", security_code=CODE, param_overrides={},
    )
    version = SimpleNamespace(
        id=identifier, card_version_id=identifier, config={"spec": {"params_schema": {}}},
        config_hash="fictional", lifecycle="simulating",
    )

    def execute(statement: object, *_: object) -> object:
        sql = str(statement)
        if "FROM app.watchlist_items" in sql:
            return Mock(scalars=Mock(return_value=[CODE]))
        if "FROM app.strategy_instances" in sql:
            return Mock(all=Mock(return_value=[instance]))
        if "FROM app.strategy_versions" in sql:
            return Mock(one_or_none=Mock(return_value=version))
        if "FROM app.data_snapshots" in sql:
            return Mock(one=Mock(return_value=snapshot), all=Mock(return_value=[snapshot]))
        if "FROM app.strategy_card_versions" in sql:
            return Mock(scalar_one_or_none=Mock(return_value={}))
        if "FROM app.feature_catalog" in sql:
            return []
        if "FROM market.securities" in sql:
            return Mock(first=Mock(return_value=SimpleNamespace(
                type="stock", listing_status="listed",
            )))
        return Mock()

    conn = MagicMock()
    conn.execute.side_effect = execute
    settings = cast(Settings, SimpleNamespace(
        daily_bars_source=source, app_env="test", business=SimpleNamespace(market_rules={}),
    ))
    evaluate = Mock(side_effect=EvaluationReachedError)
    monkeypatch.setattr(daily, "select_account", Mock(return_value=None))
    monkeypatch.setattr(daily, "runnable", Mock(return_value=True))
    monkeypatch.setattr(daily, "require_isolated", Mock())
    monkeypatch.setattr(daily, "daily_bars_ready", Mock(return_value=(True, ())))
    monkeypatch.setattr(daily, "build_owned_snapshot", Mock(return_value=(identifier, ())))
    monkeypatch.setattr(daily, "evaluate_snapshot", evaluate)

    with pytest.raises(EvaluationReachedError):
        daily.analyze(conn, settings, identifier, DAY, "user")

    assert evaluate.call_count == 1
    assert evaluate.call_args.kwargs["scalars"] == [existing_scalar]
    assert evaluate.call_args.kwargs["factors"] == (replay_factors if source == "off" else [])
