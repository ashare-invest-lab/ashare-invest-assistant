"""Compare complete, anonymized daily-report gap snapshots offline."""

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

ID = r"[1-9][0-9]{0,5}"
CARD = re.compile(rf"C{ID}")
SCOPE = re.compile(rf"scope-{ID}")
BASIS = re.compile(rf"basis-{ID}")
EVIDENCE = re.compile(rf"evidence-{ID}")
MASKED_VALUE = re.compile(rf"value-{ID}")
LABEL = re.compile(r"[a-z][a-z0-9_]{0,47}")
TICKER_SEGMENT = re.compile(r"(?:sh|sz|bj)[0-9]{6}")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
CHECK_STATES = {"qualified", "unknown", "not_applicable", "unqualified"}
VALUE_TYPES = {"number": (int, float), "boolean": (bool,), "token": (str,)}
FIELD_TYPES = {
    "f.amount": ("number", "cny"),
    "f.is_limit_up_close": ("boolean", "bool"),
    "f.is_limit_down_close": ("boolean", "bool"),
    "account.pnl_day": ("number", "cny"),
    "cash": ("number", "cny"),
}
BASIS_FIELDS = {"basis", "value_type", "unit"}
MAX_INPUT_BYTES = 2 * 1024 * 1024


class InputError(ValueError):
    """A snapshot does not satisfy the comparison contract."""


@dataclass(frozen=True)
class FieldBasis:
    identifier: str
    value_type: str
    unit: str


@dataclass(frozen=True)
class Gap:
    number: int
    reason: str
    basis: FieldBasis | None


@dataclass(frozen=True)
class Check:
    basis: FieldBasis
    status: str
    value: int | float | bool | str | None
    value_ref: str | None
    for_trade_date: date
    for_cutoff: datetime
    available_at: datetime | None
    evidence: str | None


@dataclass(frozen=True)
class Report:
    scope: str
    trade_date: date
    cutoff: datetime
    strategy_active: bool | None
    cards: set[str]
    gaps: dict[str, Gap]
    checks: dict[str, Check]


def _object(value, required, where, optional=()):
    if type(value) is not dict or not required <= value.keys():
        raise InputError(f"{where}: missing required fields or not an object")
    if value.keys() - required - set(optional):
        raise InputError(f"{where}: unsupported fields")


def _rows(value, where):
    if type(value) is not list:
        raise InputError(f"{where}: expected an array")
    return value


def _token(value, pattern, where):
    if type(value) is not str or not pattern.fullmatch(value):
        raise InputError(f"{where}: invalid anonymous identifier or label")
    return value


def _trade_date(value, where):
    if type(value) is str and DAY.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise InputError(f"{where}: expected a valid YYYY-MM-DD trade date")


def _timestamp(value, where):
    if type(value) is str and TIMESTAMP.fullmatch(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise InputError(f"{where}: expected a valid ISO timestamp with timezone")


def _card_for(key):
    first, separator, rest = key.partition(".")
    if separator and first in {"stocks", "account"}:
        candidate = rest.split(".", 1)[0]
        if CARD.fullmatch(candidate):
            return candidate
    return None


def _key(value, cards, where):
    if type(value) is not str or len(value) > 160:
        raise InputError(f"{where}: invalid gap key")
    card = _card_for(value)
    parts = value.split(".")
    for index, part in enumerate(parts):
        if index == 1 and part == card:
            if card not in cards:
                raise InputError(f"{where}: card is absent from the snapshot inventory")
        elif not LABEL.fullmatch(part) or TICKER_SEGMENT.fullmatch(part):
            raise InputError(f"{where}: invalid gap key segment")
    if parts[0] == "stocks" and card is None and value != "stocks.change_from_previous":
        raise InputError(f"{where}: stock gaps require an anonymous card")
    return value


def _reading(value, where):
    if value is None or type(value) in {int, bool}:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is str and MASKED_VALUE.fullmatch(value):
        return value
    raise InputError(f"{where}: expected a finite number, boolean, value-N or null")


def _basis(row, where):
    identifier = _token(row.get("basis"), BASIS, f"{where}.basis")
    value_type = row.get("value_type")
    if type(value_type) is not str or value_type not in VALUE_TYPES:
        raise InputError(f"{where}.value_type: expected number, boolean or token")
    unit = _token(row.get("unit"), LABEL, f"{where}.unit")
    return FieldBasis(identifier, value_type, unit)


def _parse(value, label):
    _object(
        value,
        {"schema_version", "scope", "trade_date", "cutoff", "strategy_active", "cards", "gaps"},
        label, {"checks"},
    )
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise InputError(f"{label}.schema_version: expected 1")
    scope = _token(value["scope"], SCOPE, f"{label}.scope")
    trade_date = _trade_date(value["trade_date"], f"{label}.trade_date")
    cutoff = _timestamp(value["cutoff"], f"{label}.cutoff")
    strategy_active = value["strategy_active"]
    if strategy_active is not None and type(strategy_active) is not bool:
        raise InputError(f"{label}.strategy_active: expected a boolean or null")

    cards = set()
    for index, row in enumerate(_rows(value["cards"], f"{label}.cards"), 1):
        where = f"{label}.cards[{index}]"
        card = _token(row, CARD, where)
        if card in cards:
            raise InputError(f"{where}: duplicate card")
        cards.add(card)

    gaps = {}
    for index, row in enumerate(_rows(value["gaps"], f"{label}.gaps"), 1):
        where = f"{label}.gaps[{index}]"
        _object(row, {"n", "key", "reason"}, where, BASIS_FIELDS)
        if type(row["n"]) is not int or row["n"] != index:
            raise InputError(f"{where}.n: expected consecutive source ordinal")
        key = _key(row["key"], cards, f"{where}.key")
        if key in gaps:
            raise InputError(f"{where}.key: duplicate gap key")
        reason = _token(row["reason"], LABEL, f"{where}.reason")
        basis = _basis(row, where) if BASIS_FIELDS & row.keys() else None
        gaps[key] = Gap(index, reason, basis)

    checks = {}
    for index, row in enumerate(_rows(value.get("checks", []), f"{label}.checks"), 1):
        where = f"{label}.checks[{index}]"
        _object(
            row,
            {
                "key", "basis", "value_type", "unit", "status", "value",
                "for_trade_date", "for_cutoff", "available_at", "evidence",
            },
            where,
            {"value_ref"},
        )
        key = _key(row["key"], cards, f"{where}.key")
        if key in checks:
            raise InputError(f"{where}.key: duplicate field check")
        status = row["status"]
        if type(status) is not str or status not in CHECK_STATES:
            raise InputError(f"{where}.status: invalid qualification state")
        reading = _reading(row["value"], f"{where}.value")
        value_ref = row.get("value_ref")
        if value_ref is not None:
            _token(value_ref, MASKED_VALUE, f"{where}.value_ref")
            if reading is not None or not (key.startswith("account.") or key == "cash"):
                raise InputError(f"{where}.value_ref: only for a redacted account reading")
        evidence = row["evidence"]
        if evidence is not None:
            _token(evidence, EVIDENCE, f"{where}.evidence")
        available_at = row["available_at"]
        if available_at is not None:
            available_at = _timestamp(available_at, f"{where}.available_at")
        checks[key] = Check(
            _basis(row, where),
            status,
            reading,
            value_ref,
            _trade_date(row["for_trade_date"], f"{where}.for_trade_date"),
            _timestamp(row["for_cutoff"], f"{where}.for_cutoff"),
            available_at,
            evidence,
        )
    return Report(scope, trade_date, cutoff, strategy_active, cards, gaps, checks)


def _requires_strategy(key):
    return key.startswith("pipeline.") or (
        key.startswith("stocks.") and _card_for(key) is not None and key.count(".") == 1
    )


def _comparability(key, gap, baseline, later, check):
    if _requires_strategy(key) and (
        baseline.strategy_active is not True or later.strategy_active is not True
    ):
        return "strategy_inactive_or_unknown"
    if check is None:
        return "check_missing"
    if gap.basis is None or gap.basis != check.basis:
        return "basis_unmatched"
    contract_key = ".".join(key.rsplit(".", 2)[-2:]) if key.startswith("stocks.") else key
    expected = FIELD_TYPES.get(contract_key)
    if expected is not None and expected != (check.basis.value_type, check.basis.unit):
        return "field_type_or_unit_mismatch"
    if check.basis.unit in {"unknown", "unverified", "na", "n_a"}:
        return "unit_unverified"
    if later.trade_date != check.for_trade_date:
        return "trade_date_unmatched"
    if later.cutoff != check.for_cutoff:
        return "cutoff_unmatched"
    # The legacy aggregate market gap covers the detailed market section.
    if key == "market" and any(other.startswith("market.") for other in later.gaps):
        return "market_subgap_still_listed"
    return "matched"


def _proof(check, cutoff):
    if check.status != "qualified":
        return check.status
    if check.value is None and check.value_ref is None:
        return "reading_missing"
    if check.value is not None and type(check.value) not in VALUE_TYPES[check.basis.value_type]:
        return "reading_type_mismatch"
    if check.available_at is None:
        return "availability_unknown"
    if check.available_at > cutoff:
        return "after_cutoff"
    if check.evidence is None:
        return "evidence_missing"
    return "verified_recovered"


def _original_rows(baseline, later, removed_cards):
    result = []
    for key, gap in baseline.gaps.items():
        row = {"n": gap.number, "key": key, "reason": gap.reason}
        current = later.gaps.get(key)
        if current is not None:
            row.update(
                disposition="still_listed", later_n=current.number,
                later_reason=current.reason, reason_changed=gap.reason != current.reason,
            )
        elif _card_for(key) in removed_cards:
            row["disposition"] = "card_removed"
        else:
            check = later.checks.get(key)
            comparator = _comparability(key, gap, baseline, later, check)
            row.update(
                disposition="no_longer_listed",
                comparability=comparator,
                recovery="unverified",
            )
            if comparator == "matched":
                proof = _proof(check, later.cutoff)
                if proof == "verified_recovered":
                    row.update(recovery=proof, evidence=check.evidence)
                else:
                    row["recovery_reason"] = proof
        result.append(row)
    return result


def compare_reports(baseline_snapshot, later_snapshot):
    """Return anonymous counts and references, given two schema-v1 dicts."""
    baseline = _parse(baseline_snapshot, "baseline")
    later = _parse(later_snapshot, "later")
    if baseline.scope != later.scope:
        raise InputError("snapshots must have the same anonymous scope")
    if baseline.trade_date > later.trade_date:
        raise InputError("later trade date precedes baseline trade date")
    if baseline.cutoff > later.cutoff:
        raise InputError("later cutoff precedes baseline cutoff")

    removed_cards = baseline.cards - later.cards
    added_cards = later.cards - baseline.cards
    originals = _original_rows(baseline, later, removed_cards)
    new_gaps = [
        {
            "n": gap.number, "key": key, "reason": gap.reason,
            "on_new_card": _card_for(key) in added_cards,
        }
        for key, gap in later.gaps.items()
        if key not in baseline.gaps
    ]

    still = sum(row["disposition"] == "still_listed" for row in originals)
    removed = sum(row["disposition"] == "card_removed" for row in originals)
    unlisted = len(originals) - still - removed
    recovered = sum(row.get("recovery") == "verified_recovered" for row in originals)
    on_new_cards = sum(row["on_new_card"] for row in new_gaps)
    return {
        "verification_scope": "provided_anonymized_evidence",
        "summary": {
            "baseline_gaps": len(originals),
            "later_gaps": len(later.gaps),
            "still_listed": still,
            "reason_changed": sum(row.get("reason_changed", False) for row in originals),
            "on_removed_cards": removed,
            "no_longer_listed": unlisted,
            "comparable_no_longer_listed": sum(
                row.get("comparability") == "matched" for row in originals
            ),
            "verified_recovered": recovered,
            "unverified": unlisted - recovered,
            "new_gaps": len(new_gaps),
            "new_on_new_cards": on_new_cards,
            "new_in_existing_scope": len(new_gaps) - on_new_cards,
        },
        "removed_cards": sorted(removed_cards),
        "added_cards": sorted(added_cards),
        "original_gaps": originals,
        "new_gaps": new_gaps,
    }


def _json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise InputError("duplicate JSON property")
        value[key] = item
    return value


def _invalid_constant(_):
    raise InputError("non-finite JSON constant")


def _load(path, label):
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise InputError("snapshot exceeds 2 MiB")
        return json.loads(
            raw.decode("utf-8-sig"), object_pairs_hook=_json_object,
            parse_constant=_invalid_constant,
        )
    except OSError as exc:
        raise InputError(f"{label}: cannot read snapshot file") from exc
    except InputError as exc:
        raise InputError(f"{label}: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{label}: invalid UTF-8 JSON snapshot") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("later", type=Path)
    args = parser.parse_args(argv)
    try:
        result = compare_reports(_load(args.baseline, "baseline"), _load(args.later, "later"))
    except InputError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
