"""Append transitions to existing risk_events; GET never creates or clears events."""

from __future__ import annotations

import datetime as dt
import json
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import groupby
from operator import itemgetter
from typing import Any

from sqlalchemy import (
    Connection,
    DateTime,
    Select,
    Uuid,
    cast,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.common.errors import AppError, ErrorCode
from app.config_files import RiskControlsConfig
from app.db.tables.realtime import suggestions
from app.db.tables.signals import user_restrictions
from app.db.tables.strategy import risk_events
from app.db.tables.users import users
from app.marketdata.trading_days import trading_day_expiry
from app.schemas.enums import RiskControl
from app.signals.locks import LockScope, owner_lock, verified

SCHEMA = "p2n02-risk-event-v1"
STOP_LOSS_FLAG = "RC1触发：stop_loss"
STOP_LOSS_TIME = "rc1.event_at:stop_loss"
logger = logging.getLogger(__name__)


def configured_cooling_off_days(config: RiskControlsConfig) -> int | None:
    # 编排者暂定：沿用文件开关与天数。
    cooling = config.executability.cooling_off_after_stop
    return cooling.days if cooling.enabled else None


def _parse_stop_loss_time(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        point = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return point if point.tzinfo is not None else None


def _db_now(conn: Connection) -> dt.datetime:
    return conn.execute(select(func.clock_timestamp(type_=DateTime(timezone=True)))).scalar_one()


def _earliest_stop_loss_time(
    evidence_rows: Iterable[tuple[object, dt.datetime | None]], at: dt.datetime
) -> dt.datetime | None:
    return min(
        (
            timestamp
            for evidence, evaluated_at in evidence_rows
            if evaluated_at is not None and isinstance(evidence, list)
            for item in evidence
            if isinstance(item, dict) and item.get("key") == STOP_LOSS_TIME
            if (timestamp := _parse_stop_loss_time(item.get("value"))) is not None
            and timestamp <= min(at, evaluated_at)
        ),
        default=None,
    )


@dataclass
class Projection:
    id: uuid.UUID
    owner: uuid.UUID
    code: str
    created_at: dt.datetime
    detail: dict[str, Any]
    bind_payload: bool


def lock_risk(conn: Connection, owner: uuid.UUID) -> None:
    owner_lock(conn, owner)
    risk_advisory(conn, owner)


def risk_advisory(conn: Connection, owner: uuid.UUID) -> None:
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": "risk-events:" + str(owner)},
    )


def append_projections(
    conn: Connection, pending: list[Projection], suggestion_id: uuid.UUID | None
) -> None:
    for projection in pending:
        payload = projection.detail["payload"]
        if projection.bind_payload:
            payload = {**payload, "suggestion_id": str(suggestion_id) if suggestion_id else None}
        conn.execute(
            insert(risk_events).values(
                id=projection.id,
                user_id=projection.owner,
                subject="security",
                security_code=projection.code,
                control=payload["control"],
                level=payload["level"],
                created_at=projection.created_at,
                suggestion_id=suggestion_id,
                detail={**projection.detail, "payload": payload},
            )
        )


def _stop_loss_projections(
    owner: uuid.UUID, event_key: str, pending: list[Projection]
) -> Select[Any]:
    stored = select(risk_events.c.detail).where(
        risk_events.c.user_id == owner,
        risk_events.c.control == "stop_take",
        risk_events.c.detail["schema"].astext == SCHEMA,
        risk_events.c.detail["event_key"].astext == event_key,
    )
    extra = [
        select(literal(row.detail, type_=JSONB).label("detail"))
        for row in pending
        if row.detail["event_key"] == event_key and row.owner == owner
    ]
    source = (union_all(stored, *extra) if extra else stored).subquery()
    payload = source.c.detail["payload"]
    evaluated_at = cast(source.c.detail["evaluated_at"].astext, DateTime(timezone=True))
    return select(
        payload["id"].astext.label("episode"),
        payload["evidence"].label("evidence"),
        evaluated_at.label("evaluated_at"),
        cast(payload["triggered_at"].astext, DateTime(timezone=True)).label("triggered_at"),
    ).where(
        # 解除投影复制旧止损证据，不能用解除时刻重新判断其有效性。
        payload["status"].astext == "active",
        func.strpos(func.concat("；", payload["message"].astext, "；"), f"；{STOP_LOSS_FLAG}；")
        > 0,
    )


@dataclass
class PreparedRisk:
    projections: list[Projection] = field(default_factory=list)
    cooling: dict[tuple[uuid.UUID, str], tuple[str, int, dt.datetime, dt.datetime | None]] = field(
        default_factory=dict
    )

    def apply_cooling(self, conn: Connection) -> None:
        for (owner, episode), (code, days, at, point) in self.cooling.items():
            _record_stop_loss_cooling(
                conn, owner=owner, code=code, event_id=episode, days=days, at=at, point=point
            )


def _retry_stop_loss_cooling(
    conn: Connection,
    *,
    owner: uuid.UUID,
    code: str,
    event_key: str,
    days: int,
    at: dt.datetime,
    pending: list[Projection],
    scope: LockScope,
    prepared: PreparedRisk,
    current_id: str | None = None,
) -> None:
    history = _stop_loss_projections(owner, event_key, pending).subquery()
    episode = history.c.episode
    restrictions = user_restrictions.c
    # 编排者暂定：软删保留同一剧集的占位。
    occupied = (
        select(restrictions.id)
        .where(
            restrictions.user_id == owner,
            restrictions.source_risk_event_id == cast(episode, Uuid),
        )
        .exists()
    )
    query = select(episode, history.c.evidence, history.c.evaluated_at)
    # 窗口只限制其他历史剧集；本次止损可能沿用很早就打开的剧集。
    window_days = max(days, 0) * 3 + 14
    if window_days < at.toordinal():
        since = at - dt.timedelta(days=window_days)
        recent = history.c.triggered_at >= since
        query = query.where(recent if current_id is None else or_(episode == current_id, recent))
    scope.include(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            restrictions.user_id == owner,
            restrictions.source_risk_event_id.in_(query.with_only_columns(cast(episode, Uuid))),
        ),
    )
    rows = conn.execute(query.where(~occupied).order_by(episode))
    for event_id, projections in groupby(rows, key=itemgetter(0)):
        evidence_rows = ((evidence, evaluated_at) for _, evidence, evaluated_at in projections)
        point = _earliest_stop_loss_time(evidence_rows, at)
        key = (owner, event_id)
        if key not in prepared.cooling or prepared.cooling[key][3] is None:
            prepared.cooling[key] = (code, days, at, point)


def _adds_stop_loss_time(
    conn: Connection,
    owner: uuid.UUID,
    event_key: str,
    prior: dict[str, Any],
    prior_at: dt.datetime,
    pending: list[Projection],
    used: list[dict[str, Any]],
    at: dt.datetime,
) -> bool:
    if (
        _earliest_stop_loss_time([(prior["evidence"], prior_at)], at) is not None
        or _earliest_stop_loss_time([(used, at)], at) is None
    ):
        return False
    # 最新投影缺少时点时，更早的同剧集投影仍可能已保存有效证据。
    source = _stop_loss_projections(owner, event_key, pending).subquery()
    history = select(source.c.evidence, source.c.evaluated_at).where(
        source.c.episode == prior["id"]
    )
    evidence_rows = ((evidence, evaluated_at) for evidence, evaluated_at in conn.execute(history))
    return _earliest_stop_loss_time(evidence_rows, at) is None


def _record_stop_loss_cooling(
    conn: Connection,
    *,
    owner: uuid.UUID,
    code: str,
    event_id: str,
    days: int,
    at: dt.datetime,
    point: dt.datetime | None,
) -> None:
    # 编排者暂定：证据缺口仅记录 warning，同一剧集可重试。
    if point is None:
        logger.warning("RS-03 no_source risk_event_id=%s issue=stop_loss_event_at", event_id)
        return
    # 编排者暂定：止损日之后的第 N 个开市日收盘到期。
    expiry = trading_day_expiry(conn, point, days, include_start=False)
    if expiry is None:
        issue = "trading_calendar" if days > 0 else "cooling_off_days"
        logger.warning("RS-03 no_source risk_event_id=%s issue=%s", event_id, issue)
        return
    if expiry <= max(at, _db_now(conn)):
        return

    restrictions = user_restrictions.c
    conn.execute(
        pg_insert(user_restrictions)
        .values(
            id=uuid.uuid4(),
            user_id=owner,
            kind="cooling_off",
            target_type="security",
            target_id=code,
            until=expiry,
            reason=f"止损事件{event_id}",
            source_risk_event_id=uuid.UUID(event_id),
            created_at=at,
        )
        .on_conflict_do_nothing(
            index_elements=[restrictions.user_id, restrictions.source_risk_event_id],
            index_where=restrictions.source_risk_event_id.is_not(None),
        )
    )


def record(
    conn: Connection,
    *,
    owner: uuid.UUID,
    account_id: uuid.UUID | None,
    instance_id: uuid.UUID,
    code: str,
    name: str,
    controls: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    at: dt.datetime,
    suggestion_id: uuid.UUID | None = None,
    cooling_off_days: int | None = None,
) -> None:
    lock_risk(conn, owner)
    nonce = uuid.uuid4()

    def discover(scope: LockScope) -> tuple[PreparedRisk, bool]:
        prepared = PreparedRisk()
        plan_risk(
            conn,
            scope,
            prepared,
            nonce=nonce,
            owner=owner,
            account_id=account_id,
            instance_id=instance_id,
            code=code,
            name=name,
            controls=controls,
            evidence=evidence,
            at=at,
            cooling_off_days=cooling_off_days,
        )
        if suggestion_id is not None:
            scope.include(
                conn,
                suggestions,
                select(suggestions).where(
                    suggestions.c.id == suggestion_id, suggestions.c.user_id == owner
                ),
            )
        return prepared, suggestion_id is None or bool(scope.keys.get(suggestions))

    prepared, owned_suggestion = verified(conn, discover)
    if prepared.projections and not owned_suggestion:
        raise AppError(ErrorCode.NOT_FOUND)
    prepared.apply_cooling(conn)
    append_projections(conn, prepared.projections, suggestion_id)


def prepare(
    conn: Connection,
    pending: list[Projection],
    *,
    owner: uuid.UUID,
    account_id: uuid.UUID | None,
    instance_id: uuid.UUID,
    code: str,
    name: str,
    controls: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    at: dt.datetime,
    cooling_off_days: int | None = None,
    evaluated_at: dt.datetime | None = None,
) -> None:
    lock_risk(conn, owner)
    nonce = uuid.uuid4()

    def discover(scope: LockScope) -> PreparedRisk:
        prepared = PreparedRisk(list(pending))
        plan_risk(
            conn,
            scope,
            prepared,
            nonce=nonce,
            owner=owner,
            account_id=account_id,
            instance_id=instance_id,
            code=code,
            name=name,
            controls=controls,
            evidence=evidence,
            at=at,
            cooling_off_days=cooling_off_days,
            evaluated_at=evaluated_at,
        )
        return prepared

    prepared = verified(conn, discover)
    prepared.apply_cooling(conn)
    pending[:] = prepared.projections


def plan_risk(
    conn: Connection,
    scope: LockScope,
    prepared: PreparedRisk,
    *,
    nonce: uuid.UUID,
    owner: uuid.UUID,
    account_id: uuid.UUID | None,
    instance_id: uuid.UUID,
    code: str,
    name: str,
    controls: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    at: dt.datetime,
    cooling_off_days: int | None = None,
    evaluated_at: dt.datetime | None = None,
) -> None:
    """Business transaction only. Unknown inputs never clear a prior known violation.

    One append-only episode has active/cleared projections, the existing public
    RiskEvent states. Repeating identical facts adds no event, even on a new day.
    """
    evaluated_at = evaluated_at or at
    pending = prepared.projections
    scope.include(conn, users, select(users).where(users.c.id == owner))
    for control in controls:
        key = ":".join([str(owner), str(account_id), str(instance_id), code, control["control"]])
        last_pending = next(
            (row for row in reversed(pending) if row.detail["event_key"] == key), None
        )
        previous = (
            last_pending
            or conn.execute(
                select(risk_events)
                .where(
                    risk_events.c.user_id == owner,
                    risk_events.c.detail["schema"].astext == SCHEMA,
                    risk_events.c.detail["event_key"].astext == key,
                )
                .order_by(risk_events.c.created_at.desc(), risk_events.c.id.desc())
                .limit(1)
            ).first()
        )
        scope.bindings.append(previous.detail if previous else None)
        prior = previous.detail["payload"] if previous is not None else None
        prior_at = (
            dt.datetime.fromisoformat(previous.detail["evaluated_at"]) if previous else evaluated_at
        )
        if prior_at > evaluated_at:
            continue
        stored_at = max(at, previous.created_at + dt.timedelta(microseconds=1)) if previous else at
        # RC1 disabled warning remains active, but never has gated actions.
        flags = control["flags"]
        cooling_days = (
            cooling_off_days
            if cooling_off_days is not None
            and control["control"] == "stop_take"
            and any(f["message"] == STOP_LOSS_FLAG for f in flags)
            else None
        )
        # 当前有止损时等本次证据就绪；其余评估在早退前补查历史剧集。
        if (
            prior is not None
            and control["control"] == "stop_take"
            and cooling_off_days is not None
            and cooling_days is None
        ):
            _retry_stop_loss_cooling(
                conn,
                owner=owner,
                code=code,
                event_key=key,
                pending=pending,
                scope=scope,
                prepared=prepared,
                days=cooling_off_days,
                at=at,
            )
        if not flags:
            if (
                control["state"] not in {"ok", "disabled"}
                or prior is None
                or prior["status"] == "cleared"
            ):
                continue
            payload = {**prior, "status": "cleared", "cleared_at": evaluated_at.isoformat()}
            if control["control"] == "stop_take":
                checked = [e for e in evidence if e["key"] in {"rc1.price_check", "rc1.time_check"}]
                if not checked:
                    continue
                checked += [e for e in evidence if e["key"].startswith("rc1.price_basis:")]
                combined = {e["id"]: e for e in [*prior["evidence"], *checked]}
                payload.update(evidence=list(combined.values()), evidence_ids=sorted(combined))
        else:
            ids = sorted({i for f in flags for i in f["evidence_ids"]})
            used = [e for e in evidence if e["id"] in ids]
            if set(ids) != {e["id"] for e in used}:
                raise ValueError("risk_event_evidence_unresolved")
            caps = [f["quantity_cap"] for f in flags if f["quantity_cap"] is not None]
            from decimal import Decimal

            cap = str(min(Decimal(str(v)) for v in caps)) if caps else None
            payload = {
                "control": control["control"],
                "level": max(
                    (f["level"] for f in flags),
                    key=lambda v: {"info": 0, "warning": 1, "critical": 2}[v],
                ),
                "message": "；".join(dict.fromkeys(f["message"] for f in flags)),
                "gated_actions": sorted({v for f in flags for v in f["gated_actions"]}),
                "quantity_cap": cap,
                "evidence_ids": ids,
                "security_code": code,
                "name": name,
                "status": "active",
                "cleared_at": None,
                "suggestion_id": None,
                "evidence": used,
            }
            # Evidence timestamps/context changing without flag meaning changing
            # do not open duplicate episodes or append daily duplicates.
            semantic = ["control", "level", "message", "gated_actions", "quantity_cap"]
            if (
                prior is not None
                and prior["status"] == "active"
                and all(prior[k] == payload[k] for k in semantic)
                and (
                    cooling_days is None
                    or not _adds_stop_loss_time(
                        conn, owner, key, prior, prior_at, pending, used, evaluated_at
                    )
                )
            ):
                if cooling_days is not None:
                    _retry_stop_loss_cooling(
                        conn,
                        owner=owner,
                        code=code,
                        event_key=key,
                        pending=pending,
                        scope=scope,
                        prepared=prepared,
                        current_id=prior["id"],
                        days=cooling_days,
                        at=at,
                    )
                continue
            if prior is not None and prior["status"] == "active":
                payload.update(id=prior["id"], triggered_at=prior["triggered_at"])
            else:
                times: list[dt.datetime] = []
                for e in used:
                    if not e["key"].startswith("rc1.event_at:"):
                        continue
                    # 冷静期会单独记录时点缺口，风险事件保留原始证据。
                    event_time = (
                        _parse_stop_loss_time(e.get("value"))
                        if cooling_days is not None and e["key"] == STOP_LOSS_TIME
                        else dt.datetime.fromisoformat(str(e["value"]))
                    )
                    if event_time is not None:
                        times.append(event_time)
                point = min(times) if times else evaluated_at
                if point.tzinfo is None or point > evaluated_at:
                    raise ValueError("risk_event_time_invalid")
                payload.update(
                    id=str(uuid.uuid5(nonce, f"{key}:{len(pending)}")),
                    triggered_at=point.isoformat(),
                )
        pending.append(
            Projection(
                uuid.uuid5(nonce, f"projection:{key}:{len(pending)}"),
                owner,
                code,
                stored_at,
                {
                    "schema": SCHEMA,
                    "event_key": key,
                    "payload": payload,
                    "evaluated_at": evaluated_at.isoformat(),
                },
                bool(flags) or (last_pending is not None and last_pending.bind_payload),
            )
        )
        if cooling_days is not None:
            _retry_stop_loss_cooling(
                conn,
                owner=owner,
                code=code,
                event_key=key,
                pending=pending,
                scope=scope,
                prepared=prepared,
                current_id=payload["id"],
                days=cooling_days,
                at=at,
            )


def listing(
    conn: Connection,
    owner: uuid.UUID,
    status: str | None,
    control: RiskControl | None,
    code: str | None,
    since: dt.datetime | None,
) -> tuple[Any, Any, Any, str]:
    # DISTINCT by episode id (not subject), so cleared historical episodes remain
    # visible when a later episode of the same subject is opened.
    root = risk_events.c.detail["payload"]["id"].astext
    latest = (
        select(risk_events.c.detail["payload"].label("payload"))
        .where(
            risk_events.c.user_id == owner,
            risk_events.c.detail["schema"].astext == SCHEMA,
        )
        .distinct(root)
        .order_by(root, risk_events.c.created_at.desc(), risk_events.c.id.desc())
        .subquery()
    )
    table = select(
        latest.c.payload,
        cast(latest.c.payload["id"].astext, Uuid).label("id"),
        cast(latest.c.payload["triggered_at"].astext, DateTime(timezone=True)).label(
            "triggered_at"
        ),
    ).subquery()
    query = select(table)
    for key, value in [("status", status), ("control", control), ("security_code", code)]:
        if value is not None:
            query = query.where(table.c.payload[key].astext == value)
    if since is not None:
        query = query.where(table.c.triggered_at >= since)
    scope = json.dumps(
        ["risk-events", str(owner), status, control, code, since.isoformat() if since else None]
    )
    return query, table, table.c.triggered_at, scope
