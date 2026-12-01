"""Owner-scoped capital version reader (D-M8-1).

Visibility uses only ``pit_visible_from`` and the committed-receipt existence
gate.  ``committed_at`` is deliberately not compared with the historical as_of.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Connection, and_, select

from app.db.tables.market import reader_ingest_receipts, security_capital_versions

BEIJING = dt.timezone(dt.timedelta(hours=8))


@dataclass(frozen=True)
class CapitalSelection:
    version_id: uuid.UUID
    code: str
    bdrq: dt.date
    zgb: Decimal | None
    pit_visible_from: dt.datetime
    revision: int
    conflict: bool = False


def _cutoff(as_of: dt.datetime) -> dt.datetime:
    day = as_of.astimezone(BEIJING).date()
    return dt.datetime.combine(day, dt.time(9, 30), BEIJING)


def select_capital_version(
    conn: Connection,
    *,
    licence_id: uuid.UUID,
    code: str,
    as_of: dt.datetime,
) -> CapitalSelection | None:
    if as_of.tzinfo is None:
        raise ValueError("capital reader requires an aware as_of")
    local_day = as_of.astimezone(BEIJING).date()
    cutoff = _cutoff(as_of)
    v, r = security_capital_versions.c, reader_ingest_receipts.c
    rows = [
        dict(row)
        for row in conn.execute(
            select(
                v.id,
                v.code,
                v.bdrq,
                v.zgb,
                v.pit_visible_from,
                v.first_seen_at,
                v.revision,
                v.is_restated,
                v.supersedes_id,
            )
            .select_from(
                security_capital_versions.join(
                    reader_ingest_receipts,
                    and_(
                        r.source == v.source,
                        r.source_licence_id == v.source_licence_id,
                        r.batch_id == v.batch_id,
                        r.receipt_id == v.receipt_id,
                    ),
                )
            )
            .where(
                v.source == "mairui",
                v.source_licence_id == licence_id,
                v.code == code,
                v.bdrq <= local_day,
                v.pit_visible_from <= cutoff,
                r.committed_at.is_not(None),
            )
        ).mappings()
    ]
    if not rows:
        return None
    max_bdrq = max(row["bdrq"] for row in rows)
    candidates = [row for row in rows if row["bdrq"] == max_bdrq]
    # Only a proven correction chain removes candidates.  revision numbers,
    # receipts and observation keys are not source order.
    removed: set[uuid.UUID] = set()
    changed = True
    while changed:
        changed = False
        for row in candidates:
            if (
                row["is_restated"]
                and row["supersedes_id"] is not None
                and row["supersedes_id"] not in removed
            ):
                removed.add(row["supersedes_id"])
                changed = True
    remaining = [row for row in candidates if row["id"] not in removed]
    if not remaining:
        return None
    latest_visible = max(row["pit_visible_from"] for row in remaining)
    latest = [row for row in remaining if row["pit_visible_from"] == latest_visible]
    latest_first = max(row["first_seen_at"] for row in latest)
    finalists = [row for row in latest if row["first_seen_at"] == latest_first]
    values = {row["zgb"] for row in finalists}
    if len(values) > 1:
        return CapitalSelection(
            version_id=finalists[0]["id"],
            code=code,
            bdrq=max_bdrq,
            zgb=None,
            pit_visible_from=latest_visible,
            revision=max(row["revision"] for row in finalists),
            conflict=True,
        )
    chosen = max(finalists, key=lambda row: row["revision"])
    return CapitalSelection(
        version_id=chosen["id"],
        code=code,
        bdrq=max_bdrq,
        zgb=chosen["zgb"],
        pit_visible_from=chosen["pit_visible_from"],
        revision=chosen["revision"],
    )
