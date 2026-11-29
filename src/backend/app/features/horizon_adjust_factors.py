"""PIT registration and consumption of immutable horizon adjustment factors."""

import hashlib
import json
import re
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, TypedDict, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.horizon import horizon_input_versions as versions
from app.ingest.gbbq import AdjustmentEvent, compute_adjust_factors

c = versions.c
BEIJING = timezone(timedelta(hours=8))
MISSING = "adjust_factor_missing"
Payload = dict[str, Any]
VERSION_KEY = ("user_id", "licence_id", "kind", "source", "code", "data_date",
               "source_key", "version_hash")


def _require(ok: object, error: str) -> None:
    if not ok:
        raise ValueError(error)


def _aware(value: datetime) -> datetime:
    _require(isinstance(value, datetime) and value.utcoffset() is not None, "timezone_required")
    return value


def _canonical(value: object, field: str | None = "") -> object:
    if isinstance(value, dict):
        _require(all(isinstance(k, str) for k in value), "invalid_json_key")
        # Audit objects have no declared UUID or timestamp fields (§3.4).
        declared = field not in {None, "algo_audit", "integrity_audit"}
        return {k: _canonical(v, k if declared else None) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical(item, field) for item in value]
    if isinstance(value, str):
        if field in {"id", "user_id", "licence_id", "supersedes_id", "dependency_ids",
                     "source_licence_id", "pipeline_run_id", "bar_version_id", "owner_id",
                     "run_id", "snapshot_id", "evidence_ids"}:
            return str(UUID(value))
        if field in {"computed_at", "available_at", "first_seen_at", "fetched_at", "finished_at",
                     "recorded_at", "available_from", "registered_at", "created_at"}:
            value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        utc = _aware(value).astimezone(UTC)
        return utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, (UUID, date)):
        return str(value)
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise ValueError("unsupported_json_type")


def horizon_hash_v1(obj: object) -> str:
    encoded = json.dumps(_canonical(obj), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _day(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError("invalid_date")
    try:
        day = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("invalid_date") from exc
    _require(day.isoformat() == value, "invalid_date")
    return day


def _decimal(value: object) -> Decimal:
    pattern = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("invalid_decimal")
    return Decimal(value)


def validate_payload(payload: Payload, transform_version: str) -> None:
    _require(isinstance(payload, dict), "invalid_payload")
    try:
        json.dumps(payload, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid_payload") from exc
    for key in ("algo_audit", "integrity_audit"):
        _require(isinstance(payload.get(key), dict) and payload[key], key)
    for key in ("transform_version", "persisted_receipt"):
        _require(isinstance(payload.get(key), str) and payload[key].strip(), key)
    _require(payload["transform_version"] == transform_version, "transform_version")
    start, end = (_day(payload.get(k)) for k in ("coverage_start", "coverage_end"))
    _require(start <= end, "coverage_order")
    for key in ("trade_dates", "issues", "factors"):
        _require(isinstance(payload.get(key), list), key)
    days = [_day(d) for d in payload["trade_dates"]]
    _require(days == sorted(set(days)), "trade_dates")
    _require(all(isinstance(s, str) for s in payload["issues"]), "issues")
    sha = payload.get("snapshot_sha256")
    _require(isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha), "snapshot_sha256")
    factor_days = []
    for item in payload["factors"]:
        _require(isinstance(item, dict) and item.keys() == {"date", "value"}, "factor_fields")
        factor_days.append(_day(item["date"]))
        _require(_decimal(item["value"]) > 0, "invalid_decimal")
    _require(factor_days == sorted(set(factor_days)) and set(factor_days) <= set(days),
             "factor_dates")


def _scope(licence_id: UUID | None) -> ColumnElement[bool]:
    shared = c.scope.in_(("public", "synthetic")) & c.licence_id.is_(None)
    if licence_id is None:
        return shared
    return or_(shared, (c.scope == "per_licence") & (c.licence_id == licence_id))


def _dependencies(conn: Connection, ids: Sequence[UUID], user_id: UUID, licence_id: UUID | None,
                  code: str) -> list[RowMapping]:
    _require(isinstance(ids, Sequence) and all(isinstance(i, UUID) for i in ids),
             "invalid_dependencies")
    rows = list(conn.execute(select(versions).where(
        c.id.in_(ids), c.user_id == user_id, _scope(licence_id), c.code == code,
    )).mappings())
    _require(rows and len(rows) == len(ids), "invalid_dependencies")
    legal = {"daily_bar": ("fake", "mairui"), "ex_rights": ("fake", "tdx_gbbq")}
    for r in rows:
        _require(r.source in legal.get(r.kind, ()) and (
            (r.source == "fake") == (r.scope == "synthetic")
            and (r.source != "mairui" or r.scope == "per_licence")), "dependency_source")
        _require(isinstance(r.payload, dict) and r.payload.get("code", code) == code,
                 "dependency_code")
        _require(r.available_at is not None, "dependency_visibility_unknown")
    return rows


def _snapshot(rows: Sequence[RowMapping]) -> str:
    hashes = [r.payload.get("snapshot_sha256") for r in rows if r.kind == "ex_rights"]
    _require(hashes and isinstance(hashes[0], str) and re.fullmatch("[a-f0-9]{64}", hashes[0])
             and all(h == hashes[0] for h in hashes), "snapshot_sha256")
    return cast(str, hashes[0])


def _raw_closes(rows: Sequence[RowMapping]) -> dict[date, Decimal | None]:
    closes = {}
    for r in rows:
        if r.kind != "daily_bar":
            continue
        _require(r.payload.get("adj_type") == "none" and "close" in r.payload, "reference_bar")
        day = _day(r.payload.get("trade_date"))
        _require(day == r.data_date and day not in closes, "reference_date")
        closes[day] = _decimal(r.payload["close"]) if r.payload["close"] is not None else None
    return closes


def _check_materials(rows: Sequence[RowMapping], payload: Payload) -> list[date]:
    _require(_snapshot(rows) == payload["snapshot_sha256"], "snapshot_sha256")
    events = [_day(r.payload["ex_date"]) for r in rows
              if r.kind == "ex_rights" and "ex_date" in r.payload]
    closes = _raw_closes(rows)
    if events or payload["factors"]:
        _require(closes, "reference_bar_required")
    days = payload["trade_dates"]
    for event in events:
        if payload["factors"] and event.isoformat() <= payload["factors"][-1]["date"]:
            index = bisect_left(days, event.isoformat())
            price = closes.get(_day(days[index - 1])) if index else None
            _require(price is not None and price > 0, "reference_bar_required")
    return events


def register_version(conn: Connection, *, user_id: UUID, licence_id: UUID | None, code: str,
                     data_date: date, source_key: str, source_version: str, transform_version: str,
                     payload: Payload, dependency_ids: Sequence[UUID], computed_at: datetime,
                     supersedes_id: UUID | None = None, kind: str = "adjust_factor",
                     source: str = "derived") -> UUID:
    _require((kind, source) == ("adjust_factor", "derived"), "kind_source")
    _aware(computed_at)
    _require(isinstance(user_id, UUID) and (licence_id is None or isinstance(licence_id, UUID))
             and type(data_date) is date and all(isinstance(x, str) and x.strip()
             for x in (code, source_key, source_version)), "invalid_version_key")
    validate_payload(payload, transform_version)
    rows = _dependencies(conn, dependency_ids, user_id, licence_id, code)
    _check_materials(rows, payload)
    private = any(r.scope == "per_licence" for r in rows)
    logical = {"user_id": user_id, "licence_id": licence_id if private else None, "kind": kind,
                   "source": source, "code": code, "source_key": source_key}
    if supersedes_id is not None:
        _require(isinstance(supersedes_id, UUID), "invalid_supersedes")
        _require(conn.scalar(select(c.id).filter_by(**logical).where(c.id == supersedes_id)),
                 "invalid_supersedes")
    ids = sorted(dependency_ids)
    if "dependency_ids" in payload:
        _require(payload["dependency_ids"] == [str(i) for i in ids], "invalid_dependencies")
    available = max([computed_at, *(r.available_at for r in rows if r.available_at is not None)])
    values = dict(**logical, scope="per_licence" if private else "public", data_date=data_date,
                  source_version=source_version, transform_version=transform_version,
                  payload=payload,
                  dependency_ids=ids, computed_at=computed_at, first_seen_at=computed_at,
                  available_at=available, supersedes_id=supersedes_id)
    values["version_hash"] = horizon_hash_v1(values)
    stmt = insert(versions).values(**values, id=uuid4()).on_conflict_do_nothing(
        index_elements=list(VERSION_KEY))
    inserted = conn.scalar(stmt.returning(c.id))
    if inserted is not None:
        return cast(UUID, inserted)
    existing = conn.execute(select(versions).filter_by(**{k: values[k] for k in VERSION_KEY})).one()
    _require(all(existing._mapping[k] == v for k, v in values.items()), "version_hash_conflict")
    return cast(UUID, existing.id)


def produce_adjust_factors(conn: Connection, *, user_id: UUID, licence_id: UUID | None, code: str,
                           trade_dates: Sequence[date], ex_rights_version_ids: Sequence[UUID],
                           daily_bar_version_ids: Sequence[UUID], computed_at: datetime,
                           transform_version: str, algo_audit: Payload, integrity_audit: Payload,
                           ) -> UUID:
    _aware(computed_at)
    days = [d.isoformat() for d in trade_dates]
    _require(days and days == sorted(set(days)), "trade_dates")
    ids = [*ex_rights_version_ids, *daily_bar_version_ids]
    rows = _dependencies(conn, ids, user_id, licence_id, code)
    sha = _snapshot(rows)
    events: list[AdjustmentEvent] = []
    for r in rows:
        p = r.payload
        _require(r.available_at <= computed_at, "dependency_not_visible")
        if r.id in ex_rights_version_ids:
            _require(r.kind == "ex_rights", "dependency_kind")
            ex_day = _day(p.get("ex_date"))
            _require(ex_day <= min(trade_dates[-1], computed_at.astimezone(BEIJING).date()),
                     "event_not_effective")
            events.append(AdjustmentEvent(code=code, ex_date=ex_day, snapshot_sha256=sha,
                          cash_per_share=_decimal(p.get("cash_per_share")),
                          rights_price=_decimal(p.get("rights_price")),
                          bonus_ratio=_decimal(p.get("bonus_ratio")),
                          rights_ratio=_decimal(p.get("rights_ratio"))))
        else:
            _require(r.kind == "daily_bar", "dependency_kind")
    closes = {d: v for d, v in _raw_closes(rows).items() if v is not None}
    result = compute_adjust_factors(code=code, trade_dates=trade_dates, raw_closes=closes,
                                    events=events, snapshot_sha256=sha)
    factors = [{"date": d.isoformat(), "value": format(v, "f")} for d, v in result.factors.items()
               if v is not None]
    issues = [*result.issues, *(f"{MISSING}:{d}" for d, v in result.factors.items() if v is None)]
    payload = {
        "transform_version": transform_version, "algo_audit": algo_audit,
        "integrity_audit": integrity_audit, "coverage_start": days[0], "coverage_end": days[-1],
        "factors": factors, "trade_dates": days, "snapshot_sha256": sha,
        "issues": list(dict.fromkeys(issues)),
    }
    payload["persisted_receipt"] = horizon_hash_v1(
        {"payload": payload, "dependency_ids": sorted(ids), "computed_at": computed_at})
    return register_version(conn, user_id=user_id, licence_id=licence_id, code=code,
                            data_date=trade_dates[-1], source_key="cumulative", source_version=sha,
                            transform_version=transform_version, payload=payload,
                            dependency_ids=ids, computed_at=computed_at)


class Factor(TypedDict):
    date: str
    value: str
    available_at: datetime
    version_id: UUID


class GateResult(TypedDict):
    ok: bool
    gaps: list[str]


@dataclass
class FactorBundle:
    factors: list[Factor]
    dependency_ids: list[UUID]
    snapshot_sha256: str
    coverage: dict[str, str | None]
    gaps: list[str]
    as_of: datetime


def _heads(conn: Connection, user_id: UUID, licence_id: UUID | None, code: str,
           as_of: datetime, snapshot: str | None = None) -> list[RowMapping]:
    # Resolve visible revisions before restricting the snapshot or coverage: a replacement
    # may change either, and filtering its predecessor first could resurrect stale evidence.
    visible = select(versions).where(
        c.user_id == user_id, _scope(licence_id), c.code == code, c.kind == "adjust_factor",
        c.source == "derived", c.available_at <= _aware(as_of),
    ).cte("visible")
    revised = select(visible.c.supersedes_id).where(visible.c.supersedes_id.is_not(None))
    key = [visible.c.licence_id, visible.c.source_key, visible.c.data_date]
    branches = func.count().over(partition_by=key).label("branches")
    heads = select(visible, branches).where(visible.c.id.not_in(revised)).subquery()
    query = select(heads)
    if snapshot is not None:
        query = query.where(heads.c.payload["snapshot_sha256"].astext == snapshot)
    return list(conn.execute(query).mappings())


def _qualified(conn: Connection, row: RowMapping, cutoff: date, snapshot: str) -> bool:
    # The table predates this registrar and its CHECKs do not validate the evidence JSON.
    try:
        validate_payload(row.payload, row.transform_version)
        if row.branches != 1 or row.payload["snapshot_sha256"] != snapshot:
            return False
        deps = _dependencies(conn, row.dependency_ids, row.user_id, row.licence_id, row.code)
        events = _check_materials(deps, row.payload)
        return (all(d <= cutoff for d in events)
                and all(r.available_at <= row.available_at for r in deps)
                and (row.scope == "per_licence") == any(r.scope == "per_licence" for r in deps))
    except ValueError:
        return False


def _overlaps(row: RowMapping, start: str, end: str) -> bool:
    # Unknown coverage cannot rule out a conflict.
    p = row.payload if isinstance(row.payload, dict) else {}
    a, b = p.get("coverage_start"), p.get("coverage_end")
    return not isinstance(a, str) or not isinstance(b, str) or (a <= end and b >= start)


def read_adjustment_factors(conn: Connection, *, user_id: UUID, licence_id: UUID | None, code: str,
                            dates: Sequence[date], as_of: datetime, snapshot_sha256: str,
                            ) -> FactorBundle:
    heads = _heads(conn, user_id, licence_id, code, as_of, snapshot_sha256)
    factors: list[Factor] = []
    gaps = []
    used: dict[UUID, RowMapping] = {}
    cutoff = as_of.astimezone(BEIJING).date()
    requested = sorted(set(dates))
    heads = [r for r in heads if requested and
             _overlaps(r, requested[0].isoformat(), requested[-1].isoformat())]
    values = {r.id: {v["date"]: v["value"] for v in r.payload["factors"]}
              for r in heads if _qualified(conn, r, cutoff, snapshot_sha256)}
    for day in requested:
        d = day.isoformat()
        candidates = [r for r in heads if _overlaps(r, d, d)]
        if len(candidates) == 1 and candidates[0].id in values and day <= cutoff:
            r = candidates[0]
            used[r.id] = r
            if (d in values[r.id]
                    and f"{MISSING}:{d}" not in r.payload["issues"]
                    and MISSING not in r.payload["issues"]):
                factors.append({"date": d, "value": values[r.id][d], "available_at": r.available_at,
                                    "version_id": r.id})
                continue
        gaps.append(f"{MISSING}:{d}")
    coverage = {
        "coverage_start": min((r.payload["coverage_start"] for r in used.values()), default=None),
        "coverage_end": max((r.payload["coverage_end"] for r in used.values()), default=None),
    }
    dependencies = sorted({i for r in used.values() for i in r.dependency_ids})
    return FactorBundle(factors, dependencies, snapshot_sha256, coverage, gaps, as_of)


def to_prepare_factors(bundle: FactorBundle) -> list[Payload]:
    if not bundle.factors:
        return []
    rows: list[Payload] = [
        {"date": r["date"], "value": r["value"], "available_at": r["available_at"].isoformat()}
        for r in bundle.factors
    ]
    # Bound prepare's sparse-observation carry at every explicitly unresolved request date.
    rows.extend({"date": g.removeprefix(MISSING + ":"), "value": None,
                     "available_at": bundle.as_of.isoformat()} for g in bundle.gaps)
    return sorted(rows, key=lambda r: r["date"])


def formal_rerun_gate(conn: Connection, *, user_id: UUID, licence_id: UUID | None,
                      codes: Sequence[str], window_first_day: date, T: date, as_of: datetime,  # noqa: N803
                      snapshot_sha256: str) -> dict[str, GateResult]:
    _aware(as_of)
    result: dict[str, GateResult] = {}
    first, end = window_first_day.isoformat(), T.isoformat()
    for code in codes:
        heads = _heads(conn, user_id, licence_id, code, as_of)
        window = [r for r in heads if _overlaps(r, first, end)]
        missing = set()
        if (len(window) != 1 or not window_first_day <= T <= as_of.astimezone(BEIJING).date()
                or not _qualified(conn, window[0], T, snapshot_sha256)):
            missing.add(first)
        else:
            r = window[0]
            p = r.payload
            if (not _overlaps(r, first, first)
                    or r.available_at.astimezone(BEIJING).date() > window_first_day):
                missing.add(first)
            if not _overlaps(r, end, end):
                missing.add(end)
            required = {first, *(d for d in p["trade_dates"] if first <= d <= end)}
            missing.update(required - {f["date"] for f in p["factors"]})
            for issue in p["issues"]:
                if issue.startswith(MISSING):
                    suffix = issue.removeprefix(MISSING + ":")
                    missing.add(suffix if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", suffix)
                                else first)
        result[code] = {"ok": not missing, "gaps": [f"{MISSING}:{d}" for d in sorted(missing)]}
    return result
