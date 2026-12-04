"""Locally verified units for the ordinary SH/SZ history amount field."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy import Connection, text

ENDPOINT = "/hsstock/history/{code}/d/n"
_DIGEST = re.compile(r"[a-f0-9]{64}")
_CODE = re.compile(r"[0-9]{6}\.(SH|SZ)")


@dataclass(frozen=True)
class AmountUnit:
    markets: frozenset[str]
    parser_sha256: str
    evidence_sha256: str
    received_from: dt.datetime
    verified_at: dt.datetime

    def basis(self) -> dict[str, str]:
        return {
            "unit_verified_at": self.verified_at.isoformat(),
            "unit_evidence_sha256": self.evidence_sha256,
            "unit_parser_sha256": self.parser_sha256,
            "unit_endpoint": ENDPOINT,
            "unit_source": "tdx_daily_crosscheck",
        }


@dataclass(frozen=True)
class AmountProof:
    unit: AmountUnit
    completed_at: dt.datetime


@lru_cache(maxsize=1)
def parser_sha256() -> str | None:
    source = Path(__file__).resolve().parents[1] / "ingest" / "daily_bars.py"
    try:
        return hashlib.sha256(source.read_bytes()).hexdigest()
    except OSError:
        return None


def load_amount_unit(as_of: dt.datetime) -> AmountUnit | None:
    """Use deployment-local evidence after its first verification time."""
    config_dir = Path(os.environ.get("CONFIG_DIR", "/app/config"))
    configured = os.environ.get("DAILY_AMOUNT_UNIT_EVIDENCE")
    path = Path(configured) if configured else config_dir / "daily-amount-unit.json"
    try:
        with path.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            return None
        doc = json.loads(raw)
        if (
            doc["source"] != "mairui" or doc["endpoint"] != ENDPOINT
            or doc["field"] != "a" or doc["unit"] != "CNY"
            or type(doc["multiplier"]) is not int or doc["multiplier"] != 1
            or not isinstance(doc["markets"], list)
        ):
            return None
        markets = frozenset(doc["markets"])
        received_from = dt.datetime.fromisoformat(doc["received_from"])
        verified_at = dt.datetime.fromisoformat(doc["verified_at"])
        evidence = doc["evidence_sha256"]
        version = doc["parser_sha256"]
        if (
            markets and markets <= {"SH", "SZ"} and _DIGEST.fullmatch(evidence)
            and _DIGEST.fullmatch(version) and version == parser_sha256()
            and received_from.tzinfo is not None and verified_at.tzinfo is not None
            and received_from <= verified_at <= as_of
        ):
            return AmountUnit(markets, version, evidence, received_from, verified_at)
    except (OSError, TypeError, ValueError, KeyError):
        return None
    return None


_NATIVE_RECEIPT = text("""
    SELECT CASE WHEN count(DISTINCT o.id) = 1 THEN max(greatest(p.finished_at, o.finished_at)) END
    FROM app.daily_bars_outbox o
    JOIN app.pipeline_runs p ON p.id=o.pipeline_run_id
    JOIN ops.ingest_request_log r
      ON split_part(r.dedup_key, ':', 2)=o.id::text
      AND split_part(r.dedup_key, ':', 3)=:code
    WHERE o.user_id=:owner AND o.source_licence_id=:licence AND o.trade_date=:day
      AND o.kind='mairui_daily_bars' AND o.status='done'
      AND p.kind='daily_batch' AND p.step='daily_bars.fetch' AND p.status IN ('ok', 'partial')
      AND p.stats->>'fetched_at'=:received_iso
      AND p.finished_at>=:received AND greatest(p.finished_at, o.finished_at)<=:as_of
      AND (
        CASE WHEN jsonb_typeof(p.stats->'inserted')='number'
          THEN (p.stats->>'inserted')::numeric>0 ELSE false END
        OR CASE WHEN jsonb_typeof(p.stats->'replaced')='number'
          THEN (p.stats->>'replaced')::numeric>0 ELSE false END
      )
      -- Native target_results lists failed/missing cells, even in a paid HTTP 200.
      AND NOT (
        coalesce(p.stats->'target_results', '[]'::jsonb)
          @> jsonb_build_array(jsonb_build_object(
            'code', CAST(:code AS text), 'trade_date', CAST(:day_iso AS text)
          ))
      )
      AND (
        p.stats->>'amount_parser_sha256'=:parser_sha
        OR (p.stats->>'amount_parser_sha256' IS NULL AND :received<=:verified_at)
      )
      AND r.licence_id=o.source_licence_id AND r.dataset='daily_bars'
      AND r.endpoint_key='daily_bars.history' AND r.requester='ingest'
      AND r.status='done' AND r.http_status=200
      AND split_part(r.dedup_key, ':', 1)='transport'
      AND split_part(r.dedup_key, ':', 4)<=:day_iso
      AND split_part(r.dedup_key, ':', 5)>=:day_iso
      AND r.requested_at BETWEEN p.started_at AND :received
      AND r.finished_at BETWEEN r.requested_at AND :received
""")


def proved_amount_unit(
    conn: Connection, scope: AmountUnit | None, owner: uuid.UUID, licence: uuid.UUID,
    code: str, day: dt.date, received: dt.datetime, *, as_of: dt.datetime,
) -> AmountProof | None:
    """Match the owner's already filtered bar to its native, finalized receive batch."""
    match = _CODE.fullmatch(code)
    if (
        scope is None or match is None or match[1] not in scope.markets
        or received < scope.received_from
    ):
        return None
    completed_at = conn.scalar(_NATIVE_RECEIPT, {
        "owner": owner, "licence": licence, "day": day, "code": code, "received": received,
        "day_iso": day.isoformat(), "received_iso": received.astimezone(dt.UTC).isoformat(),
        "parser_sha": scope.parser_sha256, "verified_at": scope.verified_at, "as_of": as_of,
    })
    return AmountProof(scope, completed_at) if completed_at is not None else None
