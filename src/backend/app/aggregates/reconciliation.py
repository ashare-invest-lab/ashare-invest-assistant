"""One T-A16 reconciliation reader for reports, today and the item read endpoint."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import Connection, select

from app.db.tables.accounts import (
    broker_position_snapshots,
    import_batches,
    reconciliation_items,
    reconciliation_runs,
)
from app.db.tables.market import securities

IMPORTANT = frozenset({"quantity_mismatch", "missing_in_broker", "missing_in_ours"})


def read(
    conn: Connection,
    account_id: uuid.UUID | None,
    at: dt.datetime,
    *,
    detail_owner: uuid.UUID | None = None,
) -> dict[str, Any]:
    query = select(reconciliation_runs)
    if detail_owner is not None:
        s, b, r = broker_position_snapshots.c, import_batches.c, reconciliation_runs.c
        # The importer can fill s.as_of from upload time. Require the explicit
        # declaration on this run's own batch, even for acknowledged warnings.
        cutoff = (
            select(s.as_of)
            .join(import_batches, b.id == s.import_batch_id)
            .where(
                s.id == r.snapshot_id,
                s.account_id == r.account_id,
                b.account_id == r.account_id,
                b.user_id == detail_owner,
                b.kind == "positions",
                b.status == "committed",
                b.reverted_at.is_(None),
                b.snapshot_as_of == s.as_of,
                b.file_findings.contains([{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}]).is_not(True),
                s.as_of <= b.created_at,
                b.created_at <= s.created_at,
                s.created_at <= r.created_at,
                b.created_at <= b.committed_at,
                b.committed_at <= at,
                # Import creates the snapshot and run in the same transaction.
                # Their PG now() may precede the application's committed_at.
                (b.committed_at <= r.created_at) | (s.created_at == r.created_at),
            )
            .correlate(reconciliation_runs)
            .scalar_subquery()
        )
        query = query.add_columns(cutoff.label("snapshot_as_of"))
    run = (
        conn.execute(
            query.where(
                reconciliation_runs.c.account_id == account_id,
                reconciliation_runs.c.created_at <= at,
            )
            .order_by(reconciliation_runs.c.created_at.desc(), reconciliation_runs.c.id.desc())
            .limit(1)
        ).first()
        if account_id
        else None
    )
    if run is None:
        return {
            "status": "not_imported",
            "as_of": None,
            "diff_count": 0,
            "important_count": 0,
            "items": [],
        }
    rows = conn.execute(
        select(reconciliation_items, securities.c.name)
        .outerjoin(securities, securities.c.code == reconciliation_items.c.security_code)
        .where(reconciliation_items.c.run_id == run.id)
        .order_by(reconciliation_items.c.id)
    ).all()
    unverified = []
    verified = []
    for row in rows:
        if row.resolution is not None:
            continue
        if isinstance(row.diff, dict) and row.diff.get("verification") == "unknown":
            if detail_owner is not None:
                unverified.append(
                    {
                        "kind": row.kind,
                        "security_code": row.security_code,
                        "name": row.name,
                        "note": "；".join(row.possible_causes or []),
                    }
                )
        else:
            verified.append(row)
    items = [
        {
            "kind": r.kind,
            "security_code": r.security_code,
            "name": (r.name or r.security_code) if r.security_code else None,
            "ours": r.ours.get("value") if isinstance(r.ours, dict) else r.ours,
            "broker": r.broker.get("value") if isinstance(r.broker, dict) else r.broker,
            "diff": r.diff.get("value") if isinstance(r.diff, dict) else r.diff,
            "important": r.kind in IMPORTANT,
            "note": "；".join(r.possible_causes or []),
        }
        for r in verified
    ]
    return {
        **(
            {"snapshot_as_of": run.snapshot_as_of, "unverified_items": unverified}
            if detail_owner is not None
            else {}
        ),
        "status": run.status,
        "as_of": run.created_at,
        "items": items,
        "diff_count": len(items),
        "important_count": sum(i["important"] for i in items),
    }
