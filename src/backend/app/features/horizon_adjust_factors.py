"""PIT registration and consumption of immutable horizon adjustment factors."""

import json
import re
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from operator import itemgetter
from typing import Any, TypedDict, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import (
    MAIRUI,
    OBSERVATION_STEP,
    RULING_STEP,
    SH_SZ_CODE,
    TDX,
    event_key,
    lock_observation,
    observation_scope_key,
    version_intact,
)
from app.features.horizon_adjust_identity import horizon_hash_v1 as horizon_hash_v1
from app.features.horizon_adjust_publication import (
    PUBLICATION_POLICY,
    decision_cutoff,
    publication_applies,
)
from app.features.horizon_zero_events import ZeroProof, hex_digest, marked, stamp, zero_events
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


def _legal_source(row: RowMapping) -> bool:
    legal = {"daily_bar": ("fake", "mairui"), "ex_rights": ("fake", TDX, MAIRUI)}
    if row.source not in legal.get(row.kind, ()):
        return False
    if row.source == "fake":
        return row.scope == "synthetic" and row.licence_id is None
    if row.source == TDX:
        return row.scope == "public" and row.licence_id is None
    return row.scope == "per_licence" and isinstance(row.licence_id, UUID)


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
        if r.source == MAIRUI:
            _require(isinstance(licence_id, UUID) and r.licence_id == licence_id,
                     "unverified_jnfh_dependency")
            _check_jnfh_dependency(conn, r, user_id, cast(UUID, licence_id), code)
    return rows


def _check_jnfh_dependency(
    conn: Connection, row: RowMapping, owner: UUID, licence: UUID, code: str,
) -> None:
    from app.ingest.adjusted_jnfh_package import verify_jnfh_dependency_proof

    p = row.payload
    key = event_key(MAIRUI, code, licence)
    _require(version_intact(row) and row.source_key == p.get("snapshot_sha256") == key
             and p.get("code") == code and p.get("ex_date") == row.data_date.isoformat()
             and isinstance(p.get("announced_on"), str)
             and row.source_version == p.get("package_sha256")
             and hex_digest(p.get("persisted_receipt"))
             and verify_jnfh_dependency_proof(
                 conn, user_id=owner, licence_id=licence, code=code, payload=p,
                 available_at=row.available_at,
             ), "unverified_jnfh_dependency")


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


def _anchor_reference(
    rows: Sequence[RowMapping], proof: ZeroProof, licence: UUID | None,
) -> RowMapping:
    _require(len(rows) == 1, "zero_events_dependency")
    row = rows[0]
    p = row.payload
    _require(row.kind == "daily_bar" and row.source == "mairui" and row.scope == "per_licence"
             and SH_SZ_CODE.fullmatch(str(row.code)) and isinstance(licence, UUID)
             and row.licence_id == licence and row.data_date == proof.anchor
             and p.get("trade_date") == proof.anchor.isoformat() and p.get("adj_type") == "none"
             and p.get("is_final") is True
             and _decimal(p.get("close")) > 0, "zero_events_dependency")
    return row


def _observation_and_ruling(
    conn: Connection, source: str, owner: UUID, licence: UUID, code: str, proof: ZeroProof,
    reference: RowMapping, key: str, computed_at: datetime,
) -> None:
    scope_key = observation_scope_key(owner, source, code, licence if source == MAIRUI else None)
    ledger = pipeline_runs.c
    stmt = select(pipeline_runs).where(
        ledger.kind == "daily_batch", ledger.status == "ok",
        ledger.stats["scope_key"].astext == scope_key,
    )
    latest = conn.execute(stmt.where(ledger.step == OBSERVATION_STEP).order_by(
        ledger.started_at.desc(), ledger.finished_at.desc(), ledger.id.desc(),
    ).limit(1)).mappings().first()
    ruling = conn.execute(stmt.where(ledger.step == RULING_STEP, ledger.run_date == proof.anchor)
                          .order_by(ledger.started_at.desc(), ledger.finished_at.desc(),
                                    ledger.id.desc()).limit(1)).mappings().first()
    if latest is None or ruling is None:
        raise ValueError("zero_event_ruling_missing")
    same_instant = conn.scalar(select(ledger.id).where(
        ledger.kind == "daily_batch", ledger.status == "ok", ledger.step == OBSERVATION_STEP,
        ledger.stats["scope_key"].astext == scope_key, ledger.started_at == latest.started_at,
        ledger.stats["evidence"].is_distinct_from(latest.stats.get("evidence")),
    ).limit(1))
    _require(same_instant is None, "snapshot_out_of_order")
    origin_at = stamp(proof.evidence["obtained_at"]) if source == TDX else stamp(
        proof.attestation["jnfh_fetched_at"]
    )
    _require(ruling.stats.get("complete_observation_id") == str(latest.id),
             "zero_event_ruling_stale")
    observed, ruled = latest.finished_at, ruling.finished_at
    _require(latest.run_date == proof.anchor and latest.started_at == origin_at
             and observed is not None and ruled is not None
             and latest.started_at <= observed <= ruling.started_at <= ruled <= computed_at,
             "zero_event_observation_receipt_mismatch")
    _require(latest.stats.get("evidence") == proof.evidence
             and latest.stats.get("attestation_sha256") == proof.attestation["attestation_sha256"]
             and latest.stats.get("persisted_receipt") == horizon_hash_v1(proof.evidence),
             "zero_event_observation_receipt_mismatch")
    expected = {
        "user_id": str(owner), "code": code, "licence_id": str(licence), "K": key,
        "evidence": proof.evidence, "attestation_sha256": proof.attestation["attestation_sha256"],
        "coverage_start": proof.start.isoformat(), "coverage_end": proof.anchor.isoformat(),
        "trade_dates_sha256": horizon_hash_v1([d.isoformat() for d in proof.days]),
        "reference_bar_version_id": str(reference.id),
    }
    _require(all(ruling.stats.get(k) == v for k, v in expected.items()),
             "zero_event_ruling_mismatch")
    if source == TDX:
        _require(ruling.stats.get("skipped_checks") == []
                 and proof.evidence.get("bytes") == 4 + proof.evidence["declared_records"] * 29
                 and proof.evidence.get("decoder_version") == "gbbq-bare-v1"
                 and datetime.combine(proof.anchor, time(17, 15), BEIJING) <= computed_at,
                 "zero_event_ruling_mismatch")


def _require_owned_close_scope(
    conn: Connection, owner: UUID, licence: UUID, code: str, data_date: date, now: datetime,
) -> None:
    from app.marketdata.daily_bars import daily_universe
    from app.marketdata.daily_snapshot import active_licence_id

    _require(SH_SZ_CODE.fullmatch(code) and now.astimezone(BEIJING).date() == data_date,
             "adjustment_unsupported_identity")
    _require(active_licence_id(conn, owner, now) == licence
             and code in daily_universe(conn, owner, data_date), "owned_scope_required")


def _check_zero_write(
    conn: Connection, owner: UUID, licence: UUID, code: str, data_date: date,
    source_key: str, source_version: str, payload: Payload, rows: Sequence[RowMapping],
    proof: ZeroProof, now: datetime,
) -> None:
    _require(data_date == proof.anchor, "adjustment_unsupported_identity")
    source = proof.source
    key = event_key(source, code, licence if source == MAIRUI else None)
    source_receipt = payload["integrity_audit"].get("source_receipt")
    _require(source_key == "cumulative" and source_version == payload["snapshot_sha256"] == key
             and source_receipt == horizon_hash_v1(proof.evidence),
             "zero_event_ruling_mismatch")
    reference = _anchor_reference(rows, proof, licence)
    reference_heads = _heads(
        conn, user_id=owner, licence_id=licence, kind="daily_bar", source="mairui",
        code=code, data_date=data_date, source_key="none", scope="per_licence",
    )
    _require(len(reference_heads) == 1 and reference_heads[0].branches == 1
             and reference_heads[0].id == reference.id
             and reference_heads[0].version_hash == reference.version_hash,
             "reference_head_conflict")
    _require(version_intact(reference)
             and datetime.combine(data_date, time(17, 10), BEIJING)
             <= stamp(reference.payload.get("fetched_at")) <= now,
             "zero_event_ruling_mismatch")
    _observation_and_ruling(conn, source, owner, licence, code, proof, reference, key, now)
    scope = "per_licence" if source == MAIRUI else "public"
    source_licence = licence if source == MAIRUI else None
    right_heads = _heads(
        conn, c.data_date.between(proof.start, data_date), user_id=owner, kind="ex_rights",
        scope=scope, licence_id=source_licence, source=source, code=code,
    )
    _require(all(item.branches == 1 and version_intact(item)
                 and item.payload.get("retracted") is True for item in right_heads),
             "zero_event_active_head")
    retracted = conn.scalar(select(c.id).where(
        c.user_id == owner, c.kind == "ex_rights", c.source == source, c.code == code,
        c.scope == scope, c.licence_id == source_licence,
        c.payload["retracted"].as_boolean().is_(True),
        c.available_at >= datetime.combine(data_date, time.min, BEIJING),
        c.available_at < datetime.combine(data_date + timedelta(days=1), time.min, BEIJING),
    ).limit(1))
    _require(retracted is None, "zero_event_after_retraction")
    if source == MAIRUI:
        from app.ingest.horizon_adjust_evidence import check_vendor_evidence

        check_vendor_evidence(conn, owner, licence, code, proof, reference, now)


def _check_materials(rows: Sequence[RowMapping], payload: Payload) -> dict[date, datetime]:
    """First instant at which each event and its own preceding close are both visible."""
    if marked(payload):
        proof = zero_events(payload, rows[0].licence_id)
        _require(proof is not None, "zero_events_dependency")
        proof = cast(ZeroProof, proof)
        _anchor_reference(rows, proof, rows[0].licence_id)
        return {}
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
    has_markers = marked(payload)
    _require(not has_markers or produced, "zero_events_registrable_only_by_producer")
    proof = zero_events(payload, licence_id) if has_markers else None
    sources = {r.source for r in rows if r.kind == "ex_rights"}
    if proof is not None:
        _require(not sources and scope == "per_licence" and isinstance(licence_id, UUID),
                 "zero_events_dependency")
    obs_source = proof.source if proof else next(iter(sources)) if len(sources) == 1 else None
    mairui = (proof is not None and proof.source == MAIRUI) or MAIRUI in sources
    policy = payload["integrity_audit"].get("publication_policy")
    _require(policy is None or (mairui and produced and policy == PUBLICATION_POLICY),
             "invalid_publication_policy")
    if mairui:
        _require(produced and policy == PUBLICATION_POLICY and obs_source == MAIRUI
                 and isinstance(licence_id, UUID), "invalid_publication_policy")
    if produced and obs_source in (TDX, MAIRUI):
        obs_licence = licence_id if obs_source == MAIRUI else None
        lock_observation(conn, user_id, obs_source, code, obs_licence)
    # All writers that need both locks take the observation lock first.
    lock_key = func.hashtextextended(horizon_hash_v1(logical), 0)
    conn.execute(select(func.pg_advisory_xact_lock(lock_key)))
    computed_at = _persisted_at(conn)
    bounded = mairui or proof is not None
    if bounded:
        _require(computed_at < decision_cutoff(data_date), "derivation_outside_cutoff")
        _require_owned_close_scope(conn, user_id, cast(UUID, licence_id), code, data_date,
                                   computed_at)
    if proof is not None:
        _check_zero_write(conn, user_id, cast(UUID, licence_id), code, data_date, source_key,
                          source_version, payload, rows, proof, computed_at)
    elif mairui:
        # Even an internal writer must revalidate the licensed package under both locks.
        rows = _dependencies(conn, ids, user_id, licence_id, code)
        _require(source_key == "cumulative" and source_version == payload["snapshot_sha256"],
                 "unverified_jnfh_dependency")
    today = computed_at.astimezone(BEIJING).date()
    _require(max(payload["trade_dates"], default="") <= today.isoformat(), "future_trade_date")
    _require(max(_check_materials(rows, payload), default=data_date) <= today,
             "event_not_effective")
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
                if bounded:
                    _require(_persisted_at(conn) < decision_cutoff(data_date),
                             "derivation_outside_cutoff")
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
    if bounded:
        # A caller catching the cutoff error must not accidentally commit the inserted row.
        with conn.begin_nested():
            inserted = conn.scalar(stmt.returning(c.id))
            _require(_persisted_at(conn) < decision_cutoff(data_date), "derivation_outside_cutoff")
    else:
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
    _require(all(r.source != MAIRUI for r in rows), "mairui_event_requires_edge_producer")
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
        proof = zero_events(row.payload, row.licence_id)
        if any(d.source == MAIRUI for d in deps) or (proof is not None and proof.source == MAIRUI):
            _require(row.payload["integrity_audit"].get("publication_policy") == PUBLICATION_POLICY,
                     "invalid_publication_policy")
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
                            allow_zero_events: bool = False,
                            ) -> FactorBundle:
    heads = _visible(conn, user_id, licence_id, code, as_of, version_id)
    return _read(conn, heads, dates, as_of, snapshot_sha256, anchor=anchor,
                 allow_zero_events=allow_zero_events)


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
          cutoffs: dict[date, datetime] | None = None,
          allow_zero_events: bool = False) -> FactorBundle:
    factors: list[Factor] = []
    gaps = []
    used: dict[UUID, RowMapping] = {}
    run_day = as_of.astimezone(BEIJING).date()
    last_day = min(anchor, run_day) if anchor is not None else run_day
    requested = sorted(set(dates))
    heads = [r for r in heads if requested and isinstance(r.payload, dict)
             and r.payload.get("snapshot_sha256") == snapshot_sha256
             and _overlaps(r, requested[0].isoformat(), requested[-1].isoformat())]
    evidence = {}
    for row in heads:
        if marked(row.payload) and not allow_zero_events:
            continue
        events = _event_visibility(conn, row)
        if events is None:
            continue
        if (row.payload["integrity_audit"].get("publication_policy") == PUBLICATION_POLICY
                and not publication_applies(conn, row, as_of)):
            continue
        evidence[row.id] = events, _issue_dates(row.payload)
    for day in requested:
        d = day.isoformat()
        candidates = [r for r in heads if _overlaps(r, d, d)]
        if len(candidates) == 1 and candidates[0].id in evidence and day <= last_day:
            r = candidates[0]
            events, gap_dates = evidence[r.id]
            # An explicit historical anchor covers earlier sessions. A later event cannot
            # invalidate an observation already supported by effective evidence at the anchor.
            evaluation_day = last_day if anchor is not None else day
            if (events and min(events) <= evaluation_day) or (allow_zero_events and not events):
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
