# ruff: noqa: S101 -- test assertions
"""Offline G-DATA-A1b vectors and synthetic adjustment evidence."""

import inspect
import json
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest

from app.db.tables.horizon import horizon_input_versions
from app.features.horizon_adjust_factors import horizon_hash_v1, register_version, validate_payload

PRIOR = "2026-02-27"  # Reference close before the covered window.
FIRST, SECOND, END = "2026-03-02", "2026-03-09", "2026-03-10"
SHA = "a" * 64
NOW = datetime(2026, 3, 10, 8, tzinfo=UTC)
OWNER = UUID(int=111)
LICENCE = UUID(int=222)


def payload() -> dict[str, Any]:
    return {"transform_version": "v1", "algo_audit": {"synthetic": True},
            "coverage_start": FIRST, "coverage_end": END,
            "trade_dates": [PRIOR, FIRST, SECOND, END],
            "issues": [], "integrity_audit": {"synthetic": True}, "persisted_receipt": "fixture",
            "snapshot_sha256": SHA, "factors": [{"date": FIRST, "value": "1.0000"},
                                               {"date": SECOND, "value": "0.9500"}]}


VECTOR: dict[str, Any] = {"id": UUID("ABCDEFAB-CDEF-4ABC-8DEF-ABCDEFABCDEF"),
          "t": datetime.fromisoformat("2026-01-02T11:04:05+08:00"), "note": "中文", "missing": None}


def test_fixed_vector_and_key_order() -> None:
    assert horizon_hash_v1(dict(reversed(VECTOR.items()))) == horizon_hash_v1(VECTOR)
    expected = "54fd26faaf78fedda4ae870c58c2facdba6f03cd556c79fb954bd2f00461b125"
    assert horizon_hash_v1(VECTOR) == expected


def test_timezone_equivalence() -> None:
    assert horizon_hash_v1(VECTOR) == horizon_hash_v1({**VECTOR, "t": VECTOR["t"].astimezone(UTC)})
    assert horizon_hash_v1([{"computed_at": VECTOR["t"].isoformat()}]) == horizon_hash_v1(
        [{"computed_at": VECTOR["t"].astimezone(UTC)}])


@pytest.mark.parametrize("value", [NOW.replace(tzinfo=None), float("nan"), {1, 2}, (1,), object()])
def test_invalid_canonical_values(value: object) -> None:
    with pytest.raises(ValueError, match=r"unsupported_json_type|timezone_required|Out of range"):
        horizon_hash_v1({"nested": [value]})


VERSION: dict[str, Any] = {"user_id": OWNER, "licence_id": LICENCE, "kind": "adjust_factor",
               "source": "derived",
               "scope": "per_licence", "code": "600000", "data_date": date.fromisoformat(FIRST),
               "source_key": "series", "source_version": "s1", "transform_version": "v1",
               "payload": payload(),
               "dependency_ids": [UUID(int=1)], "supersedes_id": None, "first_seen_at": NOW,
               "available_at": NOW, "computed_at": NOW}


@pytest.mark.parametrize("key", VERSION)
def test_version_hash_covers_each_field(key: str) -> None:
    replacement = UUID(int=3) if VERSION[key] is None else None
    assert horizon_hash_v1(VERSION) != horizon_hash_v1({**VERSION, key: replacement})


@pytest.mark.parametrize("key", payload())
def test_missing_payload_key(key: str) -> None:
    p = payload()
    del p[key]
    generated = {"scope", "available_at", "first_seen_at", "computed_at"}
    args = {k: v for k, v in VERSION.items() if k not in generated}
    error = "invalid_date" if key.startswith("coverage_") else key
    db = Mock()
    with pytest.raises(ValueError, match=error):
        register_version(db, **(args | {"payload": p}))
    assert not db.mock_calls
    with pytest.raises(ValueError, match=error):
        validate_payload(p, "v1")


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "1e3", "1_0", 1, 0.95, None])
def test_invalid_factor_decimal(value: object) -> None:
    p = payload()
    p["factors"][0]["value"] = value
    with pytest.raises(ValueError, match="invalid_decimal"):
        validate_payload(p, "v1")


@pytest.mark.parametrize(("key", "value"), [
    ("snapshot_sha256", "a"), ("snapshot_sha256", "A"*64), ("snapshot_sha256", None),
    ("algo_audit", {}), ("integrity_audit", {}), ("persisted_receipt", " "),
    ("transform_version", "other"), ("issues", None), ("issues", [None]),
    ("coverage_start", "2026-02-30"), ("coverage_end", "20260310"),
    ("trade_dates", [SECOND, FIRST]), ("trade_dates", [FIRST, FIRST]), ("trade_dates", [FIRST]),
    ("factors", payload()["factors"][::-1]), ("factors", payload()["factors"][:1]*2),
    ("factors", [{"date": FIRST, "value": "1", "extra": False}])])
def test_invalid_payload(key: str, value: object) -> None:
    codes = {"coverage_start": "invalid_date", "coverage_end": "invalid_date",
             "trade_dates": "trade_dates|factor_dates", "factors": "factor_dates|factor_fields"}
    with pytest.raises(ValueError, match=codes.get(key, key)):
        validate_payload({**payload(), key: value}, "v1")


def test_schema_and_http_contract() -> None:
    from app.main import create_app

    columns = set(VERSION) | {"id", "version_hash", "recorded_at"}
    assert set(horizon_input_versions.c.keys()) == columns
    assert not any("adjust_factor" in t for t in horizon_input_versions.metadata.tables)
    api = create_app().openapi()
    assert all("/api/v1/" + p in api["paths"] for p in ("today", "terminal", "portfolio"))
    assert not any("adjust" in p for p in api["paths"])
    codes = api["components"]["schemas"]["ErrorCode"]["enum"]
    assert all("adjust" not in value.lower() for value in codes)
    assert all(s not in json.dumps(api).lower()
               for s in ("adjust_factor", "snapshot_sha256", "horizon_input_versions"))


def test_persistence_clock_is_internal() -> None:
    from app.features.horizon_adjust_factors import produce_adjust_factors

    for entry in (register_version, produce_adjust_factors):
        assert "computed_at" not in inspect.signature(entry).parameters
