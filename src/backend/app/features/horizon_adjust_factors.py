"""PIT registration and consumption of immutable horizon adjustment factors."""

import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from operator import itemgetter
from types import SimpleNamespace
from typing import Any, Final, TypedDict, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.licences import user_data_licence_holds, user_data_licence_status
from app.features.pipeline import prepare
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


#: Sources a kind may name (contract horizon-inputs-base §3.1). ``mairui`` and ``mairui_jnfh``
#: only go with ``per_licence``, ``fake`` only with the synthetic scope.
LEGAL_SOURCES: Final = {
    "daily_bar": ("fake", "mairui"),
    "ex_rights": ("fake", "tdx_gbbq", "mairui_jnfh"),
}
PER_LICENCE_SOURCES: Final = frozenset({"mairui", "mairui_jnfh"})


def _legal_source(row: RowMapping) -> bool:
    return (row.source in LEGAL_SOURCES.get(row.kind, ())
            and (row.source == "fake") == (row.scope == "synthetic")
            and (row.source not in PER_LICENCE_SOURCES or row.scope == "per_licence"))


def _proves_package(conn: Connection, *, user_id: UUID, licence_id: UUID, code: str,
                    payload: Payload, available_at: datetime) -> bool:
    """A per-licence Mairui JNFH event: a licence that is still the owner's, and its package.

    A deleted, stopped or admin-held licence proves nothing, so nothing derived under it can be
    registered or read. A short sending pause is not a revocation and does not count here.
    """
    # Imported here: the package proof sits in the ingest stack.
    from app.ingest.adjusted_jnfh_package import verify_jnfh_dependency_proof

    status, hold = user_data_licence_status.c, user_data_licence_holds.c
    usable = conn.scalar(select(status.id).where(
        status.id == licence_id, status.user_id == user_id, status.deleted_at.is_(None),
        status.status == "active",
        ~select(hold.user_id).where(hold.user_id == user_id).exists(),
    ).limit(1))
    if usable is None:
        return False
    return verify_jnfh_dependency_proof(
        conn, user_id=user_id, licence_id=licence_id, code=code, payload=payload,
        available_at=available_at,
    )


def register_version_at(conn: Connection, *, user_id: UUID, licence_id: UUID, kind: str,
                        source: str, code: str, data_date: date, source_key: str,
                        source_version: str, transform_version: str, payload: Payload,
                        first_seen_at: datetime, available_at: datetime) -> UUID:
    """The registration gate for one original per-licence input version.

    The caller states the instant the material actually became visible and the instant it could
    first be referenced; neither is derived from the event day. The payload carries the receipt
    of the persisted material (contract §3.4). A Mairui JNFH event must carry the proof of its
    package. The same material at the same instants is one version: replaying it returns the
    stored row and never adds another.
    """
    _require(isinstance(user_id, UUID) and isinstance(licence_id, UUID) and isinstance(code, str)
             and code.strip(), "invalid_version_key")
    _require(isinstance(payload, dict) and payload.get("code", code) == code, "dependency_code")
    receipt = payload.get("persisted_receipt")
    _require(isinstance(receipt, str) and receipt.strip(), "persisted_receipt_required")
    probe = cast(RowMapping, SimpleNamespace(kind=kind, source=source, scope="per_licence"))
    _require(_legal_source(probe), "dependency_source")
    _require(all(isinstance(x, str) and x.strip()
                 for x in (source_key, source_version, transform_version)), "invalid_version_key")
    _require(_aware(first_seen_at) <= _aware(available_at), "dependency_visibility_unknown")
    if source == "mairui_jnfh":
        _require(_proves_package(conn, user_id=user_id, licence_id=licence_id, code=code,
                                 payload=payload, available_at=available_at), "dependency_proof")
    values: Payload = {
        "user_id": user_id, "licence_id": licence_id, "kind": kind, "source": source, "code": code,
        "data_date": data_date, "source_key": source_key, "scope": "per_licence",
        "source_version": source_version, "payload": payload,
        "transform_version": transform_version, "dependency_ids": [], "supersedes_id": None,
        "computed_at": None, "first_seen_at": first_seen_at, "available_at": available_at,
    }
    stmt = insert(versions).values(
        **values, id=uuid4(), version_hash=horizon_hash_v1(values),
    ).on_conflict_do_nothing(index_elements=list(VERSION_KEY))
    inserted = conn.scalar(stmt.returning(c.id))
    if inserted is not None:
        return cast(UUID, inserted)
    key = {k: values[k] for k in VERSION_KEY if k != "version_hash"}
    existing = conn.execute(select(versions).filter_by(**key)).one()
    _require(all(existing._mapping[k] == v for k, v in values.items()), "version_hash_conflict")
    return cast(UUID, existing.id)


def _dependencies(conn: Connection, ids: Sequence[UUID], user_id: UUID, licence_id: UUID | None,
                  code: str) -> list[RowMapping]:
    _require(isinstance(ids, Sequence) and all(isinstance(i, UUID) for i in ids),
             "invalid_dependencies")
    _require(isinstance(user_id, UUID) and (licence_id is None or isinstance(licence_id, UUID))
             and isinstance(code, str) and code.strip(), "invalid_version_key")
    rows = list(conn.execute(select(versions).where(
        c.id.in_(ids), c.user_id == user_id, _scope(licence_id), c.code == code,
    )).mappings())
    _require(rows and len(rows) == len(ids), "invalid_dependencies")
    synthetic = {r.scope == "synthetic" or r.source == "fake" for r in rows}
    _require(len(synthetic) == 1, "mixed_synthetic_dependency")
    for r in rows:
        _require(_legal_source(r), "dependency_source")
        _require(isinstance(r.payload, dict) and r.payload.get("code", code) == code,
                 "dependency_code")
        _require(r.kind != "ex_rights" or r.payload.get("retracted") is not True,
                 "retracted_dependency")
        _require(r.available_at is not None, "dependency_visibility_unknown")
        if r.source == "mairui_jnfh":
            # Checked on every use, so a package that stops proving itself stops being read.
            _require(r.licence_id is not None and _proves_package(
                conn, user_id=r.user_id, licence_id=r.licence_id, code=code, payload=r.payload,
                available_at=r.available_at), "dependency_proof")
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


def _require_complete_calendar(days: Sequence[date], bar_dates: Iterable[date]) -> None:
    if days:
        _require({d for d in bar_dates if days[0] <= d <= days[-1]} <= set(days),
                 "trade_dates_incomplete")


def _check_materials(rows: Sequence[RowMapping], payload: Payload) -> dict[date, datetime]:
    """First instant at which each event and its own preceding close are both visible."""
    _require(_snapshot(rows) == payload["snapshot_sha256"], "snapshot_sha256")
    closes = _raw_closes(rows)
    _require(closes, "reference_bar_required")
    days = [_day(d) for d in payload["trade_dates"]]
    _require_complete_calendar(days, closes)
    bar_times = {r.data_date: r.available_at for r in rows if r.kind == "daily_bar"}
    event_times: dict[date, datetime] = {}
    for r in rows:
        if r.kind != "ex_rights":
            continue
        event = _day(r.payload.get("ex_date"))
        index = bisect_left(days, event)
        prior = days[index - 1] if index else None
        price = closes.get(prior) if prior is not None else None
        if payload["factors"] and event.isoformat() <= payload["factors"][-1]["date"]:
            _require(price is not None and price > 0, "reference_bar_required")
        visible = max(r.available_at, bar_times.get(prior, r.available_at))
        event_times[event] = max(visible, event_times.get(event, visible))
    return event_times


def _persisted_at(conn: Connection) -> datetime:
    return _aware(conn.execute(select(func.clock_timestamp())).scalar_one())


def _dependency_scope(rows: Sequence[RowMapping]) -> str:
    return "per_licence" if any(r.scope == "per_licence" for r in rows) else rows[0].scope


def register_version(conn: Connection, *, user_id: UUID, licence_id: UUID | None, code: str,
                     data_date: date, source_key: str, source_version: str, transform_version: str,
                     payload: Payload, dependency_ids: Sequence[UUID],
                     supersedes_id: UUID | None = None, kind: str = "adjust_factor",
                     source: str = "derived") -> UUID:
    _require((kind, source) == ("adjust_factor", "derived"), "kind_source")
    _require(type(data_date) is date and all(isinstance(x, str) and x.strip()
             for x in (source_key, source_version)), "invalid_version_key")
    validate_payload(payload, transform_version)
    rows = _dependencies(conn, dependency_ids, user_id, licence_id, code)
    return _store(conn, user_id, licence_id, code, data_date, source_key, source_version,
                  transform_version, payload, rows, supersedes_id)


def _store(conn: Connection, user_id: UUID, licence_id: UUID | None, code: str, data_date: date,
           source_key: str, source_version: str, transform_version: str, payload: Payload,
           rows: Sequence[RowMapping], supersedes_id: UUID | None, *,
           produced: bool = False) -> UUID:
    scope = _dependency_scope(rows)
    logical = {"user_id": user_id, "licence_id": licence_id if scope == "per_licence" else None,
               "kind": "adjust_factor", "source": "derived", "code": code, "data_date": data_date,
               "source_key": source_key}
    ids = sorted(r.id for r in rows)
    if "dependency_ids" in payload:
        _require(payload["dependency_ids"] == [str(i) for i in ids], "invalid_dependencies")
    # Serialize inspection and append even when two producers both see an empty series.
    lock_key = func.hashtextextended(horizon_hash_v1(logical), 0)
    conn.execute(select(func.pg_advisory_xact_lock(lock_key)))
    computed_at = _persisted_at(conn)
    today = computed_at.astimezone(BEIJING).date()
    _require(max(payload["trade_dates"], default="") <= today.isoformat(), "future_trade_date")
    _require(max(_check_materials(rows, payload)) <= today, "event_not_effective")
    latest = max(r.available_at for r in rows)
    if produced:
        _require(latest <= computed_at, "dependency_not_visible")
        heads = _heads(conn, **logical)
        _require(len(heads) <= 1, "conflicting_revisions")

        def with_receipt(stamp: datetime) -> Payload:
            evidence = {"payload": payload, "dependency_ids": ids, "computed_at": stamp}
            return payload | {"persisted_receipt": horizon_hash_v1(evidence)}

        if heads:
            head, = heads
            if (head.scope == scope and head.payload == with_receipt(head.computed_at)
                    and head.dependency_ids == ids
                    and head.source_version == source_version
                    and head.transform_version == transform_version):
                return cast(UUID, head.id)
            supersedes_id = head.id
        payload = with_receipt(computed_at)
        validate_payload(payload, transform_version)
    elif supersedes_id is not None:
        _require(isinstance(supersedes_id, UUID) and conn.scalar(
            select(c.id).filter_by(**logical).where(c.id == supersedes_id)), "invalid_supersedes")
    values = dict(**logical, scope=scope, source_version=source_version, payload=payload,
                  transform_version=transform_version, dependency_ids=ids,
                  supersedes_id=supersedes_id)
    if not produced:
        existing_id = conn.scalar(select(c.id).filter_by(**values))
        if existing_id is not None:
            return cast(UUID, existing_id)
    values.update(computed_at=computed_at, first_seen_at=computed_at,
                  available_at=max(latest, computed_at))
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
                           daily_bar_version_ids: Sequence[UUID],
                           transform_version: str, algo_audit: Payload, integrity_audit: Payload,
                           ) -> UUID:
    _require(trade_dates and all(type(d) is date for d in trade_dates)
             and list(trade_dates) == sorted(set(trade_dates)), "trade_dates")
    days = [d.isoformat() for d in trade_dates]
    ids = [*ex_rights_version_ids, *daily_bar_version_ids]
    rows = _dependencies(conn, ids, user_id, licence_id, code)
    sha = _snapshot(rows)
    events: list[AdjustmentEvent] = []
    for r in rows:
        p = r.payload
        if r.id in ex_rights_version_ids:
            _require(r.kind == "ex_rights", "dependency_kind")
            ex_day = _day(p.get("ex_date"))
            _require(ex_day <= trade_dates[-1], "event_not_effective")
            events.append(AdjustmentEvent(code=code, ex_date=ex_day, snapshot_sha256=sha,
                          cash_per_share=_decimal(p.get("cash_per_share")),
                          rights_price=_decimal(p.get("rights_price")),
                          bonus_ratio=_decimal(p.get("bonus_ratio")),
                          rights_ratio=_decimal(p.get("rights_ratio"))))
        else:
            _require(r.kind == "daily_bar", "dependency_kind")
    raw = _raw_closes(rows)
    _require_complete_calendar(trade_dates, raw)
    closes = {d: v for d, v in raw.items() if v is not None}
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
    return _store(conn, user_id, licence_id, code, trade_dates[-1], "cumulative", sha,
                  transform_version, payload, rows, None, produced=True)


class Factor(TypedDict):
    date: str
    value: str
    available_at: datetime
    version_id: UUID


class GateResult(TypedDict):
    recomputed: bool
    version_ids: list[UUID]
    computed_at: datetime | None
    available_at: datetime | None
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


def _heads(conn: Connection, *criteria: ColumnElement[bool], **logical: object) -> list[RowMapping]:
    visible = select(versions).filter_by(**logical).where(*criteria).cte("visible")
    successor = visible.alias()
    key = ("licence_id", "source_key", "data_date")
    revised = select(successor.c.id).where(successor.c.supersedes_id == visible.c.id, *(
        successor.c[k].is_not_distinct_from(visible.c[k]) for k in key)).exists()
    branches = func.count().over(partition_by=[visible.c[k] for k in key]).label("branches")
    return list(conn.execute(select(visible, branches).where(~revised)).mappings())


def _visible(conn: Connection, user_id: UUID, licence_id: UUID | None, code: str,
             as_of: datetime, version_id: UUID | None = None) -> list[RowMapping]:
    criteria = (_scope(licence_id), c.available_at <= _aware(as_of))
    logical = {"user_id": user_id, "kind": "adjust_factor", "source": "derived", "code": code}
    if version_id is None:
        return _heads(conn, *criteria, **logical)
    stmt = select(versions).filter_by(**logical).where(*criteria, c.id == version_id)
    return list(conn.execute(stmt).mappings())


def _event_visibility(conn: Connection, row: RowMapping) -> dict[date, datetime] | None:
    try:
        validate_payload(row.payload, row.transform_version)
        _require(row.get("branches", 1) == 1, "version_conflict")
        deps = _dependencies(conn, row.dependency_ids, row.user_id, row.licence_id, row.code)
        _require(_dependency_scope(deps) == row.scope and all(r.available_at <= row.available_at
                 for r in deps), "invalid_dependencies")
        return _check_materials(deps, row.payload)
    except ValueError:
        return None


def _issue_dates(payload: Payload, prefix: str = MISSING) -> set[str]:
    days = set()
    for issue in payload["issues"]:
        if issue.startswith(prefix):
            try:
                days.add(str(_day(issue.rpartition(":")[2])))
            except ValueError:
                days.add("")  # Undated issue blocks the entire version.
    return days


def _overlaps(row: RowMapping, start: str, end: str) -> bool:
    # Unknown coverage cannot rule out a conflict.
    p = row.payload if isinstance(row.payload, dict) else {}
    a, b = p.get("coverage_start"), p.get("coverage_end")
    return not isinstance(a, str) or not isinstance(b, str) or (a <= end and b >= start)


def read_adjustment_factors(conn: Connection, *, user_id: UUID, licence_id: UUID | None, code: str,
                            dates: Sequence[date], as_of: datetime, snapshot_sha256: str,
                            version_id: UUID | None = None, anchor: date | None = None,
                            ) -> FactorBundle:
    heads = _visible(conn, user_id, licence_id, code, as_of, version_id)
    return _read(conn, heads, dates, as_of, snapshot_sha256, anchor=anchor)


def _observed_factor(row: RowMapping, day: date, events: dict[date, datetime],
                     gap_dates: set[str], cutoff: datetime | None) -> Factor | None:
    d = day.isoformat()
    observations = row.payload["factors"]
    index = bisect_right(observations, d, key=itemgetter("date"))
    while index and observations[index - 1]["date"] in gap_dates:
        index -= 1
    if not index or "" in gap_dates:
        return None
    prior = observations[index - 1]
    observed = _day(prior["date"])
    if any(prior["date"] < gap <= d for gap in gap_dates):
        return None
    if any(observed < event <= day for event in events):
        return None
    if cutoff is not None and any(event <= day and at > cutoff for event, at in events.items()):
        return None
    return {"date": d, "value": prior["value"], "available_at": row.available_at,
            "version_id": row.id}


def _read(conn: Connection, heads: list[RowMapping], dates: Sequence[date], as_of: datetime,
          snapshot_sha256: str, *, anchor: date | None,
          cutoffs: dict[date, datetime] | None = None) -> FactorBundle:
    factors: list[Factor] = []
    gaps = []
    used: dict[UUID, RowMapping] = {}
    run_day = as_of.astimezone(BEIJING).date()
    last_day = min(anchor, run_day) if anchor is not None else run_day
    requested = sorted(set(dates))
    heads = [r for r in heads if requested and isinstance(r.payload, dict)
             and r.payload.get("snapshot_sha256") == snapshot_sha256
             and _overlaps(r, requested[0].isoformat(), requested[-1].isoformat())]
    evidence = {
        r.id: (events, _issue_dates(r.payload))
        for r in heads if (events := _event_visibility(conn, r)) is not None
    }
    for day in requested:
        d = day.isoformat()
        candidates = [r for r in heads if _overlaps(r, d, d)]
        if len(candidates) == 1 and candidates[0].id in evidence and day <= last_day:
            r = candidates[0]
            events, gap_dates = evidence[r.id]
            # An explicit historical anchor covers earlier sessions. A later event cannot
            # invalidate an observation already supported by effective evidence at the anchor.
            evaluation_day = last_day if anchor is not None else day
            if min(events) <= evaluation_day:
                used[r.id] = r
                cutoff = cutoffs[day] if cutoffs is not None else None
                factor = _observed_factor(r, day, events, gap_dates, cutoff)
                if factor is not None:
                    factors.append(factor)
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


PRICE_FIELDS = ("open", "high", "low", "close")


def _decision_cutoff(day: date) -> datetime:
    return datetime.combine(day, time(17, 30), BEIJING)


def _window_bars(conn: Connection, row: RowMapping, licence_id: UUID | None, first: date,
                 end: date, as_of: datetime) -> dict[date, list[RowMapping]]:
    rows = conn.execute(select(versions).where(
        c.user_id == row.user_id, _scope(licence_id), c.code == row.code, c.kind == "daily_bar",
        c.scope != "synthetic", c.data_date.between(first, end), c.available_at <= as_of,
    )).mappings()
    bars: dict[date, list[RowMapping]] = {}
    for bar in rows:
        if (_legal_source(bar) and isinstance(bar.payload, dict)
                and bar.payload.get("adj_type") == "none"
                and bar.payload.get("code", row.code) == row.code
                and bar.payload.get("trade_date") == bar.data_date.isoformat()):
            bars.setdefault(bar.data_date, []).append(bar)
    return bars


def _prepare_bar(rows: Sequence[RowMapping], cutoff: datetime) -> Payload | None:
    visible = [r for r in rows if r.available_at <= cutoff]
    revised = {(r.source_key, r.supersedes_id) for r in visible}
    heads = [r for r in visible if (r.source_key, r.id) not in revised]
    if len(heads) != 1:
        return None
    row = heads[0]
    bar: Payload = {"trade_date": row.payload["trade_date"]}
    for key in (*PRICE_FIELDS, "amount"):
        value = row.payload.get(key)
        try:
            bar[key] = value if value is not None and Decimal(str(value)).is_finite() else None
        except InvalidOperation:
            bar[key] = None
    # prepare expects complete numeric OHLC on every supplied bar. Omission yields four nulls.
    if any(bar[key] is None for key in PRICE_FIELDS):
        return None
    # 完成证明未接，未验证。此处只按版本持久化回执与非空可见时刻取 is_final。
    return bar | {"first_seen_at": row.first_seen_at.isoformat(),
                  "available_at": row.available_at.isoformat(),
                  "is_final": bool(row.payload.get("persisted_receipt"))}


def _window_gaps(conn: Connection, row: RowMapping, licence_id: UUID | None, first: date,
                 end: date, as_of: datetime, sha: str,
                 cutoff: Callable[[date], datetime]) -> set[str]:
    validate_payload(row.payload, row.transform_version)
    bars = _window_bars(conn, row, licence_id, first, end, as_of)
    declared = {_day(d) for d in row.payload["trade_dates"]}
    days = sorted({end, *(d for d in declared if first <= d <= end), *bars})
    cutoffs = {d: _aware(cutoff(d)) for d in days}
    # row is the immutable version selected at launch, shared by every session and the anchor.
    bundle = _read(conn, [row], days, as_of, sha, anchor=end, cutoffs=cutoffs)
    missing = {g.removeprefix(MISSING + ":") for g in bundle.gaps}
    first_day = first.isoformat()
    if row.payload["coverage_start"] > first_day:
        missing.add(first_day)
    missing.update(d or first_day for d in _issue_dates(row.payload) if not d or d >= first_day)
    missing.update(d or first_day for d in _issue_dates(row.payload, "trade_dates_incomplete"))
    missing.update(d.isoformat() for d in bars.keys() - declared)
    sessions = [d.isoformat() for d in days]
    raw = [bar for d in days if (bar := _prepare_bar(bars.get(d, []), cutoffs[d])) is not None]
    instrument = {"adjust": "none", "currency": "CNY", "price_unit": "CNY/share",
                  "amount_unit": "CNY", "volume_unit": "share", "bars": raw}
    series = prepare(instrument, sessions, as_of=as_of, anchor=end,
                     factors=to_prepare_factors(bundle), registry={})["series"]
    for i, day in enumerate(sessions):
        if any(series[f"f.{key}_qfq"][i] is None for key in PRICE_FIELDS):
            missing.add(day)
    return missing


def formal_rerun_gate(conn: Connection, *, user_id: UUID, licence_id: UUID | None,
                      codes: Sequence[str], window_first_day: date, T: date, as_of: datetime,  # noqa: N803
                      snapshot_sha256: str, eval_cutoff: Callable[[date], datetime] | None = None,
                      ) -> dict[str, GateResult]:
    cutoff = eval_cutoff or _decision_cutoff
    run_day = _aware(as_of).astimezone(BEIJING).date()
    result: dict[str, GateResult] = {}
    first, end = window_first_day.isoformat(), T.isoformat()
    for code in codes:
        heads = _visible(conn, user_id, licence_id, code, as_of)
        window = [r for r in heads if _overlaps(r, first, end)]
        row = window[0] if len(window) == 1 else None
        missing = set()
        if row is None or row.scope == "synthetic" or not window_first_day <= T <= run_day:
            missing.add(first)
        else:
            try:
                missing = _window_gaps(conn, row, licence_id, window_first_day, T, as_of,
                                       snapshot_sha256, cutoff)
            except ValueError:
                missing.add(first)
        recomputed = bool(row and row.available_at > _aware(cutoff(window_first_day)))
        result[code] = {
            "ok": not missing, "gaps": [f"{MISSING}:{d}" for d in sorted(missing)],
            "recomputed": recomputed,
            "version_ids": [row.id] if row else [], "computed_at": row.computed_at if row else None,
            "available_at": row.available_at if row else None,
        }
    return result
