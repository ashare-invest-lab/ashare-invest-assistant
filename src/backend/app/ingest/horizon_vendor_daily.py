"""Prepare and publish an owned Mairui close using the shared Horizon write boundary."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, Text, func, insert, select, text, update
from sqlalchemy import cast as sql_cast

from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import raw_payloads, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.features import horizon_adjust_factors as af
from app.features.horizon_adjust_identity import (
    MAIRUI,
    OBSERVATION_STEP,
    RULING_STEP,
    event_key,
    lock_observation,
    observation_scope_key,
)
from app.features.horizon_adjust_publication import (
    PUBLICATION_POLICY,
    decision_cutoff,
    publish_committed,
)
from app.features.horizon_zero_events import ZeroProof, attestation_digest, day, identifier
from app.ingest import horizon_adjust_inputs as inputs
from app.ingest.adjusted_jnfh_package import ParsedJnfhEvent, reconcile_price_edges
from app.ingest.horizon_adjust_evidence import (
    DB_ENDPOINT,
    DB_RECEIPT_STEP,
    _check_days,
    _not_implemented_in_window,
    _utc,
    vendor_bar_evidence,
)
from app.ingest.horizon_vendor_inputs import (
    VendorPackage,
    VendorRefusedError,
    _rights_heads,
    current_package,
    hfq_rows,
    register_package_observation,
    require,
)

c = horizon_input_versions.c
run = pipeline_runs.c
cal = trading_calendar.c
TRANSFORM = "owned-mairui-cumulative-v1"


@dataclass(frozen=True)
class VendorWindow:
    days: tuple[date, ...]
    checked: tuple[date, ...]
    events: tuple[ParsedJnfhEvent, ...]


@dataclass(frozen=True)
class VerifiedEmptyJnfhPackage(VendorWindow):
    """A verified package with no implemented events in the checked window."""

    receipt_id: UUID
    package_sha256: str


@dataclass(frozen=True)
class Prepared:
    proof: ZeroProof
    payload: af.Payload
    rights_ids: tuple[UUID, ...]
    references: tuple[date, ...]
    window: VendorWindow


def material_window(
    conn: Connection,
    code: str,
    start: date,
    anchor: date,
    pkg: VendorPackage,
    floor: date | None,
) -> VendorWindow:
    require(start <= anchor, "window_calendar_incomplete")
    while True:
        selected = tuple(ev for ev in pkg.events if start <= ev.ex_date <= anchor)
        if not selected:
            break
        previous = conn.scalar(
            select(func.max(cal.date)).where(
                cal.date < selected[0].ex_date,
                cal.is_open.is_(True),
            )
        )
        require(previous is not None, "reference_calendar_missing")
        if previous is not None and previous >= start:
            break
        start = cast(date, previous)
    require(floor is None or start >= floor, "mairui_jnfh_coverage_short")
    try:
        blocked = any(_not_implemented_in_window(row, start, anchor) for row in pkg.rows)
    except (ValueError, TypeError) as exc:
        raise VendorRefusedError("mairui_jnfh_unimplemented_in_window") from exc
    require(not blocked, "mairui_jnfh_unimplemented_in_window")
    calendar = conn.execute(
        select(cal.date, cal.is_open)
        .where(
            cal.date.between(start, anchor),
        )
        .order_by(cal.date)
    ).all()
    days = tuple(row.date for row in calendar if row.is_open)
    require(
        len(calendar) == (anchor - start).days + 1 and days and days[-1] == anchor,
        "window_calendar_incomplete",
    )
    if selected:
        return VendorWindow(days, days, selected)
    checked = _check_days(
        conn,
        code,
        ZeroProof(MAIRUI, {}, {}, days[0], anchor, days),
        not pkg.events,
    )
    return VerifiedEmptyJnfhPackage(days, checked, (), pkg.id, pkg.digest)


def _hfq_descriptors(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    dates: tuple[date, ...],
) -> list[af.Payload]:
    bars = hfq_rows(conn, licence, code, dates)
    require(bars.keys() == set(dates), "mairui_hfq_bars_incomplete")
    r = raw_payloads.c
    receipts = (
        conn.execute(
            select(r.id, r.fetched_at, run.stats)
            .join(
                pipeline_runs,
                run.stats["receipt_id"].astext == sql_cast(r.id, Text),
            )
            .where(
                r.endpoint == DB_ENDPOINT,
                r.status == "200:processed",
                r.fetched_at.in_([bar.fetched_at for bar in bars.values()]),
                run.kind == "daily_batch",
                run.status == "ok",
                run.step == DB_RECEIPT_STEP,
                run.stats["owner"].astext == str(owner),
                run.stats["licence"].astext == str(licence),
                run.stats["code"].astext == code,
            )
        )
        .mappings()
        .all()
    )
    selected = {}
    for trade_day in dates:
        candidates = [
            r
            for r in receipts
            if r.fetched_at == bars[trade_day].fetched_at
            and day(r.stats.get("st")) <= trade_day <= day(r.stats.get("et"))
        ]
        require(len(candidates) == 1, "zero_event_db_receipt_mismatch")
        receipt = candidates[0]
        selected[receipt.id] = {
            "id": str(receipt.id),
            "st": receipt.stats["st"],
            "et": receipt.stats["et"],
        }
    return [selected[key] for key in sorted(selected)]


def _capture(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    pkg: VendorPackage,
    window: VendorWindow,
    heads: dict[date, RowMapping],
    key: str,
    now: datetime,
) -> Prepared:
    days, last = window.days, window.days[-1]
    iso_days = [item.isoformat() for item in days]
    descriptors = _hfq_descriptors(conn, owner, licence, code, window.checked)
    evidence = {
        **pkg.evidence,
        "coverage_start": iso_days[0],
        "coverage_end": iso_days[-1],
        "reconciled_days": len(days),
        "db_raw_payload_ids": [r["id"] for r in descriptors],
        "db_receipts": descriptors,
    }
    attestation = {
        "basis": "licensed_vendor_dual_proof",
        "trade_date": last.isoformat(),
        "licence_id": str(licence),
        "jnfh_fetched_at": _utc(pkg.fetched_at),
    }
    proof = ZeroProof(MAIRUI, evidence, attestation, days[0], last, days)
    materials = vendor_bar_evidence(conn, owner, licence, code, proof, window.checked, now)
    edges = reconcile_price_edges(window.checked, materials.prices, window.events)
    evidence["hfq_span_sha256"] = materials.digest
    raw, adj = materials.pairs[last, "none"], materials.pairs[last, "hfq"]
    attestation["bars_final_fetched_at"] = _utc(max(raw.fetched_at, adj.fetched_at))
    attestation["attestation_sha256"] = attestation_digest(proof)
    values = {window.checked[0]: Decimal(1)}
    for edge in edges:
        values[edge.current] = values[edge.prior] * edge.expected
    payload: af.Payload = {
        "trade_dates": iso_days,
        "coverage_start": iso_days[0],
        "coverage_end": iso_days[-1],
        "snapshot_sha256": key,
        "transform_version": TRANSFORM,
        "issues": [],
        "factors": [{"date": d.isoformat(), "value": format(values[d], "f")} for d in days],
        "algo_audit": {"price_edges": [edge.audit() for edge in edges]},
        "integrity_audit": {
            "evidence": evidence,
            "source_receipt": af.horizon_hash_v1(evidence),
            "publication_policy": PUBLICATION_POLICY,
        },
    }
    active = {
        d: r
        for d, r in heads.items()
        if days[0] <= d <= last and r.payload.get("retracted") is not True
    }
    require(active.keys() == {ev.ex_date for ev in window.events}, "zero_event_active_head")
    if not isinstance(window, VerifiedEmptyJnfhPackage):
        payload["algo_audit"]["source"] = MAIRUI
        rights_ids = tuple(active[ev.ex_date].id for ev in window.events)
        references = tuple(
            sorted({days[bisect_left(days, ev.ex_date) - 1] for ev in window.events})
        )
    else:
        require(
            window.receipt_id == pkg.id and window.package_sha256 == pkg.digest,
            "zero_event_observation_receipt_mismatch",
        )
        payload.update(
            zero_events=True,
            basis="zero_events",
            zero_events_source={
                "source": MAIRUI,
                "records_verified": True,
                **{
                    k: evidence[k]
                    for k in (
                        "package_sha256",
                        "jnfh_raw_payload_id",
                        "hfq_span_sha256",
                        "reconciled_days",
                    )
                },
            },
        )
        payload["integrity_audit"]["source_attestation"] = attestation
        rights_ids, references = (), (last,)
    return Prepared(proof, payload, rights_ids, references, window)


def _append_observation(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    anchor: date,
    pkg: VendorPackage,
    seen: datetime,
    prepared: Prepared,
) -> UUID:
    scope = observation_scope_key(owner, MAIRUI, code, licence)
    evidence = prepared.proof.evidence
    stats = {
        "scope_key": scope,
        "evidence": evidence,
        "persisted_receipt": af.horizon_hash_v1(evidence),
        "attestation_sha256": prepared.proof.attestation["attestation_sha256"],
    }
    prior = (
        conn.execute(
            select(pipeline_runs)
            .where(
                run.kind == "daily_batch",
                run.status == "ok",
                run.step == OBSERVATION_STEP,
                run.stats["scope_key"].astext == scope,
            )
            .order_by(run.started_at.desc(), run.finished_at.desc(), run.id.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if prior is not None and prior.started_at >= pkg.fetched_at:
        require(
            prior.started_at == pkg.fetched_at and prior.stats == stats, "snapshot_out_of_order"
        )
        return cast(UUID, prior.id)
    return cast(
        UUID,
        conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                step=OBSERVATION_STEP,
                run_date=anchor,
                status="ok",
                started_at=pkg.fetched_at,
                finished_at=seen,
                stats=stats,
            )
            .returning(run.id)
        ).scalar_one(),
    )


def _transaction_gates(conn: Connection) -> None:
    conn.execute(text("SET LOCAL lock_timeout = '3s'"))
    conn.execute(text("SET LOCAL statement_timeout = '5s'"))


def _same_package(
    conn: Connection,
    code: str,
    licence: UUID,
    anchor: date,
    pkg: VendorPackage,
    seen: datetime,
) -> None:
    current = current_package(conn, code, licence, anchor, seen)
    require(current is not None and current.id == pkg.id, "snapshot_out_of_order")


def _ruling(
    conn: Connection,
    owner: UUID,
    licence: UUID,
    code: str,
    prepared: Prepared,
    observation: UUID,
    reference: UUID,
    seen: datetime,
) -> None:
    proof = prepared.proof
    conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch",
            step=RULING_STEP,
            run_date=proof.anchor,
            status="ok",
            started_at=seen,
            finished_at=seen,
            stats={
                "scope_key": observation_scope_key(owner, MAIRUI, code, licence),
                "user_id": str(owner),
                "licence_id": str(licence),
                "code": code,
                "K": prepared.payload["snapshot_sha256"],
                "evidence": proof.evidence,
                "attestation_sha256": proof.attestation["attestation_sha256"],
                "complete_observation_id": str(observation),
                "reference_bar_version_id": str(reference),
                "coverage_start": proof.start.isoformat(),
                "coverage_end": proof.anchor.isoformat(),
                "trade_dates_sha256": af.horizon_hash_v1(prepared.payload["trade_dates"]),
            },
        )
    )


def produce_vendor_close(
    engine: Engine,
    *,
    owner: UUID,
    licence: UUID,
    code: str,
    start: date,
    anchor: date,
    package: VendorPackage,
    floor: date | None = None,
) -> UUID:
    """Commit licensed facts first, then atomically derive and witness the committed row."""
    key = event_key(MAIRUI, code, licence)
    cutoff = decision_cutoff(anchor)
    failure: ValueError | None = None
    prepared = observation = None
    with engine.begin() as conn:
        _transaction_gates(conn)
        lock_observation(conn, owner, MAIRUI, code, licence)
        seen = af._persisted_at(conn)
        require(seen < cutoff, "derivation_outside_cutoff")
        af._require_owned_close_scope(
            conn, owner, licence, code, anchor, seen, local_vendor_derivation=True,
        )
        _same_package(conn, code, licence, anchor, package, seen)
        heads = register_package_observation(
            conn, owner, licence, code, anchor, package, floor, seen
        )
        try:
            with conn.begin_nested():
                window = material_window(conn, code, start, anchor, package, floor)
                prepared = _capture(conn, owner, licence, code, package, window, heads, key, seen)
        except ValueError as exc:
            failure = exc
        if prepared is not None:
            observation = _append_observation(
                conn, owner, licence, code, anchor, package, seen, prepared
            )
    if failure is not None:
        raise failure
    if prepared is None or observation is None:
        raise VendorRefusedError("mairui_hfq_bars_incomplete")

    with engine.begin() as conn:
        _transaction_gates(conn)
        lock_observation(conn, owner, MAIRUI, code, licence)
        seen = af._persisted_at(conn)
        require(seen < cutoff, "derivation_outside_cutoff")
        af._require_owned_close_scope(
            conn, owner, licence, code, anchor, seen, local_vendor_derivation=True,
        )
        _same_package(conn, code, licence, anchor, package, seen)
        materials = vendor_bar_evidence(
            conn,
            owner,
            licence,
            code,
            prepared.proof,
            prepared.window.checked,
            seen,
        )
        require(
            materials.digest == prepared.proof.evidence["hfq_span_sha256"],
            "zero_event_observation_receipt_mismatch",
        )
        edges = reconcile_price_edges(
            prepared.window.checked, materials.prices, prepared.window.events
        )
        require(
            [edge.audit() for edge in edges] == prepared.payload["algo_audit"]["price_edges"],
            "mairui_reconcile_mismatch",
        )
        heads = _rights_heads(conn, owner, licence, code, key)
        expected = tuple(heads[ev.ex_date].id for ev in prepared.window.events)
        require(expected == prepared.rights_ids, "event_head_conflict")
        references = [
            inputs.register_reference_close(
                conn,
                owner=owner,
                licence=licence,
                code=code,
                bar=materials.pairs[d, "none"],
                now=seen,
            )
            for d in prepared.references
        ]
        if not prepared.window.events:
            _ruling(conn, owner, licence, code, prepared, observation, references[0], seen)
        rows = af._dependencies(conn, [*prepared.rights_ids, *references], owner, licence, code)
        version = af._store(
            conn,
            owner,
            licence,
            code,
            anchor,
            "cumulative",
            key,
            TRANSFORM,
            prepared.payload,
            rows,
            None,
            produced=True,
        )
        digest = conn.execute(select(c.version_hash).where(c.id == version)).scalar_one()
        raw_ids = {
            package.id,
            *(identifier(i) for i in prepared.proof.evidence["db_raw_payload_ids"]),
        }
        pinned = set(
            conn.scalars(
                update(raw_payloads)
                .where(
                    raw_payloads.c.id.in_(raw_ids),
                    raw_payloads.c.status == "200:processed",
                )
                .values(pinned=True)
                .returning(raw_payloads.c.id)
            )
        )
        require(pinned == raw_ids, "zero_event_db_receipt_mismatch")
        require(af._persisted_at(conn) < cutoff, "derivation_outside_cutoff")
    if not publish_committed(
        engine,
        version_id=version,
        user_id=owner,
        licence_id=licence,
        code=code,
        anchor=anchor,
        version_hash=digest,
    ):
        raise VendorRefusedError("derivation_outside_cutoff")
    return version
