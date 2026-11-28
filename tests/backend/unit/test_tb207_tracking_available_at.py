from __future__ import annotations

from decimal import Decimal

import pytest
from app.tracking.engine import due_date, evaluate
from selfchecks.test_p2n03_tracking import sample


@pytest.mark.parametrize(
    "missing_factor",
    [
        {"date": "2031-01-03", "value": "1"},
        {"date": "2031-01-03", "value": "1", "available_at": None},
    ],
)
def test_tracking_missing_factor_available_at_is_unavailable(
    missing_factor: dict[str, object],
) -> None:
    args = sample()
    args["factors"] = [missing_factor]

    result = evaluate(**args)

    assert result.state == "unavailable"
    assert result.entry_price is None
    assert result.exit_price is None
    assert sum(item.key == "factor_available_at_missing" for item in result.gaps) == 1
    assert not any(item.key.startswith("factor:") for item in result.evidence)
    assert result.return_pct is None
    assert result.benchmark_return_pct is None
    assert result.excess_pct is None
    assert result.max_drawdown_pct is None
    assert result.max_runup_pct is None


def test_tracking_missing_factor_available_at_does_not_hide_normal_factor() -> None:
    args = sample()
    args["period"] = 5
    due = due_date(args["created"], args["period"], args["calendar"])
    args["factors"].append({"date": due.isoformat(), "value": "2", "available_at": ""})

    result = evaluate(**args)

    assert result.state == "complete"
    assert result.entry_price == Decimal("100")
    assert result.exit_price == Decimal("105")
    assert sum(item.key == "factor_available_at_missing" for item in result.gaps) == 1
    assert [item.key for item in result.evidence if item.key.startswith("factor:")] == ["factor:0"]
