"""Append the local S1 event and owned reference-bar versions."""
from dataclasses import dataclass
from datetime import UTC, date, datetime
from logging import getLogger
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, RowMapping, select
from sqlalchemy.dialects.postgresql import insert

from app.db.tables.horizon import horizon_input_versions as versions
from app.db.tables.market import ex_rights_events
from app.db.tables.realtime import pipeline_runs
from app.features import horizon_adjust_factors as af
from app.features.horizon_adjust_identity import (
    OBSERVATION_STEP,
    TDX,
    event_key,
    lock_observation,
    observation_scope_key,
    version_intact,
)
from app.ingest.gbbq import BareGbbqSnapshot, GbbqEvent, check_observation_frames
from app.marketdata.daily_finality import FINAL_AFTER

SOURCE = TDX
DECODER = "gbbq-bare-v1"
EVENT_FIELDS = ("cash_per_share", "rights_price", "bonus_ratio", "rights_ratio")
log = getLogger(__name__)


@dataclass(frozen=True)
class RegisteredRights:
    heads: frozenset[UUID]
    observed_dates: frozenset[date]
    complete_observation_id: UUID | None


def _utc(stamp: datetime) -> str:
    text = af._aware(stamp).astimezone(UTC).isoformat(timespec="microseconds")
    return text.replace("+00:00", "Z")


def source_evidence(snapshot: BareGbbqSnapshot) -> af.Payload:
    af._require(snapshot.declared_records >= len(snapshot.events) and
                snapshot.size == 4 + 29 * snapshot.declared_records, "unproved_frame_count")
    return {
        "gbbq_snapshot_sha256": snapshot.sha256,
        "bytes": snapshot.size,
        "obtained_at": _utc(snapshot.obtained_at),
        "declared_records": snapshot.declared_records,
        "decoder_version": DECODER,
    }


def _event_key(code: str) -> str:
    return event_key(SOURCE, code, None)


def _scope_key(owner: UUID, code: str) -> str:
    return observation_scope_key(owner, SOURCE, code, None)


def lock_rights(conn: Connection, owner: UUID, code: str) -> None:
    lock_observation(conn, owner, SOURCE, code, None)


def latest_complete_observation(conn: Connection, owner: UUID, code: str) -> RowMapping | None:
    """Read the accepted complete observation while holding the owner/source/K lock."""
    c = pipeline_runs.c
    return conn.execute(select(c.id, c.started_at, c.run_date, c.stats).where(
        c.kind == "daily_batch", c.step == OBSERVATION_STEP, c.status == "ok",
        c.stats["scope_key"].astext == _scope_key(owner, code),
    ).order_by(c.started_at.desc()).limit(1)).mappings().first()


def rights_heads(conn: Connection, owner: UUID, code: str) -> dict[date, RowMapping]:
    rows = af._heads(conn, user_id=owner, licence_id=None, kind="ex_rights", scope="public",
                    source=SOURCE, code=code, source_key=_event_key(code))
    af._require(all(r.branches == 1 and version_intact(r) for r in rows), "event_head_conflict")
    return {r.data_date: r for r in rows}


def _append(conn: Connection, *, owner: UUID, licence: UUID | None, kind: str, source: str,
            code: str, day: date, key: str, source_version: str, transform: str,
            payload: af.Payload, now: datetime, prior: RowMapping | None) -> UUID:
    values: af.Payload = {
        "user_id": owner, "licence_id": licence, "kind": kind, "source": source,
        "scope": "public" if licence is None else "per_licence", "code": code, "data_date": day,
        "source_key": key, "source_version": source_version, "transform_version": transform,
        "payload": payload, "first_seen_at": now, "available_at": now, "computed_at": None,
        "dependency_ids": [], "supersedes_id": prior.id if prior is not None else None,
    }
    values["version_hash"] = af.horizon_hash_v1(values)
    stmt = insert(versions).values(**values, id=uuid4()).on_conflict_do_nothing(
        index_elements=list(af.VERSION_KEY))
    version = conn.scalar(stmt.returning(af.c.id))
    if version is not None:
        return cast(UUID, version)
    row = conn.execute(select(versions).filter_by(
        **{k: values[k] for k in af.VERSION_KEY})).mappings().one()
    af._require(all(row[k] == value for k, value in values.items()), "version_hash_conflict")
    return cast(UUID, row.id)


def _event_fields(event: GbbqEvent) -> af.Payload:
    return {
        "code": event.code, "ex_date": event.ex_date.isoformat(),
        **{field: format(getattr(event, field), "f") for field in EVENT_FIELDS},
    }


def _record_fact(conn: Connection, event: GbbqEvent, snapshot: BareGbbqSnapshot,
                 now: datetime) -> None:
    # The base primary key binds the raw file, while the version layer uses stable K.
    conn.execute(insert(ex_rights_events).values(
        code=event.code, ex_date=event.ex_date, snapshot_sha256=snapshot.sha256,
        source=SOURCE, registered_at=now, **{key: getattr(event, key) for key in EVENT_FIELDS},
    ).on_conflict_do_nothing(index_elements=["code", "ex_date", "snapshot_sha256"]))


def _record_event(conn: Connection, owner: UUID, code: str, day: date, fields: af.Payload,
                  evidence: af.Payload, now: datetime, prior: RowMapping | None,
                  *, retracted: bool = False) -> None:
    digest = af.horizon_hash_v1(fields)
    if (prior is not None and prior.payload.get("retracted") is not True and not retracted
            and prior.payload["event_snapshot_sha256"] == digest):
        return
    payload = fields | {
        "snapshot_sha256": _event_key(code), "event_snapshot_sha256": digest,
        "evidence": evidence, "persisted_receipt": af.horizon_hash_v1(evidence),
    }
    if retracted:
        payload["retracted"] = True
    _append(conn, owner=owner, licence=None, kind="ex_rights", source=SOURCE, code=code,
            day=day, key=_event_key(code), source_version=evidence["gbbq_snapshot_sha256"],
            transform=DECODER, payload=payload, now=now, prior=prior)


def register_rights(
    conn: Connection, *, owner: UUID, code: str, snapshot: BareGbbqSnapshot,
    complete_sha256: str | None, cutoff: datetime,
) -> RegisteredRights:
    """Reconcile one source image in the caller's single transaction.

    complete_sha256 must come from independently verified complete-replacement
    evidence. The computed file digest alone does not authorize a withdrawal.
    """
    if complete_sha256 is not None:
        af._require(complete_sha256 == snapshot.sha256, "complete_snapshot_hash_mismatch")
        if snapshot.observation_only:
            check_observation_frames(snapshot, code)
    evidence = source_evidence(snapshot)
    lock_rights(conn, owner, code)
    now = af._persisted_at(conn)
    af._require(snapshot.obtained_at <= now < cutoff, "registration_outside_cutoff")
    prior = latest_complete_observation(conn, owner, code)
    observation_id = cast(UUID, prior.id) if prior is not None else None
    if prior is not None and (
        snapshot.obtained_at < prior.started_at
        or (snapshot.obtained_at == prior.started_at and prior.stats["evidence"] != evidence)
    ):
        log.warning("adjustment_observation_refused reason=snapshot_out_of_order "
                    "evidence=%s receipt_sha256=%s",
                    evidence, af.horizon_hash_v1(evidence))
        raise ValueError("snapshot_out_of_order")
    if prior is not None and snapshot.obtained_at == prior.started_at:
        af._require(prior.run_date == now.astimezone(af.BEIJING).date(),
                    "snapshot_already_registered_on_prior_day")
    heads = rights_heads(conn, owner, code)
    for head in heads.values():
        previous = af._aware(datetime.fromisoformat(head.payload["evidence"]["obtained_at"]))
        af._require(previous < snapshot.obtained_at or (
            previous == snapshot.obtained_at and head.source_version == snapshot.sha256
        ), "snapshot_out_of_order")
    events = {event.ex_date: event for event in snapshot.events if event.code == code}
    if complete_sha256 is not None:
        for day, head in sorted(heads.items()):
            if day not in events and head.payload.get("retracted") is not True:
                fields = {key: head.payload[key] for key in ("code", "ex_date", *EVENT_FIELDS)}
                _record_event(conn, owner, code, day, fields, evidence, now, head, retracted=True)
    for day, event in sorted(events.items()):
        _record_fact(conn, event, snapshot, now)
        _record_event(conn, owner, code, day, _event_fields(event), evidence, now, heads.get(day))
    if complete_sha256 is not None and (prior is None or snapshot.obtained_at > prior.started_at):
        # This receipt is not a Horizon input or an event. Commit it with the entire replacement.
        observation_id = uuid4()
        conn.execute(pipeline_runs.insert().values(
            id=observation_id, kind="daily_batch", step=OBSERVATION_STEP, status="ok",
            run_date=now.astimezone(af.BEIJING).date(), started_at=snapshot.obtained_at,
            finished_at=now, stats={"scope_key": _scope_key(owner, code), "evidence": evidence,
                                    "persisted_receipt": af.horizon_hash_v1(evidence)},
        ))
    current = rights_heads(conn, owner, code)
    return RegisteredRights(frozenset(r.id for r in current.values()), frozenset(events),
                            observation_id)


def register_reference_close(
    conn: Connection, *, owner: UUID, licence: UUID, code: str, bar: RowMapping,
    now: datetime,
) -> UUID:
    """Register a final, own, unadjusted close from the existing daily-bar table."""
    day = cast(date, bar.trade_date)
    af._require(bar.code == code and bar.source == "mairui" and bar.source_licence_id == licence
                and bar.adj_type == "none" and bar.is_suspended is False
                and bar.close is not None and bar.close > 0
                and datetime.combine(day, FINAL_AFTER, af.BEIJING) <= bar.fetched_at <= now,
                "reference_bar_required")
    rows = af._heads(conn, user_id=owner, licence_id=licence, kind="daily_bar",
                    source="mairui", code=code, data_date=day, source_key="none")
    af._require(len(rows) <= 1 and all(r.branches == 1 and version_intact(r) for r in rows),
                "reference_head_conflict")
    prior = rows[0] if rows else None
    fact = {"code": code, "trade_date": day.isoformat(), "adj_type": "none", "is_final": True,
            "close": format(bar.close, "f"), "fetched_at": _utc(bar.fetched_at)}
    receipt = af.horizon_hash_v1({"payload": fact, "licence_id": licence})
    if prior is not None and prior.source_version == receipt:
        return cast(UUID, prior.id)
    return _append(conn, owner=owner, licence=licence, kind="daily_bar", source="mairui",
                   code=code, day=day, key="none", source_version=receipt,
                   transform="owned-close-v1", payload=fact | {"persisted_receipt": receipt},
                   now=now, prior=prior)
