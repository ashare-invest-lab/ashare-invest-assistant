"""Canonical Horizon identities shared by the S1 and licensed S2 boundaries."""

import hashlib
import json
import re
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import Connection, RowMapping, func, select

TDX = "tdx_gbbq"
MAIRUI = "mairui_jnfh"
OBSERVATION_STEP = "daily_adjustment.complete_observation"
RULING_STEP = "daily_adjustment.zero_event_ruling"
SH_SZ_CODE = re.compile(r"[0-9]{6}\.(?:SH|SZ)")


def _canonical(value: object, field: str | None = "") -> object:
    if isinstance(value, dict):
        if not all(isinstance(k, str) for k in value):
            raise ValueError("invalid_json_key")
        # Audit objects have no declared UUID or timestamp fields (§3.4).
        declared = field not in {None, "algo_audit", "integrity_audit"}
        return {k: _canonical(v, k if declared else None) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical(item, field) for item in value]
    if isinstance(value, str):
        if field in {
            "id",
            "user_id",
            "licence_id",
            "supersedes_id",
            "dependency_ids",
            "source_licence_id",
            "pipeline_run_id",
            "bar_version_id",
            "owner_id",
            "run_id",
            "snapshot_id",
            "evidence_ids",
        }:
            return str(UUID(value))
        if field in {
            "computed_at",
            "available_at",
            "first_seen_at",
            "fetched_at",
            "finished_at",
            "recorded_at",
            "available_from",
            "registered_at",
            "created_at",
        }:
            value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("timezone_required")
        utc = value.astimezone(UTC)
        return utc.isoformat(timespec="microseconds").replace("+00:00", "Z")
    if isinstance(value, (UUID, date)):
        return str(value)
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise ValueError("unsupported_json_type")


def horizon_hash_v1(obj: object) -> str:
    encoded = json.dumps(
        _canonical(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def event_key(source: str, code: str, licence_id: UUID | None) -> str:
    identity: dict[str, object] = {"kind": "ex_rights_set", "source": source, "code": code}
    if source == MAIRUI and isinstance(licence_id, UUID):
        identity["licence_id"] = licence_id
    elif source != TDX or licence_id is not None:
        raise ValueError("invalid_observation_identity")
    return horizon_hash_v1(identity)


def observation_scope_key(user_id: UUID, source: str, code: str, licence_id: UUID | None) -> str:
    identity: dict[str, object] = {
        "user_id": user_id,
        "source": source,
        "source_key": event_key(source, code, licence_id),
    }
    if source == MAIRUI:
        identity["licence_id"] = licence_id
    return horizon_hash_v1(identity)


def lock_observation(
    conn: Connection, user_id: UUID, source: str, code: str, licence_id: UUID | None
) -> None:
    key = observation_scope_key(user_id, source, code, licence_id)
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def version_intact(row: RowMapping) -> bool:
    skip = {
        "id",
        "recorded_at",
        "version_hash",
        "branches",
        "mairui",
        "publication_id",
        "publication_stats",
        "publication_at",
        "batch_id",
    }
    fields = {k: v for k, v in row.items() if k not in skip}
    try:
        return horizon_hash_v1(fields) == str(row.version_hash)
    except (ValueError, TypeError):
        return False
