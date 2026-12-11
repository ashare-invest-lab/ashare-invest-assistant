"""Inline proof validation for report-only zero-event factors.

Licensed Mairui evidence and derived factors are for the sole account holder's self-use.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from re import fullmatch
from typing import Any
from uuid import UUID

from app.features.horizon_adjust_identity import MAIRUI, TDX, horizon_hash_v1
from app.features.horizon_adjust_publication import BEIJING, decision_cutoff

Payload = dict[str, Any]
MARKERS = {"zero_events", "basis", "zero_events_source"}
TDX_FIELDS = {"source", "snapshot_sha256", "receipt_id", "declared_records", "records_verified"}
TDX_ATTESTATION = {
    "basis",
    "trade_date",
    "file_mtime",
    "receipt_generated_at",
    "attestation_sha256",
}
MAIRUI_FIELDS = {"package_sha256", "jnfh_raw_payload_id", "hfq_span_sha256", "reconciled_days"}
MAIRUI_ATTESTATION = {
    "basis",
    "trade_date",
    "licence_id",
    "jnfh_fetched_at",
    "bars_final_fetched_at",
    "attestation_sha256",
}


@dataclass(frozen=True)
class ZeroProof:
    source: str
    evidence: Payload
    attestation: Payload
    start: date
    anchor: date
    days: tuple[date, ...]


def need(ok: object, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def day(value: object) -> date:
    if isinstance(value, str):
        result = date.fromisoformat(value)
        if result.isoformat() == value:
            return result
    raise ValueError("invalid_date")


def stamp(value: object) -> datetime:
    if isinstance(value, str):
        result = datetime.fromisoformat(value)
        if result.utcoffset() is not None:
            return result
    raise ValueError("invalid_timestamp")


def identifier(value: object) -> UUID:
    if isinstance(value, str):
        result = UUID(value)
        if str(result) == value:
            return result
    raise ValueError("invalid_uuid")


def hex_digest(value: object) -> bool:
    return isinstance(value, str) and fullmatch("[0-9a-f]{64}", value) is not None


def marked(payload: Payload) -> bool:
    audit = payload.get("integrity_audit")
    return bool(MARKERS & payload.keys()) or (
        isinstance(audit, dict) and "source_attestation" in audit
    )


def _tdx(source: Payload, evidence: Payload, audit: Payload, proof: ZeroProof) -> None:
    att = proof.attestation
    need(
        source.keys() == TDX_FIELDS
        and hex_digest(source["snapshot_sha256"])
        and isinstance(source["receipt_id"], str)
        and source["receipt_id"].strip()
        and type(source["declared_records"]) is int
        and source["declared_records"] >= 0,
        "zero_events_source",
    )
    need(
        source["snapshot_sha256"] == evidence.get("gbbq_snapshot_sha256")
        and source["declared_records"] == evidence.get("declared_records")
        and source["receipt_id"] == audit.get("source_receipt"),
        "zero_events_inconsistent",
    )
    need(
        att.keys() == TDX_ATTESTATION and att["basis"] == "client_corroboration",
        "zero_events_attestation",
    )
    mtime, generated, obtained = (
        stamp(att["file_mtime"]),
        stamp(att["receipt_generated_at"]),
        stamp(evidence.get("obtained_at")),
    )
    anchor = proof.anchor
    need(
        mtime.astimezone(BEIJING).date() == anchor
        and mtime <= min(generated, obtained)
        and datetime.combine(anchor, time(17), BEIJING)
        <= generated
        < datetime.combine(anchor, time(17, 15), BEIJING),
        "zero_events_attestation",
    )


def _mairui(source: Payload, audit: Payload, proof: ZeroProof, licence: UUID | None) -> None:
    att, anchor, evidence = proof.attestation, proof.anchor, proof.evidence
    need(
        source.keys() == MAIRUI_FIELDS | {"source", "records_verified"}
        and hex_digest(source["package_sha256"])
        and hex_digest(source["hfq_span_sha256"])
        and type(source["reconciled_days"]) is int
        and source["reconciled_days"] == len(proof.days),
        "zero_events_source",
    )
    identifier(source["jnfh_raw_payload_id"])
    need(
        all(source[k] == evidence.get(k) for k in MAIRUI_FIELDS)
        and audit.get("source_receipt") == horizon_hash_v1(evidence)
        and evidence.get("coverage_start") == proof.start.isoformat()
        and evidence.get("coverage_end") == anchor.isoformat(),
        "zero_events_inconsistent",
    )
    ids, receipts = evidence.get("db_raw_payload_ids"), evidence.get("db_receipts")
    if not isinstance(ids, list) or not ids or not isinstance(receipts, list):
        raise ValueError("zero_events_source")
    need(len(ids) == len(receipts), "zero_events_source")
    need(
        [identifier(item) for item in ids] == sorted({identifier(item) for item in ids}),
        "zero_events_source",
    )
    for expected_id, receipt in zip(ids, receipts, strict=True):
        need(
            isinstance(receipt, dict)
            and receipt.keys() == {"id", "st", "et"}
            and receipt["id"] == expected_id
            and day(receipt["st"]) <= day(receipt["et"]),
            "zero_events_source",
        )
    need(
        att.keys() in (MAIRUI_ATTESTATION, MAIRUI_ATTESTATION | {"client_corroboration"})
        and att["basis"] == "licensed_vendor_dual_proof",
        "zero_events_attestation",
    )
    need(identifier(att["licence_id"]) == licence, "zero_events_attestation")
    if "client_corroboration" in att:
        need(
            isinstance(att["client_corroboration"], dict) and att["client_corroboration"],
            "zero_events_attestation",
        )
    end = decision_cutoff(anchor)
    for key, earliest in (
        ("jnfh_fetched_at", time(3, 30)),
        ("bars_final_fetched_at", time(17, 10)),
    ):
        need(
            datetime.combine(anchor, earliest, BEIJING) <= stamp(att[key]) < end,
            "zero_events_attestation",
        )
    need(att["attestation_sha256"] == attestation_digest(proof), "zero_events_attestation")


def attestation_digest(proof: ZeroProof) -> str:
    fields = {key: proof.attestation[key] for key in MAIRUI_ATTESTATION - {"attestation_sha256"}}
    return horizon_hash_v1({"attestation": fields, "evidence": proof.evidence})


def zero_events(payload: Payload, licence: UUID | None) -> ZeroProof | None:
    """A partial marker can never fall through to the event sequence."""
    if not marked(payload):
        return None
    audit = payload.get("integrity_audit")
    if (
        payload.get("zero_events") is not True
        or payload.get("basis") != "zero_events"
        or not isinstance(audit, dict)
    ):
        raise ValueError("zero_events_flag")
    source, evidence, att = (
        payload.get("zero_events_source"),
        audit.get("evidence"),
        audit.get("source_attestation"),
    )
    if (
        not isinstance(source, dict)
        or not isinstance(evidence, dict)
        or not isinstance(att, dict)
        or source.get("records_verified") is not True
    ):
        raise ValueError("zero_events_source")
    start, anchor = day(payload.get("coverage_start")), day(payload.get("coverage_end"))
    factors, listed = payload.get("factors"), payload.get("trade_dates")
    if not isinstance(listed, list) or not listed or not isinstance(factors, list):
        raise ValueError("zero_events_factor")
    need(len(factors) == len(listed) and payload.get("issues") == [], "zero_events_factor")
    days = tuple(day(item) for item in listed)
    need(
        days == tuple(sorted(set(days)))
        and start <= days[0]
        and days[-1] == anchor
        and all(
            item == {"date": d.isoformat(), "value": "1"}
            for item, d in zip(factors, days, strict=True)
        ),
        "zero_events_factor",
    )
    need(
        att.get("trade_date") == anchor.isoformat() and hex_digest(att.get("attestation_sha256")),
        "zero_events_attestation",
    )
    tag = source.get("source")
    if not isinstance(tag, str) or tag not in (TDX, MAIRUI):
        raise ValueError("zero_events_source")
    proof = ZeroProof(tag, evidence, att, start, anchor, days)
    if tag == TDX:
        _tdx(source, evidence, audit, proof)
    else:
        _mairui(source, audit, proof, licence)
    return proof
