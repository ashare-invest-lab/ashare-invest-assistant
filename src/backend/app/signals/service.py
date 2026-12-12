# ruff: noqa: ANN401
"""Owner-transactional candidate admission. No shared signal-event dependency or IO."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Column,
    ColumnCollection,
    ColumnElement,
    Connection,
    DateTime,
    Row,
    String,
    and_,
    any_,
    case,
    cast,
    func,
    insert,
    null,
    or_,
    select,
    text,
    union_all,
    update,
)
from sqlalchemy.exc import DBAPIError, MultipleResultsFound, NoResultFound, SQLAlchemyError

from app.common.errors import AppError, ErrorCode
from app.config import get_settings
from app.config_files import MarketRulesConfig
from app.db.tables.accounts import accounts
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.research import action_plans, plan_versions, watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signal_events as events,
)
from app.db.tables.signals import (
    candidate_signals as signals,
)
from app.db.tables.signals import (
    non_executable_reasons as reasons,
)
from app.db.tables.signals import (
    plan_drafts,
    reason_status_events,
    user_restrictions,
)
from app.db.tables.strategy import (
    strategies,
    strategy_card_versions,
)
from app.db.tables.strategy import (
    strategy_instances as instances,
)
from app.db.tables.strategy import (
    strategy_versions as versions,
)
from app.db.tables.users import users
from app.importing.pipeline import live_snapshots
from app.market_rules.lots import lot_spec
from app.marketdata.trading_days import trading_day_expiry
from app.schemas.enums import Action, DataStatus, GapReason
from app.signals.admission import run_with_master_guard
from app.signals.execution import assess, condition
from app.signals.locks import LockScope, ScopeUnstableError, owner_lock, verified
from app.signals.models import Gap, MarketFacts, SignalInput
from app.signals.screen import screen_membership
from app.strategy.instances.service import owned
from app.strategy.universe_norm import board_in_universe, normalize_universe
from app.suggestions.risk import effective_config

BJT = dt.timezone(dt.timedelta(hours=8))
SAME_TEMPLATE_COOLDOWN_TEXT = "同模板同证券冷却至到期交易日15:00（北京时间）"
TERMINAL = {"confirmed", "dismissed", "expired", "invalidated", "superseded"}
BLOCK_EXITS = {"drafted", "released", "dismissed", "expired", "invalidated", "superseded"}
RESTRICTION_REASON_CODES = {
    "blocklist": "BLOCKLISTED",
    "mute": "USER_MUTED",
    "cooling_off": "COOLING_OFF",
}


def owned_signal(
    conn: Connection, user_id: uuid.UUID, signal_id: uuid.UUID, *, lock: bool = False
) -> Any:
    query = select(signals).where(signals.c.id == signal_id, signals.c.user_id == user_id)
    if lock:
        query = query.with_for_update()
    row = conn.execute(query).one_or_none()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


def database_now(conn: Connection) -> dt.datetime:
    sample = select(func.clock_timestamp(type_=DateTime(timezone=True)))
    return conn.execute(sample.execution_options(signal_clock_sample=True)).scalar_one()


def expired_at(
    signal_columns: ColumnCollection[str, Column[Any]], checked_at_expr: ColumnElement[dt.datetime]
) -> ColumnElement[bool]:
    # A NULL deadline never matches CASE WHEN. Scalar callers use IS TRUE.
    return and_(
        signal_columns.state.not_in(TERMINAL),
        signal_columns.valid_until <= checked_at_expr,
    )


def _live_drafts(row: Any, at: dt.datetime) -> Any:
    return (
        select(plan_drafts.c.id)
        .where(
            plan_drafts.c.user_id == row.user_id,
            row.id == any_(plan_drafts.c.signal_ids),
            plan_drafts.c.status == "pending",
            plan_drafts.c.created_at <= at,
            plan_drafts.c.expires_at > at,
        )
        .order_by(plan_drafts.c.id)
        .with_for_update()
    )


def _draft_ids(raw: object) -> list[uuid.UUID]:
    if not isinstance(raw, list) or not all(isinstance(value, str) for value in raw):
        return []
    try:
        return [uuid.UUID(value.lower()) for value in raw]
    except ValueError:
        return []


def _unconsumed_interruptions(conn: Connection, row: Any) -> list[Any]:
    history = conn.execute(
        select(
            events.c.id, events.c.at, events.c.detail, events.c.from_state, events.c.to_state
        ).where(
            events.c.signal_id == row.id,
            or_(
                and_(
                    events.c.from_state == "drafted",
                    events.c.to_state == "blocked",
                    events.c.detail["pending_draft_ids"].is_not(None),
                ),
                events.c.detail["interruption_ids"].is_not(None),
            ),
        )
    ).all()
    consumed: set[uuid.UUID] = set()
    for event in history:
        if (
            event.from_state == "blocked"
            and event.to_state in BLOCK_EXITS
            and isinstance(event.detail, dict)
        ):
            consumed.update(_draft_ids(event.detail.get("interruption_ids")))
    return [
        e
        for e in history
        if e.from_state == "drafted"
        and e.to_state == "blocked"
        and isinstance(e.detail, dict)
        and "pending_draft_ids" in e.detail
        and e.id not in consumed
    ]


def transition(
    conn: Connection,
    row: Any,
    target: str,
    cause: str,
    at: dt.datetime,
    detail: dict[str, Any] | None = None,
) -> None:
    row = owned_signal(conn, row.user_id, row.id, lock=True)
    if row.state == target or row.state in TERMINAL:
        return
    at = max(at, row.state_changed_at)
    if row.state == "drafted" and target == "blocked":
        check_at = max(row.state_changed_at, database_now(conn))
        ids = conn.execute(_live_drafts(row, check_at)).scalars()
        detail = {**(detail or {}), "pending_draft_ids": [str(i) for i in ids]}
    if row.state == "blocked":
        marks = _unconsumed_interruptions(conn, row)
        if marks:
            detail = {**(detail or {}), "interruption_ids": [str(m.id) for m in marks]}
            if target == "released" and len(marks) == 1 and marks[0].at == row.state_changed_at:
                check_at = max(at, database_now(conn))
                original = _draft_ids(marks[0].detail["pending_draft_ids"])
                if (
                    original
                    and (row.valid_until is None or row.valid_until > check_at)
                    and conn.execute(
                        _live_drafts(row, check_at).where(plan_drafts.c.id.in_(original))
                    ).first()
                ):
                    target, cause = "drafted", "reason_released"
    _write_transition(conn, row, target, cause, at, detail)


def _write_transition(
    conn: Connection,
    row: Any,
    target: str,
    cause: str,
    at: dt.datetime,
    detail: dict[str, Any] | None,
) -> None:
    # Use the timestamp returned by the guarded update for the event in this transaction.
    previous = (
        select(signals.c.id, signals.c.created_at, signals.c.state_changed_at)
        .where(
            signals.c.id == row.id,
            signals.c.created_at == row.created_at,
            signals.c.user_id == row.user_id,
            signals.c.state == row.state,
        )
        .with_for_update()
        .cte("previous_state")
    )
    stamp = func.greatest(previous.c.state_changed_at, at)
    changed = conn.execute(
        update(signals)
        .where(
            signals.c.id == previous.c.id,
            signals.c.created_at == previous.c.created_at,
            signals.c.state == row.state,
            signals.c.state_changed_at == previous.c.state_changed_at,
        )
        .values(state=target, state_changed_at=stamp)
        .returning(signals.c.state_changed_at)
    ).first()
    if changed is not None:
        conn.execute(
            insert(events).values(
                id=uuid.uuid4(),
                signal_id=row.id,
                from_state=row.state,
                to_state=target,
                cause=cause,
                at=changed.state_changed_at,
                detail=detail,
            )
        )


def release_last_reason(
    conn: Connection,
    signal: Any,
    at: dt.datetime,
    *,
    planned: bool = False,
    cause: str = "reason_released",
    detail: dict[str, Any] | None = None,
) -> None:
    if not planned:
        owner, identifier = signal.user_id, signal.id
        owner_lock(conn, owner)

        def discover(scope: LockScope) -> Row[Any] | None:
            current = conn.execute(
                select(signals).where(signals.c.user_id == owner, signals.c.id == identifier)
            ).first()
            if current is not None:
                scope.bindings.append(
                    (current._mapping["state"], current._mapping["state_changed_at"])
                )
                scope.candidates(conn, owner, [identifier], drafts=[identifier])
            return current

        signal = verified(conn, discover)
    if signal is None or signal.state != "blocked":
        return
    # Read active reason bindings and possible draft interruptions in one round trip.
    # Only a previously interrupted signal needs the full event-pairing lookup.
    active = select(reasons.c.signal_id).where(
        reasons.c.user_id == signal.user_id,
        reasons.c.signal_id == signal.id,
        reasons.c.status == "active",
    )
    marked = (
        select(events.c.id)
        .where(
            events.c.signal_id == signal.id,
            events.c.from_state == "drafted",
            events.c.to_state == "blocked",
            events.c.detail["pending_draft_ids"].is_not(None),
        )
        .exists()
    )
    checks = union_all(active, select(null().label("signal_id")).where(marked)).subquery()
    rows = conn.execute(select(checks.c.signal_id)).all()
    if any(r.signal_id is not None for r in rows):
        return
    if rows:
        transition(conn, signal, "released", cause, at, detail)
    else:
        _write_transition(conn, signal, "released", cause, at, detail)


def calendar_state(
    conn: Connection, at: dt.datetime, rules: MarketRulesConfig
) -> tuple[bool, dt.datetime | None]:
    day = at.astimezone(BJT).date()
    current = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open).where(
            trading_calendar.c.date == day
        )
    ).one_or_none()
    if current is None:
        lo, hi = conn.execute(
            select(func.min(trading_calendar.c.date), func.max(trading_calendar.c.date))
        ).one()
        raise AppError(
            ErrorCode.CALENDAR_NOT_COVERED,
            details={
                "date": day.isoformat(),
                "coverage_start": lo.isoformat() if lo else None,
                "coverage_end": hi.isoformat() if hi else None,
            },
        )
    segment = rules.segment_for(day)
    if segment is None:
        raise ValueError("market_rule_segment_missing")
    periods = segment.sessions
    clock = at.astimezone(BJT).time().replace(tzinfo=None)
    trading = bool(
        current.is_open
        and (
            periods.morning[0] <= clock < periods.morning[1]
            or periods.afternoon[0] <= clock < periods.closing_auction[1]
        )
    )
    # Only exchange-seeded dates; no weekday/holiday inference.
    next_day = (
        day
        if current.is_open and clock < periods.morning[0]
        else conn.execute(
            select(trading_calendar.c.date)
            .where(trading_calendar.c.date > day, trading_calendar.c.is_open.is_(True))
            .order_by(trading_calendar.c.date)
            .limit(1)
        ).scalar_one_or_none()
    )
    next_open = dt.datetime.combine(next_day, periods.morning[0], BJT) if next_day else None
    if not trading and next_open is None:
        raise AppError(
            ErrorCode.CALENDAR_NOT_COVERED,
            details={"date": day.isoformat(), "issue": "next_session_missing"},
        )
    return trading, next_open


def same_template_expiry(
    conn: Connection,
    previous_created_at: dt.datetime,
    cooldown_days: int,
) -> dt.datetime | None:
    """Return the Beijing 15:00 expiry using only sourced trading-calendar rows."""
    return trading_day_expiry(conn, previous_created_at, cooldown_days)


def same_template_release(expiry_at: dt.datetime) -> dict[str, Any]:
    return {
        "kind": "time",
        "expr": None,
        "at": expiry_at.isoformat(),
        "event": None,
        "action": None,
        "check_on": ["schedule"],
        "human_text": SAME_TEMPLATE_COOLDOWN_TEXT,
        "machine_checkable": True,
    }


def same_template_cooldown(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    security_code: str,
    strategy_version_id: uuid.UUID,
    created_at: dt.datetime,
    cooldown_days: int,
) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    """Find a visible same-template predecessor and derive its cooldown."""
    previous = conn.execute(
        select(signals.c.created_at)
        .where(
            signals.c.user_id == user_id,
            signals.c.security_code == security_code,
            signals.c.strategy_version_id == strategy_version_id,
            signals.c.created_at <= created_at,
        )
        .order_by(signals.c.created_at.desc(), signals.c.id.desc())
        .limit(1)
    ).one_or_none()
    if previous is None:
        return None, None
    expiry_at = same_template_expiry(conn, previous.created_at, cooldown_days)
    if expiry_at is None:
        return None, {
            "key": "same_template_cooldown",
            "reason": GapReason.NO_SOURCE.value,
            "message": "同模板冷却交易日历缺失或覆盖不足",
        }
    if created_at >= expiry_at:
        return None, None
    return same_template_release(expiry_at), None


def add_reason(
    conn: Connection,
    *,
    signal_id: uuid.UUID,
    user_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    code: str,
    release: dict[str, Any],
    at: dt.datetime,
    evidence: list[dict[str, Any]],
    salt: str = "",
) -> uuid.UUID:
    identifier = uuid.uuid5(signal_id, code + salt)
    if conn.execute(select(reasons.c.id).where(reasons.c.id == identifier)).first():
        return identifier
    conn.execute(
        insert(reasons).values(
            id=identifier,
            signal_id=signal_id,
            user_id=user_id,
            code=code,
            description=release["human_text"],
            evidence=evidence,
            epistemic_type="hypothesis"
            if any(item["epistemic_type"] == "hypothesis" for item in evidence)
            else "fact",
            detected_at=at,
            snapshot_id=snapshot_id,
            release_condition=release,
            check_on=release["check_on"],
            machine_checkable=release["machine_checkable"],
            next_check_at=release["at"],
            status="active",
            released_by="system",
        )
    )
    conn.execute(
        insert(reason_status_events).values(
            id=uuid.uuid4(), reason_id=identifier, from_status=None, to_status="active", at=at
        )
    )
    return identifier


def _last_until(deadlines: list[dt.datetime | None]) -> dt.datetime | None:
    """Aggregate a non-empty group. An indefinite blocker has no automatic release."""
    return None if None in deadlines else max(d for d in deadlines if d is not None)


def cooling_matches(user_id: uuid.UUID, at: dt.datetime | ColumnElement[dt.datetime]) -> Any:
    """Only the owner's restrictions in force at admission AND still in force now."""
    s, r = signals.c, user_restrictions.c
    return (
        select(s.id, r.until)
        .select_from(signals)
        .outerjoin(versions, versions.c.id == s.strategy_version_id)
        .join(user_restrictions, r.user_id == s.user_id)
        .where(
            s.user_id == user_id, r.kind == "cooling_off",
            r.created_at <= s.created_at,
            or_(r.removed_at.is_(None), and_(r.removed_at > s.created_at, r.removed_at > at)),
            or_(r.until.is_(None), and_(r.until > s.created_at, r.until > at)),
            or_(
                and_(r.target_type == "security", r.target_id == s.security_code),
                and_(r.target_type == "instance", r.target_id == cast(s.instance_id, String)),
                and_(r.target_type == "strategy",
                     r.target_id == cast(versions.c.strategy_id, String)),
            ),
        )
    )


def legacy_cooling(user_id: uuid.UUID, at: dt.datetime) -> Any:
    """Project a premature cooling release only where there is no current active cooling reason."""
    latest = (
        select(reasons.c.signal_id, reasons.c.id, reasons.c.released_at)
        .where(
            reasons.c.user_id == user_id,
            reasons.c.code == "COOLING_OFF",
            reasons.c.status == "released",
        )
        .distinct(reasons.c.signal_id)
        .order_by(reasons.c.signal_id, reasons.c.released_at.desc(), reasons.c.id.desc())
        .subquery()
    )
    active = select(reasons.c.id).where(
        reasons.c.user_id == user_id,
        reasons.c.signal_id == signals.c.id,
        reasons.c.code == "COOLING_OFF",
        reasons.c.status == "active",
    )
    # A live read cannot predate the release or the candidate's last transition.
    boundary = func.greatest(at, latest.c.released_at, signals.c.state_changed_at)
    matches = (
        cooling_matches(user_id, boundary)
        .join(latest, latest.c.signal_id == signals.c.id)
        .where(signals.c.state.not_in(TERMINAL), ~active.exists())
        .add_columns(latest.c.id.label("cooling_reason_id"))
        .subquery()
    )
    deadline = case((func.count() == func.count(matches.c.until), func.max(matches.c.until)))
    return (
        select(matches.c.id, matches.c.cooling_reason_id, deadline.label("cooling_until"))
        .group_by(matches.c.id, matches.c.cooling_reason_id)
        .subquery()
    )


def active_cooling(
    conn: Connection,
    user_id: uuid.UUID,
    signal_ids: set[uuid.UUID],
    at: dt.datetime,
    *,
    exclude: uuid.UUID | None = None,
) -> dict[uuid.UUID, dt.datetime | None]:
    if not signal_ids:
        return {}
    query = cooling_matches(user_id, at).where(signals.c.id.in_(signal_ids))
    if exclude is not None:
        query = query.where(user_restrictions.c.id != exclude)
    rows = conn.execute(query).all()
    deadlines: dict[uuid.UUID, list[dt.datetime | None]] = {}
    for row in rows:
        deadlines.setdefault(row.id, []).append(row.until)
    return {sid: _last_until(items) for sid, items in deadlines.items()}


def _refresh_cooling_deadline(conn: Connection, reason: Any, until: dt.datetime | None) -> None:
    release = reason.release_condition or {}
    stamp = until.isoformat() if until is not None else None
    try:
        matched = (
            dt.datetime.fromisoformat(release["at"]) == until
            if release.get("at") is not None
            else "at" in release and until is None
        )
    except (TypeError, ValueError):
        matched = False
    if not matched or reason.next_check_at != until:
        conn.execute(
            update(reasons)
            .where(
                reasons.c.id == reason.id,
                reasons.c.user_id == reason.user_id,
                reasons.c.status == "active",
            )
            .values(release_condition={**release, "at": stamp}, next_check_at=until)
        )


def cooling_scope(
    conn: Connection, scope: LockScope, owner: uuid.UUID, ids: set[uuid.UUID]
) -> None:
    # Include time boundaries on either side of the post-lock wall clock.
    r = user_restrictions.c
    candidates = select(signals).where(signals.c.user_id == owner, signals.c.id.in_(ids))
    scope.include(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            r.user_id == owner,
            r.kind == "cooling_off",
            r.removed_at.is_(None),
            or_(
                and_(
                    r.target_type == "security",
                    r.target_id.in_(candidates.with_only_columns(signals.c.security_code)),
                ),
                and_(
                    r.target_type == "instance",
                    r.target_id.in_(
                        candidates.with_only_columns(cast(signals.c.instance_id, String))
                    ),
                ),
                and_(
                    r.target_type == "strategy",
                    r.target_id.in_(
                        select(cast(versions.c.strategy_id, String)).where(
                            versions.c.id.in_(
                                candidates.with_only_columns(signals.c.strategy_version_id)
                            )
                        )
                    ),
                ),
            ),
        ),
    )


def attach_cooling_to_candidates(
    conn: Connection,
    owner: uuid.UUID,
    ids: set[uuid.UUID],
    archive_at: dt.datetime,
    *,
    planned: bool = False,
) -> None:
    """Apply the complete batch of restrictions to validated, locked, fresh candidates."""
    if not ids:
        return
    if not planned:
        owner_lock(conn, owner)

        def discover(scope: LockScope) -> None:
            scope.include(conn, users, select(users).where(users.c.id == owner))
            cooling_scope(conn, scope, owner, ids)
            scope.reason_snapshots(conn, owner, ids)
            scope.candidates(conn, owner, ids, drafts=ids)

        verified(conn, discover)
    candidates = conn.execute(
        select(signals)
        .where(signals.c.user_id == owner, signals.c.id.in_(ids), signals.c.state.not_in(TERMINAL))
        .order_by(signals.c.id)
    ).all()
    current = {}
    for reason in conn.execute(
        select(reasons).where(
            reasons.c.user_id == owner,
            reasons.c.signal_id.in_(ids),
            reasons.c.status == "active",
            reasons.c.code == "COOLING_OFF",
        )
    ):
        if reason.signal_id in current:
            raise ValueError(f"duplicate_active_cooling_reason:{reason.signal_id}")
        current[reason.signal_id] = reason
    at = max(
        archive_at,
        database_now(conn),
    )
    # A scheduled release can leave the candidate blocked on another reason.
    # Keep that release as a visibility boundary even without a state change.
    released_at = (
        select(func.max(reasons.c.released_at))
        .where(
            reasons.c.user_id == owner,
            reasons.c.signal_id == signals.c.id,
            reasons.c.code == "COOLING_OFF",
            reasons.c.status == "released",
        )
        .correlate(signals)
        .scalar_subquery()
    )
    boundary = func.greatest(signals.c.state_changed_at, released_at, at)
    matches = (
        cooling_matches(owner, at)
        .add_columns(boundary.label("checked_at"))
        .where(
            signals.c.id.in_(ids),
            or_(user_restrictions.c.until.is_(None), user_restrictions.c.until > boundary),
            or_(
                user_restrictions.c.removed_at.is_(None), user_restrictions.c.removed_at > boundary
            ),
        )
    )
    coverage: dict[uuid.UUID, list[dt.datetime | None]] = {}
    checked = {}
    for sid, until, check_at in conn.execute(matches):
        coverage.setdefault(sid, []).append(until)
        checked[sid] = check_at
    for row in candidates:
        check_at = checked.get(row.id, at)
        if row.id not in coverage:
            if row.id in current:
                _release_due_reason(conn, current[row.id], row, check_at)
            continue
        if row.valid_until is not None and row.valid_until <= check_at:
            continue
        until = _last_until(coverage[row.id])
        if row.id in current:
            _refresh_cooling_deadline(conn, current[row.id], until)
        else:
            add_reason(
                conn,
                signal_id=row.id,
                user_id=owner,
                snapshot_id=row.snapshot_id,
                code="COOLING_OFF",
                release=condition("COOLING_OFF", at=until),
                evidence=row.evidence,
                salt=str(uuid.uuid4()),
                at=check_at,
            )
        if row.state != "blocked":
            transition(conn, row, "blocked", "executability_check", check_at)


def _release_due_reason(
    conn: Connection, reason: Any, signal: Any, checked_at: dt.datetime
) -> bool:
    release = reason.release_condition or {}
    if release.get("kind") != "time" or "schedule" not in (release.get("check_on") or []):
        return False
    due = release.get("at")
    if not due:
        return False
    try:
        due_at = dt.datetime.fromisoformat(str(due))
    except ValueError:
        return False
    if due_at.tzinfo is None or due_at > checked_at:
        return False
    evidence = {"scheduled_at": due_at.isoformat(), "rechecked_at": checked_at.isoformat()}
    conn.execute(
        update(reasons)
        .where(reasons.c.id == reason.id, reasons.c.status == "active")
        .values(
            status="released",
            released_at=checked_at,
            released_by="system",
            release_evidence=evidence,
        )
    )
    conn.execute(
        insert(reason_status_events).values(
            id=uuid.uuid4(),
            reason_id=reason.id,
            from_status="active",
            to_status="released",
            at=checked_at,
            evaluated_value=evidence,
        )
    )
    if signal is not None:
        release_last_reason(conn, signal, checked_at, planned=True)
    return True


def release_due_schedule_reasons(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    at: dt.datetime | None = None,
    cooling_ids: list[uuid.UUID] | None = None,
    extra_reason_id: uuid.UUID | None = None,
    planned: bool = False,
) -> list[uuid.UUID]:
    """Apply the existing schedule check to due time-based reasons."""
    active = (reasons.c.user_id == user_id) & (reasons.c.status == "active")
    if cooling_ids is not None:
        active &= reasons.c.signal_id.in_(cooling_ids) & (reasons.c.code == "COOLING_OFF")
    scope = active
    if extra_reason_id is not None:
        scope |= (reasons.c.user_id == user_id) & (reasons.c.id == extra_reason_id)
    if not planned:
        owner_lock(conn, user_id)

        def discover(locks: LockScope) -> None:
            locks.include(
                conn,
                user_restrictions,
                select(user_restrictions).where(
                    user_restrictions.c.user_id == user_id, user_restrictions.c.removed_at.is_(None)
                ),
            )
            ids = {row.signal_id for row in conn.execute(select(reasons.c.signal_id).where(scope))}
            locks.candidates(
                conn,
                user_id,
                ids,
                drafts=ids,
                extra_reasons=[extra_reason_id] if extra_reason_id else [],
            )

        verified(conn, discover)
    candidate_signal_ids = {
        row.signal_id for row in conn.execute(select(reasons.c.signal_id).where(scope)).all()
    }
    if not candidate_signal_ids:
        return []
    candidate_rows = (
        conn.execute(
            select(signals)
            .where(signals.c.user_id == user_id, signals.c.id.in_(candidate_signal_ids))
            .order_by(signals.c.id, signals.c.created_at)
            .with_for_update()
        ).all()
        if candidate_signal_ids
        else []
    )
    candidate_by_id = {row.id: row for row in candidate_rows}
    rows = conn.execute(
        select(reasons)
        .where(scope, reasons.c.signal_id.in_(candidate_signal_ids))
        .order_by(reasons.c.id)
        .with_for_update()
    ).all()
    if at is None:
        at = database_now(conn)
    cooling_signals = {r.signal_id for r in rows if r._mapping["code"] == "COOLING_OFF"}
    cooling_at = (
        max(
            at,
            database_now(conn),
        )
        if cooling_signals
        else at
    )
    cooling = active_cooling(conn, user_id, cooling_signals, cooling_at)
    released: list[uuid.UUID] = []
    for reason in rows:
        if reason.id == extra_reason_id and reason.status != "active":
            continue
        release = reason.release_condition or {}
        if release.get("kind") != "time" or "schedule" not in (release.get("check_on") or []):
            continue
        if reason.signal_id in cooling and reason.code == "COOLING_OFF":
            # Older active reasons may have saved only the first matching deadline.
            _refresh_cooling_deadline(conn, reason, cooling[reason.signal_id])
            continue
        checked_at = cooling_at if reason._mapping["code"] == "COOLING_OFF" else at
        if _release_due_reason(conn, reason, candidate_by_id.get(reason.signal_id), checked_at):
            released.append(reason.id)
    return released


def restriction_candidates(
    user_id: uuid.UUID, restriction: Any, at: dt.datetime
) -> tuple[Any, list[dict[str, Any]]]:
    restriction_created_at = restriction.created_at
    candidate_conditions = [
        signals.c.user_id == user_id,
        signals.c.created_at < at,
    ]
    candidate_conditions.append(signals.c.created_at >= restriction_created_at)
    restriction_until = restriction.until
    if restriction_until is not None:
        candidate_conditions.append(signals.c.created_at < restriction_until)
    candidate_query = select(signals)
    if restriction.target_type == "security":
        candidate_conditions.append(signals.c.security_code == restriction.target_id)
    elif restriction.target_type == "instance":
        candidate_conditions.append(signals.c.instance_id == restriction.target_id)
    elif restriction.target_type == "strategy":
        try:
            strategy_id = uuid.UUID(str(restriction.target_id))
        except ValueError:
            return (
                None,
                [
                    {
                        "key": f"restriction:{restriction.id}",
                        "reason": "no_source",
                        "message": "关联策略标识无效，无法重查",
                    }
                ],
            )
        candidate_query = candidate_query.join(
            versions, versions.c.id == signals.c.strategy_version_id
        )
        candidate_conditions.append(versions.c.strategy_id == strategy_id)
    else:
        return (
            None,
            [
                {
                    "key": f"restriction:{restriction.id}",
                    "reason": "no_source",
                    "message": "限制目标类型未知，无法重查",
                }
            ],
        )

    return candidate_query.where(*candidate_conditions), []


@dataclass
class RestrictionChanges:
    actions: list[tuple[Row[Any], str, dt.datetime | None]] = field(default_factory=list)
    remaining: list[uuid.UUID] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)


def restriction_scope(
    conn: Connection, locks: LockScope, user_id: uuid.UUID, restriction: Any, at: dt.datetime
) -> RestrictionChanges:
    r = user_restrictions.c
    locks.include(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            r.user_id == user_id, or_(r.id == restriction.id, r.removed_at.is_(None))
        ),
    )
    locks.bindings.append(tuple(restriction))
    changes = RestrictionChanges()
    locks.bindings.append(changes)
    code = RESTRICTION_REASON_CODES.get(restriction.kind)
    if code is None:
        return changes

    candidate_query, invalid = restriction_candidates(user_id, restriction, at)
    if candidate_query is None:
        changes.gaps.extend(invalid)
        return changes
    candidate_rows = conn.execute(
        candidate_query.order_by(signals.c.id, signals.c.created_at)
    ).all()
    candidate_by_id = {row.id: row for row in candidate_rows}
    candidate_ids = set(candidate_by_id)
    locks.candidates(conn, user_id, candidate_ids)
    if not candidate_ids:
        return changes
    reason_conditions = [
        reasons.c.user_id == user_id,
        reasons.c.code == code,
        reasons.c.status == "active",
    ]
    reason_conditions.append(reasons.c.signal_id.in_(candidate_ids))
    reason_rows = conn.execute(
        select(reasons).where(*reason_conditions).order_by(reasons.c.id)
    ).all()
    if not reason_rows:
        return changes

    strategy_ids = {
        row.strategy_version_id for row in candidate_rows if row.strategy_version_id is not None
    }
    strategy_rows = (
        conn.execute(
            select(versions.c.id, versions.c.strategy_id).where(versions.c.id.in_(strategy_ids))
        ).all()
        if strategy_ids
        else []
    )
    strategies_by_version = {row.id: row.strategy_id for row in strategy_rows}
    remaining_restrictions = conn.execute(
        select(user_restrictions)
        .where(
            user_restrictions.c.user_id == user_id,
            user_restrictions.c.id != restriction.id,
            user_restrictions.c.removed_at.is_(None),
        )
    ).all()

    def matches_target(candidate: Any, r: Any = restriction) -> bool:
        target_type = r.target_type
        if target_type == "security":
            return bool(candidate.security_code == r.target_id)
        if target_type == "instance":
            return bool(str(candidate.instance_id) == r.target_id)
        if target_type == "strategy":
            return bool(
                str(strategies_by_version.get(candidate.strategy_version_id)) == str(r.target_id)
            )
        return False

    def covered_by_other_restriction(candidate: Any) -> bool:
        candidate_created_at = candidate.created_at
        for other in remaining_restrictions:
            if other.kind != restriction.kind or not matches_target(candidate, other):
                continue
            if other.created_at > candidate_created_at:
                continue
            if other.until is not None and candidate_created_at >= other.until:
                continue
            return True
        return False

    cooling = (
        active_cooling(conn, user_id, candidate_ids, at, exclude=restriction.id)
        if code == "COOLING_OFF"
        else {}
    )
    for reason in reason_rows:
        reason_id = reason.id
        candidate = candidate_by_id.get(reason.signal_id)
        if candidate is None:
            changes.remaining.append(reason_id)
            changes.gaps.append(
                {
                    "key": f"reason:{reason_id}",
                    "reason": "no_source",
                    "message": "关联候选信号缺失，无法重查",
                }
            )
            continue
        if restriction.target_type == "strategy" and candidate.strategy_version_id not in (
            strategies_by_version
        ):
            changes.gaps.append(
                {
                    "key": f"reason:{reason_id}",
                    "reason": "no_source",
                    "message": "关联策略版本缺失，无法重查",
                }
            )
            continue
        if not matches_target(candidate):
            continue
        if candidate.id in cooling:
            changes.actions.append((reason, "deadline", cooling[candidate.id]))
            changes.remaining.append(reason_id)
            continue
        if code != "COOLING_OFF" and covered_by_other_restriction(candidate):
            changes.remaining.append(reason_id)
            continue
        changes.actions.append((reason, "release", None))
    releasing = {
        reason._mapping["signal_id"] for reason, op, _ in changes.actions if op == "release"
    }
    locks.candidates(conn, user_id, releasing, drafts=releasing)
    return changes


def recheck_restriction(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    restriction: Any,
    at: dt.datetime,
    prepared: RestrictionChanges | None = None,
) -> tuple[list[uuid.UUID], list[uuid.UUID], list[dict[str, Any]]]:
    if prepared is None:
        owner_lock(conn, user_id)

        def discover(scope: LockScope) -> RestrictionChanges:
            target = conn.execute(
                select(user_restrictions).where(
                    user_restrictions.c.user_id == user_id, user_restrictions.c.id == restriction.id
                )
            ).first()
            if target is None:
                raise AppError(ErrorCode.NOT_FOUND)
            return restriction_scope(conn, scope, user_id, target, at)

        prepared = verified(conn, discover)
    released: list[uuid.UUID] = []
    released_signal_ids: set[uuid.UUID] = set()
    for reason, operation, until in prepared.actions:
        if operation == "deadline":
            _refresh_cooling_deadline(conn, reason, until)
            continue
        reason_id = reason._mapping["id"]
        evidence = {
            "restriction_id": str(restriction.id),
            "rechecked_at": at.isoformat(),
        }
        conn.execute(
            update(reasons)
            .where(reasons.c.id == reason_id, reasons.c.status == "active")
            .values(
                status="released",
                released_at=at,
                released_by="system",
                release_evidence=evidence,
            )
        )
        conn.execute(
            insert(reason_status_events).values(
                id=uuid.uuid4(),
                reason_id=reason_id,
                from_status="active",
                to_status="released",
                at=at,
                evaluated_value=evidence,
            )
        )
        released.append(reason_id)
        released_signal_ids.add(reason._mapping["signal_id"])

    for signal_id in sorted(released_signal_ids):
        signal = conn.execute(
            select(signals)
            .where(signals.c.id == signal_id, signals.c.user_id == user_id)
            .with_for_update()
        ).one_or_none()
        if signal is not None:
            release_last_reason(conn, signal, at, planned=True)
    return released, prepared.remaining, prepared.gaps


def snapshot_items(content: SignalInput, facts: MarketFacts) -> dict[str, Any]:
    """Opaque immutable input payload for the existing data_snapshots table.

    The trusted producer persists this under content.snapshot_id with the owner;
    values/evidence and execution facts remain traceable, not merely a status label.
    """
    return {
        "schema_version": "tb74-evaluated-v1",
        "signal_input": content.model_dump(mode="json"),
        "market_facts": facts.model_dump(mode="json"),
        "data_status_block": {
            "data_status": content.data_status.value,
            "data_as_of": content.data_as_of.isoformat(),
            "gaps": [gap.model_dump(mode="json") for gap in content.gaps],
        },
    }


def add_same_template_gap(content: SignalInput, gap: dict[str, str] | None) -> SignalInput:
    """Include a cooldown source gap in the immutable signal input once."""
    if gap is None or any(item.key == gap["key"] for item in content.gaps):
        return content
    return content.model_copy(
        update={
            "data_status": (
                DataStatus.PARTIAL
                if content.data_status == DataStatus.FRESH
                else content.data_status
            ),
            "gaps": [*content.gaps, Gap.model_validate(gap)],
        }
    )


def configured_same_template_days(
    conn: Connection, user_id: uuid.UUID, explicit: int | None
) -> int:
    if explicit is not None:
        return explicit
    return effective_config(
        conn, user_id, get_settings().business.risk_controls
    ).executability.same_template_cooldown_days


def candidate_inputs_scope(
    conn: Connection,
    scope: LockScope,
    owner: uuid.UUID,
    inputs: list[tuple[uuid.UUID, SignalInput]],
) -> None:
    scope.include(conn, users, select(users).where(users.c.id == owner))
    actionable = [
        (instance, content)
        for instance, content in inputs
        if content.proposed_action not in {"hold", "wait"}
    ]
    if not actionable:
        return
    codes = {content.security_code for _, content in actionable}
    instance_ids = {instance for instance, _ in actionable}
    scope.parents(conn, owner, codes, instance_ids)
    scope.snapshots(conn, owner, {content.snapshot_id for _, content in actionable})
    peers: set[uuid.UUID] = set()
    for instance, content in actionable:
        buy = content.proposed_action in {"buy", "add"}
        peers.update(
            conn.scalars(
                select(signals.c.id).where(
                    signals.c.user_id == owner,
                    signals.c.security_code == content.security_code,
                    signals.c.instance_id != instance,
                    signals.c.state.in_(["open", "blocked", "released", "drafted"]),
                    signals.c.proposed_action.in_(["reduce", "sell"] if buy else ["buy", "add"]),
                )
            )
        )
    r = user_restrictions.c
    strategy_ids = [str(key[0]) for key in scope.keys.get(strategies, ())]
    scope.include(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            r.user_id == owner,
            r.removed_at.is_(None),
            or_(
                and_(r.target_type == "security", r.target_id.in_(codes)),
                and_(r.target_type == "instance", r.target_id.in_(list(map(str, instance_ids)))),
                and_(r.target_type == "strategy", r.target_id.in_(strategy_ids)),
            ),
        ),
    )
    scope.candidates(conn, owner, peers, drafts=peers)
    scope.reason_snapshots(conn, owner, peers)


def write_candidate(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    instance_id: uuid.UUID,
    content: SignalInput,
    facts: MarketFacts,
    market_rules: MarketRulesConfig,
    same_template_cooldown_days: int | None = None,
    locked_scope: LockScope | None = None,
    origin_signal_event_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Trusted producer input, never a public user-authored signal. Caller owns transaction."""
    if locked_scope is None:
        owner_lock(conn, user_id)

        def discover(scope: LockScope) -> LockScope:
            if origin_signal_event_id is not None and content.proposed_action not in {
                "hold",
                "wait",
            }:
                from app.db.tables.realtime import signal_events

                scope.include(
                    conn,
                    signal_events,
                    select(signal_events).where(signal_events.c.id == origin_signal_event_id),
                )
            candidate_inputs_scope(conn, scope, user_id, [(instance_id, content)])
            return scope

        locked_scope = verified(conn, discover)
    if (user_id,) not in locked_scope.keys.get(users, set()) or conn.scalar(
        select(users.c.status).where(users.c.id == user_id)
    ) != "approved":
        return {"id": None, "diagnostic": "user_not_approved"}
    if content.proposed_action in {"hold", "wait"}:
        return {"id": None, "diagnostic": "no_candidate_action"}
    same_template_cooldown_days = configured_same_template_days(
        conn, user_id, same_template_cooldown_days
    )
    if (instance_id,) not in locked_scope.keys.get(instances, set()):
        raise AppError(ErrorCode.NOT_FOUND)
    instance = owned(conn, user_id, instance_id)
    if instance.status != "active":
        return {"id": None, "diagnostic": "instance_not_active"}
    actual = instance.derived_strategy_version_id or instance.strategy_version_id
    version = conn.execute(select(versions).where(versions.c.id == actual)).one()
    cooldown, cooldown_gap = same_template_cooldown(
        conn,
        user_id=user_id,
        security_code=content.security_code,
        strategy_version_id=actual,
        created_at=content.created_at,
        cooldown_days=same_template_cooldown_days,
    )
    content = add_same_template_gap(content, cooldown_gap)

    template_owner = conn.execute(
        select(strategies.c.owner_user_id).where(strategies.c.id == version.strategy_id)
    ).scalar_one()
    if template_owner is not None and template_owner != user_id:
        raise AppError(ErrorCode.NOT_FOUND)
    from app.config import get_settings
    from app.db.tables.strategy import strategy_instances
    from app.strategy.runtime import is_authorized_shadow, is_shadow_marked, runnable

    role = conn.execute(select(users.c.role).where(users.c.id == user_id)).scalar_one()
    if is_shadow_marked(version):
        strat_row = conn.execute(
            select(strategies).where(strategies.c.id == version.strategy_id)
        ).one_or_none()
        cv_row = (
            conn.execute(
                select(strategy_card_versions).where(
                    strategy_card_versions.c.id == version.card_version_id
                )
            ).one_or_none()
            if version.card_version_id is not None
            else None
        )
        inst_rows = conn.execute(
            select(strategy_instances).where(
                strategy_instances.c.user_id == user_id,
                strategy_instances.c.strategy_version_id == version.id,
                strategy_instances.c.status == "active",
            )
        ).all()
        cfg_now = get_settings()
        if not any(
            is_authorized_shadow(
                cfg_now, user_id, ir, version, strat_row, card_version=cv_row
            )
            for ir in inst_rows
        ):
            return {"id": None, "diagnostic": "version_not_runnable"}
    elif not runnable(version.lifecycle, role):
        return {"id": None, "diagnostic": "version_not_runnable"}
    declared_rules = {
        rule["id"]: rule for rule in version.config.get("spec", version.config).get("rules", [])
    }
    if not declared_rules:
        return {"id": None, "diagnostic": "version_rules_not_defined"}
    for reference in content.rule_refs:
        declared = declared_rules.get(reference.rule_id)
        if (
            declared is None
            or declared.get("role") != reference.role
            or declared.get("dimension") != reference.dimension
            or declared.get("expr") != reference.threshold
        ):
            raise AppError(ErrorCode.SIGNAL_NOT_EXPLAINABLE)
    if instance.scope == "watch_group":
        return {"id": None, "diagnostic": "scope_deferred"}
    if instance.scope == "security" and instance.security_code != content.security_code:
        return {"id": None, "diagnostic": "scope_mismatch"}
    if (instance.account_id,) not in locked_scope.keys.get(accounts, set()):
        raise AppError(ErrorCode.NOT_FOUND)
    account = conn.execute(
        select(accounts)
        .where(
            accounts.c.id == instance.account_id,
            accounts.c.user_id == user_id,
            accounts.c.archived_at.is_(None),
        )
    ).one_or_none()
    if account is None:
        raise AppError(ErrorCode.NOT_FOUND)
    snapshot = conn.execute(
        select(data_snapshots).where(
            data_snapshots.c.id == content.snapshot_id, data_snapshots.c.user_id == user_id
        )
    ).one_or_none()
    if snapshot is None or (content.snapshot_id,) not in locked_scope.keys.get(
        data_snapshots, set()
    ):
        raise AppError(ErrorCode.NOT_FOUND)
    if (
        snapshot.licence_id is not None
        and not conn.execute(
            select(user_data_licences.c.id).where(
                user_data_licences.c.id == snapshot.licence_id,
                user_data_licences.c.user_id == user_id,
            )
        ).first()
    ):
        raise AppError(ErrorCode.NOT_FOUND)
    if snapshot.created_at > content.created_at:
        raise ValueError("future_snapshot")
    day = content.created_at.astimezone(BJT).date()
    from app.api.v1.portfolio import _account

    portfolio = _account(conn, account.id, day)
    position = portfolio.positions.get(content.security_code)
    qty = position.qty if position else Decimal(0)
    sellable = position.sellable if position else Decimal(0)
    watched = bool(
        conn.execute(
            select(watchlist_items.c.id).where(
                watchlist_items.c.user_id == user_id,
                watchlist_items.c.security_code == content.security_code,
                watchlist_items.c.removed_at.is_(None),
            )
        ).first()
    )
    fields = (
        conn.execute(
            select(strategy_card_versions.c.fields).where(
                strategy_card_versions.c.id == version.card_version_id
            )
        ).scalar_one_or_none()
        if version.card_version_id
        else None
    )
    universe = normalize_universe(
        (fields or {}).get("universe", version.config.get("universe")),
        screen=(version.config or {}).get("screen", (fields or {}).get("screen")),
    )
    mount_policy = (fields or {}).get("mount_policy", version.config.get("mount_policy", "user"))
    diag = screen_membership(
        universe=universe,
        quantity=qty,
        on_watchlist=watched,
        mount_policy=str(mount_policy or "user"),
        proposed_action=content.proposed_action,
    )
    if diag is not None:
        return {"id": None, "diagnostic": diag}
    identity = f"{user_id}:{instance_id}:{actual}:{content.snapshot_id}:{content.security_code}"
    key = hashlib.sha256(identity.encode()).hexdigest()
    existing = conn.execute(
        select(signals.c.id).where(
            signals.c.user_id == user_id,
            signals.c.instance_id == instance_id,
            signals.c.cooldown_key == key,
        )
    ).scalar_one_or_none()
    if existing:
        return {"id": str(existing), "diagnostic": "snapshot_already_evaluated"}

    def persist(locked: Connection) -> dict[str, Any]:
        master = locked.execute(
            select(securities).where(securities.c.code == content.security_code)
        ).one()
        if master.type not in (universe or {}).get("security_types", []) or not board_in_universe(
            (universe or {}).get("boards"),
            master.board,
        ):
            return {"id": None, "diagnostic": "outside_universe"}
        if (fields or {}).get(
            "mount_policy", version.config.get("mount_policy")
        ) == "system_only" and content.proposed_action not in {"reduce", "sell"}:
            return {"id": None, "diagnostic": "system_exit_only"}
        segment = market_rules.segment_for(day)
        if segment is None:
            raise ValueError("market_rule_segment_missing")
        lot = lot_spec(segment, board=master.board, security_type=master.type)
        snap = locked.execute(
            live_snapshots(account.id).order_by(text("version_no DESC")).limit(1)
        ).one_or_none()
        cash = snap.cash_available if snap and snap.cash_available is not None else portfolio.cash
        trading, next_open = calendar_state(locked, content.created_at, market_rules)
        blockers = assess(
            content,
            facts,
            qty=qty,
            sellable=sellable,
            cash=cash,
            min_buy=lot.min_buy,
            min_sell=lot.min_buy,
            risk_flag=master.risk_flag,
            trading=trading,
            next_open=next_open,
        )
        for flag in content.risk_flags:
            if content.proposed_action not in flag.gated_actions:
                continue
            if (
                flag.control in {"total_exposure", "sector_concentration"}
                and content.t_leg is not None
            ):
                continue
            code = {
                "position_cap": "POSITION_CAP_REACHED",
                "total_exposure": "REGIME_MISMATCH",
                "sector_concentration": "SECTOR_EXPOSURE_EXCEEDED",
                "loss_streak_drawdown": "LOSS_STREAK_PAUSE",
            }.get(flag.control)
            if code is None:
                return {"id": None, "diagnostic": "risk_hook_mapping_not_defined"}
            details = [
                d for d in content.risk_details if d.control == flag.control and d.code == code
            ]
            blockers.append(
                {
                    "code": code,
                    "release_condition": condition(code),
                    "risk_details": [d.model_dump(mode="json") for d in details],
                }
            )
        cooling_until: list[dt.datetime | None] = []
        # The scalar subquery samples the database clock once for the admission check.
        check_at = func.greatest(
            content.created_at, select(func.clock_timestamp()).scalar_subquery()
        )
        r = user_restrictions.c
        for restriction in locked.execute(
            # 只取用到的列：CI 的 0030 模板库没有后续迁移新增的列。
            select(user_restrictions)
            .with_only_columns(user_restrictions.c.kind, user_restrictions.c.until)
            .where(
                user_restrictions.c.user_id == user_id,
                user_restrictions.c.created_at <= content.created_at,
                or_(
                    r.kind != "cooling_off",
                    and_(r.until.is_(None), r.removed_at.is_(None)),
                    func.least(r.until, r.removed_at) > check_at,
                ),
                or_(
                    user_restrictions.c.removed_at.is_(None),
                    user_restrictions.c.removed_at > content.created_at,
                ),
                or_(
                    and_(
                        user_restrictions.c.target_type == "security",
                        user_restrictions.c.target_id == content.security_code,
                    ),
                    and_(
                        user_restrictions.c.target_type == "instance",
                        user_restrictions.c.target_id == str(instance_id),
                    ),
                    and_(
                        user_restrictions.c.target_type == "strategy",
                        user_restrictions.c.target_id == str(version.strategy_id),
                    ),
                ),
            )
        ):
            if restriction.until is not None and restriction.until <= content.created_at:
                continue
            code = RESTRICTION_REASON_CODES[restriction.kind]
            if code == "COOLING_OFF":
                cooling_until.append(restriction.until)
                continue
            blockers.append(
                {"code": code, "release_condition": condition(code, at=restriction.until)}
            )
        if cooling_until:
            blockers.append({
                "code": "COOLING_OFF",
                "release_condition": condition("COOLING_OFF", at=_last_until(cooling_until)),
            })
        plans = (
            locked.execute(
                select(plan_versions.c.action)
                .select_from(
                    action_plans.join(
                        plan_versions, action_plans.c.current_version_id == plan_versions.c.id
                    )
                )
                .where(
                    action_plans.c.user_id == user_id,
                    action_plans.c.security_code == content.security_code,
                    action_plans.c.status.in_(["active", "triggered"]),
                )
            )
            .scalars()
            .all()
        )
        buy = content.proposed_action in {"buy", "add"}
        for action in plans:
            same = (action in {"buy", "add"}) == buy
            code = "SAME_DIRECTION_PLAN_EXISTS" if same else "CONFLICTS_CONFIRMED_PLAN"
            blockers.append(
                {
                    "code": code,
                    "release_condition": {
                        "kind": "event" if same else "user_action",
                        "expr": None,
                        "at": None,
                        "event": "plan.closed" if same else None,
                        "action": None if same else "modify_or_close_plan",
                        "check_on": ["plan_change"] if same else ["user_action"],
                        "human_text": "该计划进入终止状态"
                        if same
                        else "用户修改或关闭相反方向计划",
                        "machine_checkable": same,
                    },
                }
            )
        identifier = uuid.uuid5(uuid.NAMESPACE_URL, "tb74:" + identity)
        body = content.model_dump(mode="json")
        body.pop("risk_details", None)
        for name in ["data_status", "data_as_of", "gaps", "snapshot_id", "created_at"]:
            body.pop(name)
        body["confidence_level"] = body["confidence"]["level"]
        body["confidence"] = body["confidence"]["value"]
        # DataStatusBlock stays with the immutable owned input snapshot; no schema invention.
        status_block = (
            snapshot.items.get("data_status_block") if isinstance(snapshot.items, dict) else None
        )
        expected = {
            "data_status": content.data_status.value,
            "data_as_of": content.data_as_of.isoformat(),
            "gaps": [gap.model_dump(mode="json") for gap in content.gaps],
        }
        if snapshot.items.get("signal_input") != content.model_dump(
            mode="json"
        ) or snapshot.items.get("market_facts") != facts.model_dump(mode="json"):
            raise ValueError("snapshot_evaluation_or_market_facts_mismatch")
        if status_block != expected:
            raise ValueError("snapshot_data_status_block_missing_or_mismatch")
        opposites = locked.execute(
            select(signals)
            .where(
                signals.c.user_id == user_id,
                signals.c.security_code == content.security_code,
                signals.c.instance_id != instance_id,
                signals.c.state.in_(["open", "blocked", "released", "drafted"]),
                signals.c.proposed_action.in_(["reduce", "sell"] if buy else ["buy", "add"]),
            )
            .order_by(signals.c.id, signals.c.created_at)
        ).all()
        peer_keys = {(peer._mapping["id"], peer._mapping["created_at"]) for peer in opposites}
        if not peer_keys <= locked_scope.keys.get(signals, set()):
            raise ScopeUnstableError
        conflict = {
            "kind": "user_action",
            "expr": None,
            "at": None,
            "event": None,
            "action": "choose_strategy",
            "check_on": ["user_action", "tick"],
            "human_text": "用户选择采用某一方或重评后冲突消失",
            "machine_checkable": False,
        }
        if opposites:
            blockers.append({"code": "STRATEGY_CONFLICT", "release_condition": conflict})
        gaps: list[dict[str, str]] = []
        gap = cooldown_gap
        if gap is not None:
            gaps.append(gap)
        if cooldown is not None:
            blockers.append(
                {
                    "code": "SAME_TEMPLATE_COOLDOWN",
                    "release_condition": cooldown,
                }
            )
        state = "blocked" if blockers else "open"
        locked.execute(
            insert(signals).values(
                **body,
                origin_signal_event_id=origin_signal_event_id,
                id=identifier,
                user_id=user_id,
                instance_id=instance_id,
                strategy_version_id=actual,
                horizon=instance.horizon,
                snapshot_id=content.snapshot_id,
                created_at=content.created_at,
                state=state,
                state_changed_at=content.created_at,
                cooldown_key=key,
                gate_results=[
                    {
                        "gate": "gate_tradability",
                        "passed": not any(
                            b["code"]
                            in {"SUSPENDED", "ST_OR_DELISTING", "NEW_LISTING", "LIMIT_LOCKED"}
                            for b in blockers
                        ),
                    }
                ]
                + [
                    {
                        "gate": "gate_risk_" + detail["control"],
                        "passed": False,
                        "code": detail["code"],
                        "detail": detail["detail"],
                        "evidence_ids": detail["evidence_ids"],
                    }
                    for blocker in blockers
                    for detail in blocker.get("risk_details", [])
                ],
            )
        )
        locked.execute(
            insert(events).values(
                id=uuid.uuid4(),
                signal_id=identifier,
                from_state=None,
                to_state=state,
                cause="executability_check",
                detail={"signal_event_id": str(origin_signal_event_id)}
                if origin_signal_event_id
                else None,
                at=content.created_at,
            )
        )

        def conflict_evidence(peer_id: uuid.UUID) -> list[dict[str, Any]]:
            return [
                {
                    "id": "conflict-" + str(peer_id),
                    "key": "signal.conflict_signal_id",
                    "value": str(peer_id),
                    "unit": None,
                    "provider": "system",
                    "endpoint": None,
                    "epistemic_type": "fact",
                    "data_as_of": content.created_at.isoformat(),
                    "fetched_at": content.created_at.isoformat(),
                }
            ]

        this_shadow = is_shadow_marked(version)
        for peer in opposites:
            peer_ver = locked.execute(
                select(versions).where(versions.c.id == peer.strategy_version_id)
            ).one_or_none()
            if is_shadow_marked(peer_ver) != this_shadow:
                continue
            add_reason(
                locked,
                signal_id=peer.id,
                user_id=user_id,
                snapshot_id=peer.snapshot_id,
                code="STRATEGY_CONFLICT",
                release=conflict,
                at=content.created_at,
                evidence=conflict_evidence(identifier),
                salt=str(identifier),
            )
            transition(locked, peer, "blocked", "executability_check", content.created_at)
        for blocker in blockers:
            add_reason(
                locked,
                signal_id=identifier,
                user_id=user_id,
                snapshot_id=content.snapshot_id,
                code=blocker["code"],
                release=blocker["release_condition"],
                at=content.created_at,
                evidence=(
                    [item for peer in opposites for item in conflict_evidence(peer.id)]
                    if blocker["code"] == "STRATEGY_CONFLICT"
                    else content.model_dump(mode="json")["evidence"]
                ),
            )
        result: dict[str, Any] = {"id": str(identifier), "diagnostic": state}
        if gaps:
            result["gaps"] = gaps
        return result

    if (content.security_code,) not in locked_scope.keys.get(securities, set()):
        return {"id": None, "diagnostic": "unknown_security"}
    admission, result = run_with_master_guard(
        conn,
        security_code=content.security_code,
        action=Action(content.proposed_action),
        trade_date=day,
        operation=persist,
    )
    if result is not None:
        if result["id"] is not None:
            locked_scope.keys.setdefault(signals, set()).add(
                (uuid.UUID(result["id"]), content.created_at)
            )
        return result
    return {"id": None, "diagnostic": admission.diagnostic}


def post_close_for_user(
    conn: Connection,
    *,
    user_id: uuid.UUID,
    produce: Callable[[Any], list[tuple[SignalInput, MarketFacts]]],
    market_rules: MarketRulesConfig,
) -> list[dict[str, Any]]:
    """Direct owner branch. Supplied producer must be deterministic T-B72 + output assembler.

    This is not Celery/signal-rt registration and never consumes shared market events.
    Individual instances use savepoints; caller decides transaction/retry policy.
    """
    owner_lock(conn, user_id)
    type Inputs = list[tuple[SignalInput, MarketFacts]]
    type InstanceBatch = list[tuple[uuid.UUID, Inputs | Exception]]

    def discover(scope: LockScope) -> tuple[InstanceBatch, LockScope]:
        batch: InstanceBatch = []
        inputs: list[tuple[uuid.UUID, SignalInput]] = []
        active = conn.execute(
            select(instances)
            .where(instances.c.user_id == user_id, instances.c.status == "active")
            .order_by(instances.c.id)
        )
        for instance in active:
            scope.bindings.append(tuple(instance))
            try:
                rows = produce(instance)
            except ScopeUnstableError:
                raise
            except (AppError, ValueError, NoResultFound, MultipleResultsFound) as exc:
                batch.append((instance.id, exc))
                scope.bindings.append((type(exc), str(exc)))
                continue
            batch.append((instance.id, rows))
            scope.bindings.append(rows)
            inputs.extend((instance.id, content) for content, _ in rows)
        candidate_inputs_scope(conn, scope, user_id, inputs)
        return batch, scope

    batch, locked_scope = verified(conn, discover)
    result = []
    for instance_id, values in batch:
        try:
            if isinstance(values, Exception):
                raise values
            with conn.begin_nested():
                writes = [
                    write_candidate(
                        conn,
                        user_id=user_id,
                        instance_id=instance_id,
                        content=content,
                        facts=facts,
                        market_rules=market_rules,
                        locked_scope=locked_scope,
                    )
                    for content, facts in values
                ]
            result.extend(writes)
        except ScopeUnstableError:
            raise
        except (AppError, ValueError, SQLAlchemyError) as error:
            if isinstance(error, DBAPIError) and getattr(error.orig, "sqlstate", None) in {
                "40P01",
                "55P03",
                "40001",
                "57014",
            }:
                raise
            result.append(
                {
                    "id": None,
                    "instance_id": str(instance_id),
                    "diagnostic": "instance_failed",
                    "error_type": type(error).__name__,
                }
            )
    return result
