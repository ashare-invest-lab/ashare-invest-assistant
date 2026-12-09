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
from app.importing.pipeline import live_snapshots

IMPORTANT = frozenset({"quantity_mismatch", "missing_in_broker", "missing_in_ours"})


def account_snapshot_status(
    conn: Connection, account_id: uuid.UUID | None, at: dt.datetime
) -> tuple[dt.datetime | None, bool]:
    if account_id is None:
        return None, False
    as_of: dt.datetime | None = conn.execute(
        live_snapshots(account_id)
        .with_only_columns(broker_position_snapshots.c.as_of)
        .where(import_batches.c.committed_at <= at)
        .order_by(broker_position_snapshots.c.version_no.desc())
        .limit(1)
    ).scalar_one_or_none()
    if as_of is None:
        return None, False

    from app.api.v1.portfolio import BEIJING, previous_open_day

    base_day = at.astimezone(BEIJING).date()
    previous = previous_open_day(conn, base_day)
    return as_of, previous is not None and as_of.astimezone(BEIJING).date() < previous


def read(conn: Connection, account_id: uuid.UUID | None, at: dt.datetime) -> dict[str, Any]:
    snapshot_as_of, snapshot_stale = account_snapshot_status(conn, account_id, at)
    run = (
        conn.execute(
            select(reconciliation_runs)
            .where(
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
            "account_snapshot_as_of": snapshot_as_of,
            "account_snapshot_stale": snapshot_stale,
        }
    rows = conn.execute(
        select(reconciliation_items, securities.c.name)
        .outerjoin(securities, securities.c.code == reconciliation_items.c.security_code)
        .where(reconciliation_items.c.run_id == run.id)
        .order_by(reconciliation_items.c.id)
    ).all()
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
        for r in rows
        if r.resolution is None
    ]
    return {
        "status": run.status,
        "as_of": run.created_at,
        "items": items,
        "diff_count": len(items),
        "important_count": sum(i["important"] for i in items),
        "account_snapshot_as_of": snapshot_as_of,
        "account_snapshot_stale": snapshot_stale,
    }
