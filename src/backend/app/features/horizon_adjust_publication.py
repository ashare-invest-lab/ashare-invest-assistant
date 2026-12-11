"""Point-in-time publication for single-user licensed Mairui adjustment factors."""

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import cast as typed_cast
from uuid import UUID, uuid5

from sqlalchemy import (
    Connection,
    Engine,
    RowMapping,
    Select,
    String,
    and_,
    any_,
    cast,
    func,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import MAIRUI, version_intact

BEIJING = timezone(timedelta(hours=8))
PUBLICATION_POLICY = "mairui_close_v1"
PUBLICATION_STEP = "daily_adjustment.publication"
BATCH_STEP = "daily_adjustment.batch"
c = versions.c
runs = pipeline_runs.c


def decision_cutoff(day: date) -> datetime:
    return datetime.combine(day, time(17, 30), BEIJING)


def _publication_identity(row: RowMapping) -> dict[str, str]:
    return {
        "user_id": str(row.user_id),
        "licence_id": str(row.licence_id),
        "code": str(row.code),
        "anchor": row.data_date.isoformat(),
        "version_id": str(row.id),
        "version_hash": str(row.version_hash),
    }


def _publication_id(version_id: UUID) -> UUID:
    return uuid5(version_id, PUBLICATION_STEP)


def _has_policy(row: RowMapping) -> bool:
    audit = row.payload.get("integrity_audit") if isinstance(row.payload, dict) else None
    return isinstance(audit, dict) and audit.get("publication_policy") == PUBLICATION_POLICY


def _mairui_derived() -> ColumnElement[bool]:
    material = versions.alias("publication_material")
    rights = (
        select(material.c.id)
        .where(
            material.c.id == any_(c.dependency_ids),
            material.c.kind == "ex_rights",
            material.c.source == MAIRUI,
        )
        .exists()
    )
    zero = c.payload["zero_events_source"]["source"].astext == MAIRUI
    return func.coalesce(zero, False) | rights


def _matches_receipt(row: RowMapping, cutoff: datetime) -> bool:
    seen = row.publication_at
    return (
        isinstance(row.licence_id, UUID)
        and _has_policy(row)
        and row.publication_id == _publication_id(row.id)
        and row.publication_stats == _publication_identity(row)
        and seen is not None
        and row.available_at is not None
        and row.available_at <= seen <= cutoff
        and seen < decision_cutoff(row.data_date)
    )


def _seen_committed_at(conn: Connection) -> datetime:
    return typed_cast(datetime, conn.execute(select(func.clock_timestamp())).scalar_one())


def publish_committed(
    engine: Engine,
    *,
    version_id: UUID,
    user_id: UUID,
    licence_id: UUID,
    code: str,
    anchor: date,
    version_hash: str,
) -> bool:
    """Witness the committed row in an independent transaction before the close cutoff."""
    with engine.begin() as conn:
        row = (
            conn.execute(
                select(versions).where(
                    c.id == version_id,
                    c.user_id == user_id,
                    c.licence_id == licence_id,
                    c.code == code,
                    c.data_date == anchor,
                    c.kind == "adjust_factor",
                    c.source == "derived",
                    c.scope == "per_licence",
                    c.source_key == "cumulative",
                    c.version_hash == version_hash,
                    _mairui_derived(),
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None or not _has_policy(row) or not version_intact(row):
            return False
        identity = _publication_identity(row)
        receipt_id = _publication_id(version_id)
        found = conn.execute(select(pipeline_runs).where(runs.id == receipt_id)).mappings().first()
        if found is not None:
            return (
                found.kind == "daily_batch"
                and found.step == PUBLICATION_STEP
                and found.status == "ok"
                and found.run_date == anchor
                and found.stats == identity
                and found.finished_at is not None
                and row.available_at is not None
                and row.available_at <= found.finished_at < decision_cutoff(anchor)
            )
        seen = _seen_committed_at(conn)
        if row.available_at is None or not row.available_at <= seen < decision_cutoff(anchor):
            return False
        saved = conn.scalar(
            insert(pipeline_runs)
            .values(
                id=receipt_id,
                kind="daily_batch",
                step=PUBLICATION_STEP,
                status="ok",
                run_date=anchor,
                started_at=seen,
                finished_at=seen,
                stats=identity,
            )
            .on_conflict_do_nothing(index_elements=[runs.id])
            .returning(runs.id)
        )
        # Concurrent successful observers write the same deterministic identity.
        return (
            saved is not None
            or conn.scalar(
                select(runs.id).where(
                    runs.id == receipt_id,
                    runs.kind == "daily_batch",
                    runs.step == PUBLICATION_STEP,
                    runs.status == "ok",
                    runs.run_date == anchor,
                    runs.stats == identity,
                    runs.finished_at >= row.available_at,
                    runs.finished_at < decision_cutoff(anchor),
                )
            )
            is not None
        )


def _receipt_join() -> ColumnElement[bool]:
    return and_(
        runs.kind == "daily_batch", runs.step == PUBLICATION_STEP, runs.status == "ok",
        runs.run_date == c.data_date, runs.stats["version_id"].astext == cast(c.id, String),
    )


def _factor_rows(cutoff: datetime) -> Select[tuple[object, ...]]:
    return (
        select(
            versions,
            _mairui_derived().label("mairui"),
            runs.id.label("publication_id"),
            runs.stats.label("publication_stats"),
            runs.finished_at.label("publication_at"),
        )
        .select_from(versions.outerjoin(pipeline_runs, _receipt_join()))
        .where(c.available_at <= cutoff, c.kind == "adjust_factor", c.source == "derived")
    )


def _published(row: RowMapping, cutoff: datetime) -> bool:
    return _matches_receipt(row, cutoff) if row.mairui else not _has_policy(row)


@dataclass(frozen=True)
class ReportCandidate:
    row: RowMapping
    branches: int

    @property
    def id(self) -> UUID:
        return typed_cast(UUID, self.row.id)


def _chain_heads(
    rows: dict[UUID, RowMapping], eligible: set[UUID],
) -> list[ReportCandidate]:
    revised: set[UUID] = set()
    visited: set[UUID] = set()
    for head in eligible:
        path: set[UUID] = set()
        current: UUID | None = head
        newer = rows[head].available_at
        while current is not None:
            node = rows.get(current)
            if (node is None or current in path or node.available_at > newer
                    or (current not in visited and not version_intact(node))):
                # Preserve published candidates for the report's reader-refused classification.
                branches = max(2, len(eligible))
                return [ReportCandidate(rows[i], branches) for i in eligible]
            if current in visited:
                break
            path.add(current)
            newer = node.available_at
            current = node.supersedes_id
            if current is not None:
                revised.add(current)
        visited.update(path)
    heads = eligible - revised
    return [ReportCandidate(rows[i], len(heads)) for i in heads]


def _published_heads(
    rows: Iterable[RowMapping], cutoff: datetime,
    allowed_ids: Collection[UUID] | None = None,
) -> list[ReportCandidate]:
    # Owner, kind and source are fixed in both callers. Keep every visible node for edges.
    groups: dict[tuple[str, UUID | None, date, str], dict[UUID, RowMapping]] = defaultdict(dict)
    accepted: dict[tuple[str, UUID | None, date, str], set[UUID]] = defaultdict(set)
    for row in rows:
        key = (row.code, row.licence_id, row.data_date, row.source_key)
        groups[key][row.id] = row
        if (allowed_ids is None or row.id in allowed_ids) and _published(row, cutoff):
            accepted[key].add(row.id)
    return [
        head for key, group in groups.items() for head in _chain_heads(group, accepted[key])
    ]


def read_selection(
    conn: Connection, owner: UUID, code: str, scope: ColumnElement[bool], cutoff: datetime,
    version_id: UUID | None,
) -> list[ReportCandidate]:
    stmt = _factor_rows(cutoff).where(c.user_id == owner, c.code == code, scope)
    if version_id is None:
        return _published_heads(conn.execute(stmt).mappings(), cutoff)
    # Explicit reads pin an immutable version, including superseded versions.
    for row in conn.execute(stmt.where(c.id == version_id)).mappings():
        if _published(row, cutoff):
            return [ReportCandidate(row, 1)]
    return []


def terminal_batch_clause(owner: UUID, anchor: date, cutoff: datetime) -> ColumnElement[bool]:
    return and_(
        runs.kind == "daily_batch",
        runs.step == BATCH_STEP,
        runs.run_date == anchor,
        runs.stats["user_id"].astext == str(owner),
        runs.status.in_(("ok", "partial", "failed")),
        runs.finished_at <= cutoff,
    )


def terminal_batch_order() -> tuple[
    ColumnElement[datetime], ColumnElement[datetime], ColumnElement[UUID],
]:
    return runs.finished_at.desc(), runs.started_at.desc(), runs.id.desc()


def report_selection(
    conn: Connection,
    owner: UUID,
    licence: UUID | None,
    codes: Collection[str],
    anchor: date,
    cutoff: datetime,
    *,
    allowed_ids: Collection[UUID] | None = None,
) -> tuple[list[ReportCandidate], UUID | None]:
    """Select PIT heads and the batch receipt in one database statement."""
    batch = (
        select(runs.id)
        .where(terminal_batch_clause(owner, anchor, cutoff))
        .order_by(*terminal_batch_order())
        .limit(1)
    )
    context = select(batch.scalar_subquery().label("batch_id")).subquery()
    candidates = (
        _factor_rows(cutoff)
        .where(
            c.user_id == owner,
            c.licence_id == licence,
            c.scope == "per_licence",
            c.code.in_(codes),
            c.data_date <= anchor,
        )
        .subquery()
    )
    rows = conn.execute(
        select(candidates, context.c.batch_id).select_from(context.outerjoin(candidates, true()))
    ).mappings().all()
    return _published_heads((row for row in rows if row.id is not None), cutoff, allowed_ids), (
        rows[0].batch_id
    )
