"""Verify offline BJ unit evidence against the separately reviewed receipt manifest.

The manifest binds one trade_date and a list of entries with code, endpoint,
start, end, mairui_sha256 and tdx_sha256. The material directory contains
<code>.json and bj<bare-code>.day for each entry. Only the writer CLI supplies
the production manifest location; the material input supplies bytes only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.bj_offline_volume import (
    RowReject,
    _accept_reviewed_bj_volume,
    _trade_date,
    confirm_bj_offline_volume_units,
    qualified_code,
    revoke_reviewed_bj_volume,
)
from app.ingest.tdx_local import parse_day_bytes

# The production ingest container mounts this receipt directory read-only.
REVIEWED_MANIFEST = Path("/run/aia/receipts/bj-volume-reviewed.json")


@dataclass(frozen=True)
class BjVolumeConfirmation:
    codes: frozenset[str]
    trade_date: dt.date
    manifest_hash: str
    inputs: dict[str, dict[str, str]]

    def audit(self, code: str) -> dict[str, str]:
        return {
            "manifest_sha256": self.manifest_hash,
            "trade_date": self.trade_date.isoformat(),
            **self.inputs[code],
        }


def _unique_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise RowReject("bj_volume_evidence_invalid")
    return obj


def _json(raw: bytes) -> object:
    return json.loads(raw, parse_float=Decimal, object_pairs_hook=_unique_json_keys)


def _canonical_day(value: object) -> dt.date:
    day = _trade_date(value)
    if value != day.isoformat():
        raise RowReject("bj_volume_evidence_invalid")
    return day


def _checked_bytes(root: Path, name: str, expected: str) -> bytes:
    path = (root / name).resolve(strict=True)
    if path.parent != root or not path.is_file():
        raise RowReject("bj_volume_evidence_invalid")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise RowReject("bj_volume_evidence_hash_mismatch")
    return raw


def _pairs(
    root: Path, entries: list[object], day: dt.date,
) -> tuple[list[dict[str, dict[str, object]]], dict[str, dict[str, str]]]:
    pairs: list[dict[str, dict[str, object]]] = []
    inputs: dict[str, dict[str, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise RowReject("bj_volume_evidence_invalid")
        code = entry["code"]
        if (
            not isinstance(code, str) or not code.endswith(".BJ")
            or qualified_code(code[:6]) != code or code in inputs
            or entry["endpoint"] != "/bj/history"
        ):
            raise RowReject("bj_volume_evidence_invalid")
        start, end = _canonical_day(entry["start"]), _canonical_day(entry["end"])
        if not start <= day <= end:
            raise RowReject("bj_volume_evidence_date_mismatch")
        mr_name, tdx_name = f"{code}.json", f"bj{code[:6]}.day"
        mairui_hash, tdx_hash = entry["mairui_sha256"], entry["tdx_sha256"]
        if not isinstance(mairui_hash, str) or not isinstance(tdx_hash, str):
            raise RowReject("bj_volume_evidence_invalid")
        mairui = _json(_checked_bytes(root, mr_name, mairui_hash))
        if not isinstance(mairui, list) or not mairui:
            raise RowReject("bj_volume_evidence_invalid")
        rows = []
        for row in mairui:
            if not isinstance(row, dict) or row.get("code", code) != code:
                raise RowReject("bj_volume_evidence_invalid")
            observed = _trade_date(row.get("t"))
            if not start <= observed <= end:
                raise RowReject("bj_volume_evidence_date_mismatch")
            if observed == day:
                rows.append(row)
        tdx_raw = _checked_bytes(root, tdx_name, tdx_hash)
        tdx = [bar for bar in parse_day_bytes(code, tdx_raw).bars if bar.trade_date == day]
        if len(rows) != 1 or len(tdx) != 1:
            raise RowReject("bj_volume_evidence_date_mismatch")
        row = rows[0]
        status = row.get("sf")
        if isinstance(status, bool) or status not in (0, 1, "0", "1"):
            raise RowReject("bj_volume_evidence_invalid")
        pairs.append({
            "mairui": {"code": code, "t": day.isoformat(), "v": row.get("v"), "sf": int(status)},
            "tdx_local": {"code": code, "trade_date": day.isoformat(), "source": "tdx_local",
                          "volume": tdx[0].volume, "is_suspended": tdx[0].volume == 0},
        })
        inputs[code] = {
            "endpoint": "/bj/history",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "mairui_file": mr_name,
            "mairui_sha256": mairui_hash,
            "tdx_file": tdx_name,
            "tdx_sha256": tdx_hash,
        }
    return pairs, inputs


def confirm_reviewed_bj_volume(root: Path, manifest: Path) -> BjVolumeConfirmation:
    """Parse both reviewed byte streams again in the actual writer process."""
    revoke_reviewed_bj_volume()
    try:
        raw = manifest.read_bytes()
        doc = _json(raw)
        if not isinstance(doc, dict) or not isinstance(doc.get("entries"), list):
            raise RowReject("bj_volume_evidence_invalid")
        day = _canonical_day(doc.get("trade_date"))
        pairs, inputs = _pairs(root.resolve(strict=True), doc["entries"], day)
        codes = confirm_bj_offline_volume_units(pairs)
    except RowReject:
        raise
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise RowReject("bj_volume_evidence_invalid") from exc
    proof = BjVolumeConfirmation(codes, day, hashlib.sha256(raw).hexdigest(), inputs)
    _accept_reviewed_bj_volume(codes)
    return proof
