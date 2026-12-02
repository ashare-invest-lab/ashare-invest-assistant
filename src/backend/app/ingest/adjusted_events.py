"""Persist licensed Mairui dividend evidence on the existing ex-rights table."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Connection
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.bj_offline_volume import _decimal, _trade_date
from app.db.tables.market import ex_rights_events


def _json(value: object) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("invalid upstream number")
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(map(_json, value)) + "]"
    if isinstance(value, dict):
        return ("{" + ",".join(
            json.dumps(k, ensure_ascii=False) + ":" + _json(value[k]) for k in sorted(value)
        ) + "}")
    return json.dumps(value, allow_nan=False, ensure_ascii=False)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def record_jnfh_events(
    conn: Connection,
    rows: Sequence[Mapping[str, object]],
    *,
    code: str,
    licence_id: UUID,
    raw_payload_id: UUID,
    registered_at: datetime,
) -> int:
    """Append only complete, identity-matched implemented events; replay is idempotent."""
    if registered_at.utcoffset() is None:
        raise ValueError("registered_at must include timezone")
    written = 0
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError("invalid dividend row")
        for key in ("code", "dm", "symbol", "secu_code", "security"):
            identity = str(row.get(key, "")).strip().upper()
            if identity and identity not in (code, code[:6], code.replace(".", "")):
                raise ValueError("dividend identity mismatch")
        if row.get("line") != "实施" or row.get("cdate") in ("--", "", None):
            continue
        announced: date = _trade_date(row.get("sdate"))
        ex_day: date = _trade_date(row["cdate"])
        give, change, send = (_decimal(row.get(k), k) for k in ("give", "change", "send"))
        if min(give, change, send) < 0:
            raise ValueError("negative distribution")
        snapshot = _digest(f"mairui_jnfh|{licence_id}|{_json(row)}")
        inserted = conn.scalar(
            pg_insert(ex_rights_events)
            .values(
                code=code,
                ex_date=ex_day,
                source="mairui_jnfh",
                announced_on=announced,
                source_licence_id=licence_id,
                raw_payload_id=raw_payload_id,
                registered_at=registered_at,
                cash_per_share=send / 10,
                bonus_ratio=(give + change) / 10,
                rights_price=0,
                rights_ratio=0,
                snapshot_sha256=snapshot,
            )
            .on_conflict_do_nothing()
            .returning(ex_rights_events.c.code)
        )
        written += int(inserted is not None)
    return written
