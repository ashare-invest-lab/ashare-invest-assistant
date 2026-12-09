# ruff: noqa: S101
"""Pure synthetic control checks; never loads a real credential or sends a request."""

import contextlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from probes import tb81_evidence as evidence

PLAN = [
    (
        "daily_star",
        "daily",
        "/hsstock/history/999991.SH/d/n/",
        {"st": "20260928", "et": "20261106"},
    ),
    (
        "daily_chinext",
        "daily",
        "/hsstock/history/999992.SZ/d/n/",
        {"st": "20260928", "et": "20261106"},
    ),
    (
        "flow_star",
        "flow",
        "/hsstock/history/transaction/999991/",
        {"st": "20260928", "et": "20261106"},
    ),
    (
        "flow_chinext",
        "flow",
        "/hsstock/history/transaction/999992/",
        {"st": "20260928", "et": "20261106"},
    ),
    ("flow_day", "flow_day", "/hsstock/history/transaction/20261106/999991/", {}),
    (
        "factor20",
        "factor",
        "/factor/history/main_20d_net/999991/",
        {"st": "20261106", "et": "20261106"},
    ),
    ("index_catalog", "index_catalog", "/hsindex/list/", {}),
    (
        "index300",
        "index_history",
        "/hsindex/history/999993.SH/d/",
        {"st": "20260801", "et": "20261106"},
    ),
    ("sector_catalog", "sector_catalog", "/hszg/list/", {}),
    ("class_star", "classification", "/hszg/zg/999991/", {}),
    ("class_chinext", "classification", "/hszg/zg/999992/", {}),
]


class HaltError(Exception):
    """Fixed nonsecret reason only."""


class Budget:
    def __init__(self) -> None:
        self.calls = 0
        self.connections = 0
        self.families: dict[str, int] = {}

    def reserve(self, family: str, stop: Path) -> None:
        if stop.exists():
            raise HaltError("STOP_present")
        if self.calls >= 30 or self.families.get(family, 0) >= 2:
            raise HaltError("budget_exhausted")
        self.calls += 1
        self.families[family] = self.families.get(family, 0) + 1

    def connect(self) -> None:
        if self.connections:
            raise HaltError("single_connection_closed_no_reconnect")
        self.connections += 1


def business_limit(value: Any) -> bool:  # noqa: ANN401
    if isinstance(value, dict):
        return any(
            (str(k).lower() in {"code", "error_code", "status"} and str(v) in {"103", "429"})
            or business_limit(v)
            for k, v in value.items()
        )
    if isinstance(value, list):
        return any(business_limit(v) for v in value)
    return isinstance(value, str) and bool(re.search(r"(?<!\d)(?:103|429)\s*[:：]", value))


def test_stop_and_call_budget(tmp_path: Path) -> None:
    stop = tmp_path / "STOP"
    budget = Budget()
    stop.touch()
    with pytest.raises(HaltError, match="STOP_present"):
        budget.reserve("test", stop)
    assert budget.calls == 0
    stop.unlink()
    for i in range(30):
        budget.reserve(str(i), stop)
    with pytest.raises(HaltError, match="budget_exhausted"):
        budget.reserve("extra", stop)
    assert budget.calls == 30


def test_family_limit_and_single_connection(tmp_path: Path) -> None:
    budget = Budget()
    for _ in range(2):
        budget.reserve("daily", tmp_path / "STOP")
    with pytest.raises(HaltError, match="budget_exhausted"):
        budget.reserve("daily", tmp_path / "STOP")
    budget.connect()
    with pytest.raises(HaltError, match="single_connection_closed"):
        budget.connect()
    assert budget.connections == 1


@pytest.mark.parametrize(
    "body",
    [{"code": 103}, {"data": {"error_code": "429"}}, "103:limited", {"error": "103：limited"}],
)
def test_business_limits(body: object) -> None:
    assert business_limit(body)


def test_small_plan_and_no_other_codes() -> None:
    assert len(PLAN) == 11
    assert sum(row[1] == "daily" for row in PLAN) == 2
    assert all(
        any(code in row[2] for code in ["999991", "999992", "999993"]) or row[1].endswith("catalog")
        for row in PLAN
    )


def test_evidence_amount_scale() -> None:
    result = evidence.amount_check([{"a": 110000, "v": 100, "l": 10, "h": 12}])
    assert result["price_bounds_pass"]["1"] == 1
    assert sum(result["price_bounds_pass"].values()) == 1
    assert "independent absolute scales" in result["absolute_unit_caveat"]


def test_evidence_flow_missing_never_partial_sum() -> None:
    window = [f"2026-01-{i:02d}" for i in range(1, 21)]
    rows = [{"t": d, "zmbtdcje": 10, "zmbddcje": 3, "zmstdcje": 2, "zmsddcje": 1} for d in window]
    assert evidence.flow_check(rows, window)["sum_raw_units"] == "200"
    assert evidence.flow_check(rows[:-1], window)["sum_raw_units"] is None
    rows[-1]["zmbddcje"] = None
    assert evidence.flow_check(rows, window)["sum_raw_units"] is None


def synthetic_run(stop: Path, marker: Path, session: Any) -> dict[str, object]:  # noqa: ANN401
    budget = Budget()
    try:
        for _identifier, family, path, params in PLAN:
            budget.reserve(family, stop)
            session.get(path, params=params, allow_redirects=False)
    except HaltError as exc:
        outcome = str(exc)
    except RuntimeError:
        outcome = "transport_failure_no_retry"
    else:
        outcome = "completed"
    finally:
        marker.unlink()
        with contextlib.suppress(RuntimeError):
            session.close()
    return {"outcome": outcome, "reserved_calls": budget.calls, "temporary_secret_deleted": True}


@pytest.mark.parametrize("stop_present", [True, False])
def test_cleanup_on_synthetic_abort(
    tmp_path: Path, stop_present: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = tmp_path / "synthetic-marker"
    sentinel = "private-fixture-detail"
    marker.write_text(sentinel, encoding="utf-8")
    stop = tmp_path / "STOP"
    if stop_present:
        stop.touch()

    class SyntheticSession:
        def get(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError(marker.read_text(encoding="utf-8"))

        def close(self) -> None:
            raise RuntimeError("synthetic-close-detail")

    result = synthetic_run(stop, marker, SyntheticSession())
    assert result["outcome"] == ("STOP_present" if stop_present else "transport_failure_no_retry")
    assert result["reserved_calls"] == (0 if stop_present else 1)
    assert result["temporary_secret_deleted"]
    captured = capsys.readouterr()
    output = json.dumps(result) + captured.out + captured.err
    assert sentinel not in output
    assert "synthetic-close-detail" not in output
    assert not marker.exists()
    assert stop.exists() == stop_present
