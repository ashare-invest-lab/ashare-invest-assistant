"""T-B90 worker-side daily outbox. Never reads a licence or performs HTTP.

Deployment authorization is an operator-installed root-owned immutable receipt,
NOT an API field, environment toggle, test assertion or proxy's claimed approval.
No receipt is installed by this module. Actual human authorization remains a
pre-deployment operational prerequisite.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, insert, select, text, update

from app.config_files import IngestLicences
from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import master_runs
from app.db.tables.vendor import master_vendor_batches as batches
from app.db.tables.vendor import master_vendor_list_rows as rows
from app.master.mairui_snapshot import (
    DATASETS,
    DailyNames,
    apply_delivery,
    latest_complete_version_date,
)
from app.master.sync import BEIJING
from app.master.vendor import licence_available
from app.reports.service import covered
from app.schemas.enums import DataLicenceTier

AUTHORIZATION = Path("/run/aia/receipts/mairui-daily.json")
STREAM = "ingest:requests"
KIND = "mairui_daily_snapshot"
APPLY = "master.mairui_daily_apply"
SWEEP = "master.mairui_daily_sweep"
LISTS = ("hslt_list", "bj_list", "kc_list")
DAILY_HTTP_LIMIT = 3


def live_budget_issue(cap: int) -> str | None:
    return "daily_list_budget_below_complete" if cap < len(LISTS) else None


@dataclass(frozen=True)
class VerifiedTierFrequency:
    """Supplier rate for a named tier, verified by the enclosing N0 reference."""

    tier: DataLicenceTier
    per_minute: int


@dataclass(frozen=True)
class DailyQuota:
    """N0 evidence supplied separately from authorization to collect."""

    trade_date: dt.date
    upstream_day_allowance: int | None
    remaining: int | None
    reference: str
    frequency_only: bool = False
    verified_frequency: VerifiedTierFrequency | None = None


@dataclass(frozen=True)
class Grant:
    user_id: uuid.UUID
    licence_id: uuid.UUID
    receipt_id: uuid.UUID
    start: dt.datetime
    end: dt.datetime
    digest: str
    daily_quota: DailyQuota | None = None


@dataclass(frozen=True)
class DailyBudget:
    cap: int
    unverified: tuple[str, ...]
    reference: str | None
    mode: str


def list_budget(
    conn: Connection, grant: Grant, day: dt.date, licences: IngestLicences | None
) -> DailyBudget:
    scope = user_data_licence_status
    row = conn.execute(
        select(scope.c.tier, scope.c.per_minute_limit_override).where(
            scope.c.id == grant.licence_id,
            scope.c.user_id == grant.user_id,
            scope.c.deleted_at.is_(None),
        )
    ).first()
    tier_cap = getattr(licences.tier_per_minute, row.tier, None) if licences and row else None
    if tier_cap is not None and row is not None and row.per_minute_limit_override is not None:
        tier_cap = min(tier_cap, row.per_minute_limit_override)
    requested_quota = grant.daily_quota
    quota = requested_quota
    if quota is not None and (quota.trade_date != day or not quota.reference.strip()):
        quota = None
    bounds: dict[str, int | None] = {"licence_tier": tier_cap}
    mode = "unverified"
    if requested_quota is not None and requested_quota.frequency_only:
        frequency = quota.verified_frequency if quota else None
        bounds["verified_tier_frequency"] = (
            frequency.per_minute
            if frequency is not None and row is not None and frequency.tier == row.tier
            else None
        )
        if quota is not None:
            if quota.upstream_day_allowance is None and quota.remaining is None:
                mode = "frequency_only"
            else:
                bounds["upstream_daily_terms"] = None
    else:
        if quota is not None:
            mode = "daily"
        bounds["upstream_day_allowance"] = quota.upstream_day_allowance if quota else None
        bounds["remaining"] = quota.remaining if quota else None
    unknown = tuple(
        name
        for name, value in bounds.items()
        if not isinstance(value, int) or isinstance(value, bool) or value < 0
    )
    cap = 0 if unknown else min(DAILY_HTTP_LIMIT, *(v for v in bounds.values() if v is not None))
    return DailyBudget(cap, unknown, quota.reference if quota else None, mode)


def record_budget(
    conn: Connection, bid: uuid.UUID, run_id: int, stats: dict[str, Any], budget: DailyBudget
) -> str | None:
    issue = live_budget_issue(budget.cap)
    conn.execute(
        update(master_runs)
        .where(master_runs.c.id == run_id)
        .values(
            stats={
                **stats,
                "cap": budget.cap,
                "budget_unverified": list(budget.unverified),
                "budget_reference": budget.reference,
                "budget_mode": budget.mode,
            }
        )
    )
    if issue:
        conn.execute(
            update(batches)
            .where(batches.c.id == bid)
            .values(
                status="failed",
                error_code=issue,
                datasets=[
                    {"dataset": name, "status": "missing", "cap": budget.cap} for name in LISTS
                ],
            )
        )
    return issue


def read_grant(path: Path = AUTHORIZATION) -> Grant | None:
    """Read only this explicit nonsecret approval receipt, not arbitrary files.

    Must be installed by operator as root-owned 0444 regular file on a read-only
    directory/mount; application/client writes are refused. No actual receipt is
    read by tests unless a synthetic path is supplied.
    """
    try:
        parent = path.parent.stat()
        if (
            path.parent.resolve() != path.parent.absolute()
            or parent.st_uid != 0
            or stat.S_IMODE(parent.st_mode) & 0o022
        ):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o444:
            return None
        raw = os.read(fd, 8193)
        if len(raw) > 8192:
            return None
        obj = json.loads(raw)
        if (
            set(obj) != {"kind", "user_id", "licence_id", "receipt_id", "not_before", "expires_at"}
            or obj["kind"] != KIND
        ):
            return None
        start, end = (
            dt.datetime.fromisoformat(obj["not_before"]),
            dt.datetime.fromisoformat(obj["expires_at"]),
        )
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            return None
        return Grant(
            uuid.UUID(obj["user_id"]),
            uuid.UUID(obj["licence_id"]),
            uuid.UUID(obj["receipt_id"]),
            start,
            end,
            hashlib.sha256(raw).hexdigest(),
        )
    except (ValueError, TypeError, KeyError):
        return None
    finally:
        os.close(fd)


def upstream_halted(conn: Connection) -> bool:
    return (
        conn.execute(
            select(master_runs.c.id)
            .where(
                master_runs.c.stats["task"].astext == KIND,
                master_runs.c.stats["upstream_halted"].astext == "true",
            )
            .limit(1)
        ).first()
        is not None
    )


def eligible(conn: Connection, grant: Grant, now: dt.datetime) -> bool:
    return (
        grant.start <= now < grant.end
        and not upstream_halted(conn)
        and licence_available(conn, grant.licence_id, now)
        and conn.execute(
            select(user_data_licence_status.c.id).where(
                user_data_licence_status.c.id == grant.licence_id,
                user_data_licence_status.c.user_id == grant.user_id,
            )
        ).first()
        is not None
    )


def request(conn: Connection, grant: Grant, now: dt.datetime) -> uuid.UUID | None:
    day = now.astimezone(BEIJING).date()
    if (
        now.astimezone(BEIJING).time() < dt.time(18)
        or not covered(conn, day)
        or not eligible(conn, grant, now)
    ):
        return None
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('mairui_daily_outbox'))"))
    old = conn.execute(
        select(master_runs).where(
            master_runs.c.stats["task"].astext == KIND,
            master_runs.c.stats["trade_date"].astext == str(day),
        )
    ).first()
    if old:
        return uuid.UUID(old.stats["batch_id"])
    bid = uuid.uuid4()
    rid = conn.execute(
        insert(master_runs)
        .values(
            trigger="beat_1800",
            started_at=now,
            status=None,  # Existing master_runs contract: NULL means in progress.
            stats={
                "task": KIND,
                "trade_date": str(day),
                "batch_id": str(bid),
                "receipt_digest": grant.digest,
                "receipt_id": str(grant.receipt_id),
                "attempted": [],
            },
        )
        .returning(master_runs.c.id)
    ).scalar_one()
    conn.execute(
        insert(batches).values(
            id=bid,
            master_run_id=rid,
            source_licence_id=grant.licence_id,
            status="requested",
            attempt=1,
            requested_at=now,
            deadline_at=dt.datetime.combine(day, dt.time(23, 59, 59), BEIJING),
            datasets=[],
        )
    )
    return bid


def publish_pending(
    engine: Engine,
    rds: Any,  # noqa: ANN401
    *,
    licences: IngestLicences | None = None,
    now: dt.datetime | None = None,
) -> int:
    """Durable DB outbox replay also repairs commit->Redis and fetched->apply gaps."""
    now = now if now is not None else dt.datetime.now(dt.UTC)
    grant = read_grant()
    messages: list[tuple[uuid.UUID, bool]] = []
    with engine.begin() as conn:
        pending = conn.execute(
            select(
                batches.c.id,
                batches.c.status,
                batches.c.source_licence_id,
                batches.c.deadline_at,
                master_runs.c.id.label("run_id"),
                master_runs.c.stats,
            )
            .join(master_runs, master_runs.c.id == batches.c.master_run_id)
            .where(
                master_runs.c.stats["task"].astext == KIND,
                batches.c.status.in_(["requested", "fetched", "failed", "expired"]),
                master_runs.c.finished_at.is_(None),
            )
            .order_by(batches.c.requested_at)
            .with_for_update(of=batches, skip_locked=True)
        ).all()
        for batch in pending:
            collect = batch.status == "requested"
            if (
                collect
                and not batch.stats.get("attempted")
                and grant is not None
                and grant.licence_id == batch.source_licence_id
                and grant.digest == batch.stats.get("receipt_digest")
                and grant.start <= now < min(grant.end, batch.deadline_at)
            ):
                day = dt.date.fromisoformat(batch.stats["trade_date"])
                collect = not record_budget(
                    conn,
                    batch.id,
                    batch.run_id,
                    batch.stats,
                    list_budget(conn, grant, day, licences),
                )
            messages.append((batch.id, collect))
    for bid, collect in messages:
        if collect:
            rds.xadd(STREAM, {"kind": KIND, "batch_id": str(bid)})
        else:
            rds.lpush("jobs:worker", json.dumps({"task": APPLY, "args": {"batch_id": str(bid)}}))
    return len(messages)


def apply_batch(conn: Connection, bid: uuid.UUID, *, now: dt.datetime, cfg: Any, root: Path) -> int:  # noqa: ANN401
    batch = conn.execute(select(batches).where(batches.c.id == bid).with_for_update()).first()
    if batch is None:
        raise ValueError("daily_batch_missing")
    parent = conn.execute(
        select(master_runs).where(master_runs.c.id == batch.master_run_id).with_for_update()
    ).first()
    if parent is None or parent.stats.get("task") != KIND:
        raise ValueError("not_daily_batch")
    if parent.finished_at is not None:
        return int(parent.stats["applied_run_id"])
    if batch.status == "requested":
        return int(parent.id)
    day = dt.date.fromisoformat(parent.stats["trade_date"])
    summaries = {
        item["dataset"]: item
        for item in batch.datasets
        if isinstance(item, dict) and item.get("dataset") in LISTS
    }
    missing = [name for name in LISTS if summaries.get(name, {}).get("status") != "ok"]
    error_code = batch.error_code
    delivery = None
    if batch.status == "fetched":
        if missing or len(batch.datasets) != len(LISTS):
            error_code = "daily_dataset_incomplete"
        else:
            names: dict[str, str] = {}
            for row in conn.execute(select(rows).where(rows.c.batch_id == bid)):
                if (
                    row.dataset not in LISTS
                    or not row.vendor_name
                    or (row.security_code in names and names[row.security_code] != row.vendor_name)
                ):
                    raise ValueError("daily_name_conflict")
                names[row.security_code] = row.vendor_name
            delivery = DailyNames(names, batch.fetched_at, DATASETS)
    rid = apply_delivery(conn, delivery, now=now, cfg=cfg, root=root, snapshot_day=day)
    status = conn.execute(select(master_runs.c.status).where(master_runs.c.id == rid)).scalar_one()
    stats = {**parent.stats, "applied_run_id": rid}
    datasets = batch.datasets
    if status != "ok":
        prior = latest_complete_version_date(conn, day - dt.timedelta(days=1), as_of=now)
        retained_date = prior.isoformat() if prior else None
        stats.update(missing_sources=missing, retained_version_date=retained_date)
        datasets = [
            {
                **summaries.get(name, {}),
                "dataset": name,
                "status": "missing",
                "retained_version_date": retained_date,
            }
            if name in missing
            else summaries[name]
            for name in LISTS
        ]
    conn.execute(
        update(batches)
        .where(batches.c.id == bid)
        .values(
            status="reconciled" if status == "ok" else "failed",
            reconciled_at=now,
            datasets=datasets,
            error_code=error_code,
        )
    )
    conn.execute(
        update(master_runs)
        .where(master_runs.c.id == parent.id)
        .values(status=status, finished_at=now, stats=stats)
    )
    return rid
