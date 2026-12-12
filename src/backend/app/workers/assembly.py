"""Trusted daily P1 producer. Uses only frozen cached inputs and the existing DSL/archivers."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Connection, Row, insert, select

from app.config import Settings, get_settings
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import signal_events
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import candidate_signals
from app.marketdata.daily_snapshot import DailySource
from app.risk import events
from app.risk.evaluation import assessed
from app.risk.evaluation import inputs as risk_inputs
from app.risk.events import configured_cooling_off_days
from app.schemas.enums import Action, Dimension, GapReason, Horizon
from app.signals.locks import LockScope, verified
from app.signals.models import Gap, MarketFacts, SignalInput, Stops
from app.signals.service import (
    add_same_template_gap,
    attach_cooling_to_candidates,
    cooling_scope,
    same_template_cooldown,
    write_candidate,
)
from app.signals.service import snapshot_items as signal_items
from app.strategy.cards.dsl import Interpreter, parse
from app.suggestions.confidence import components, numeric
from app.suggestions.models import Conclusion, SuggestionInput
from app.suggestions.risk import apply_risk, effective_config
from app.suggestions.service import archive_locked, archive_scope, verified_carried
from app.suggestions.service import snapshot_items as suggestion_items


def canonical(value: Any) -> str:  # noqa: ANN401
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def persist(
    conn: Connection,
    owner: uuid.UUID,
    identifier: uuid.UUID,
    items: dict[str, Any],
    at: dt.datetime,
) -> None:
    prior = conn.execute(select(data_snapshots).where(data_snapshots.c.id == identifier)).first()
    encoded = json.loads(canonical(items))
    if prior:
        if prior.user_id != owner or prior.items != encoded:
            raise ValueError("engine_snapshot_identity_conflict")
        return
    conn.execute(
        insert(data_snapshots).values(
            id=identifier,
            user_id=owner,
            purpose="signal",
            hash=hashlib.sha256(canonical(items).encode()).hexdigest(),
            items=encoded,
            created_at=at,
        )
    )


@dataclass
class PreparedConclusion:
    row: Conclusion
    items: dict[str, Any]
    facts: MarketFacts
    cooldown_days: int
    origin_event: uuid.UUID | None

    def write(
        self, conn: Connection, owner: uuid.UUID, settings: Settings, locked_scope: LockScope
    ) -> None:
        row = self.row
        persist(conn, owner, row.signal.snapshot_id, self.items, row.signal.created_at)
        locked_scope.keys.setdefault(data_snapshots, set()).add((row.signal.snapshot_id,))
        candidate = write_candidate(
            conn,
            user_id=owner,
            instance_id=row.instance_id,
            content=row.signal,
            facts=self.facts,
            market_rules=settings.business.market_rules,
            same_template_cooldown_days=self.cooldown_days,
            origin_signal_event_id=self.origin_event,
            locked_scope=locked_scope,
        )
        expected = str(row.candidate_signal_id) if row.candidate_signal_id else None
        if candidate["id"] != expected:
            raise ValueError("candidate_not_archivable:" + candidate["diagnostic"])


def prepare_conclusion(
    conn: Connection,
    *,
    owner: uuid.UUID,
    instance: Row[Any],
    version: Row[Any],
    strategy: Row[Any],
    result: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    source: Row[Any] | DailySource,
    policy: Row[Any],
    settings: Settings,
    predecessors: set[tuple[uuid.UUID, str]] | None = None,
    origin_signal_event_id: uuid.UUID | None = None,
) -> PreparedConclusion:
    spec = version.config.get("spec", version.config)
    refs = result["rule_refs"]
    rules = {r["id"]: r for r in spec["rules"]}
    exit_only = all(r["role"] in {"weakening", "exit", "counter", "invalidation"} for r in refs)
    params = {key: value["default"] for key, value in spec["params_schema"].items()}
    params.update(instance.param_overrides or {})
    frame, at = result["frame"], result["as_of"]
    views = []

    def score(rows: list[dict[str, Any]]) -> int | None:
        positive = [
            r
            for r in rows
            if r["role"] in {"entry", "filter", "hold"}
            and Decimal(str(rules[r["rule_id"]].get("weight", 1))) > 0
        ]
        if not positive or any(r["passed"] is None for r in positive):
            return None
        weights = [Decimal(str(rules[r["rule_id"]].get("weight", 1))) for r in positive]
        value = sum((w for r, w in zip(positive, weights, strict=True) if r["passed"]), Decimal(0))
        return int((100 * value / sum(weights)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    for dimension in Dimension:
        rows = [r for r in refs if r["dimension"] == dimension]
        number = None if exit_only else score(rows)
        exits = [r for r in rows if r["role"] in {"weakening", "exit"}]
        if exit_only:
            view = (
                "bearish"
                if any(r["passed"] is True for r in exits)
                else "neutral"
                if exits and all(r["passed"] is not None for r in exits)
                else "unknown"
            )
        elif number is None:
            view = "unknown"
        else:
            limits = spec["dimension_view_thresholds"]
            view = (
                "bullish"
                if Decimal(number) / 100 >= Decimal(str(limits["bullish"]))
                else (
                    "bearish"
                    if Decimal(number) / 100 <= Decimal(str(limits["bearish"]))
                    else "neutral"
                )
            )
        views.append({"dimension": dimension, "view": view, "score": number, "rules": rows})
    confidence = components(
        refs=refs, views=views, rules=spec["rules"], frame=frame, params=params, registry=registry
    )
    stops: dict[str, Any] = {
        "stop_loss": None,
        "take_profit": None,
        "time_stop_days": spec.get("stops", {}).get("time_stop_days"),
    }
    stop_trace = {}
    missing = list(result["gaps"])
    for key in ["stop_loss", "take_profit"]:
        expr = spec.get("stops", {}).get(key)
        if expr is None:
            continue
        evaluator = Interpreter(frame["features"], frame["series"], frame["context"], params)
        node, _, _ = parse(expr, set(registry), set(params), "exit", "daily_close")
        stops[key] = numeric(evaluator.value(node))
        stop_trace[key] = {
            "expr": expr,
            "value": stops[key],
            "inputs": evaluator.inputs,
            "computed": evaluator.computed,
        }
        if stops[key] is None:
            missing.append("stops." + key)

    def texts(role: str) -> list[dict[str, Any]]:
        return [
            {
                "text": r["rule_id"]
                + (
                    "：满足"
                    if r["passed"] is True
                    else "：不满足"
                    if r["passed"] is False
                    else "：数据不足"
                ),
                "expr": rules[r["rule_id"]]["expr"],
                "evidence_ids": r["evidence_ids"],
            }
            for r in refs
            if r["role"] == role
        ]

    if not refs or not result["evidence"] or not texts("counter") or not texts("invalidation"):
        raise ValueError("p1_rule_evidence_counter_invalidation_missing")
    days = spec.get("valid_until", {}).get("trading_days")
    expiry = None
    if isinstance(days, int) and days > 0:
        future = (
            conn.execute(
                select(trading_calendar.c.date)
                .where(trading_calendar.c.date > at.date(), trading_calendar.c.is_open.is_(True))
                .order_by(trading_calendar.c.date)
                .limit(days)
            )
            .scalars()
            .all()
        )
        if len(future) == days:
            expiry = dt.datetime.combine(future[-1], dt.time(15), at.tzinfo)
    if expiry is None:
        missing.append("valid_until")
    gaps = [
        Gap(key=k, reason=GapReason.NO_SOURCE, message="未提供可验证输入，不作默认推断。")
        for k in sorted(set(missing))
    ]
    raw = {
        "security_code": result["security_code"],
        "proposed_action": result["action"],
        "t_leg": None,
        "score": None if exit_only else score(refs),
        "confidence": {k: confidence[k] for k in ["level", "value"]},
        "stops": stops,
        "rule_refs": refs,
        "evidence": result["evidence"],
        "counter_evidence": texts("counter"),
        "invalidation": texts("invalidation"),
        "model_refs": [],
        "risk_flags": [],
        "valid_until": expiry,
        "snapshot_id": uuid.UUID(int=0),
        "feature_set_version": result["feature_set_version"],
        "created_at": at,
        "data_status": "partial" if gaps else "fresh",
        "data_as_of": frame["data_as_of"] or at,
        "gaps": gaps,
    }
    signal = SignalInput.model_validate(raw)
    owned_risk = risk_inputs(
        conn,
        owner,
        result["security_code"],
        instance.account_id,
        settings,
        at,
        feature_set_version=result["feature_set_version"],
    )
    from app.risk.rc1 import load as load_rc1

    owned_risk.rc1 = load_rc1(
        conn,
        owner,
        owned_risk.account_id,
        result["security_code"],
        settings,
        at,
        stops_at=at,
        position_known=owned_risk.position_known,
    )
    risk_config = effective_config(conn, owner, settings.business.risk_controls)
    risk, risk_controls = assessed(
        risk_config,
        owned_risk,
        action=Action(result["action"]),
        horizon=Horizon(instance.horizon),
        stops=Stops.model_validate(stops),
        at=at,
    )
    signal = apply_risk(
        signal,
        risk,
        gaps=[
            Gap(key=k, reason=GapReason.NO_SOURCE, message="风控事实尚无证据。") for k in risk.gaps
        ],
    )
    _, cooldown_gap = same_template_cooldown(
        conn,
        user_id=owner,
        security_code=signal.security_code,
        strategy_version_id=instance.derived_strategy_version_id or instance.strategy_version_id,
        created_at=signal.created_at,
        cooldown_days=risk_config.executability.same_template_cooldown_days,
    )
    predecessor_key = (version.id, signal.security_code)
    if predecessors and predecessor_key in predecessors:
        # All members of a batch share as_of. A preceding planned candidate is the newest.
        from app.signals.service import same_template_expiry

        if (
            same_template_expiry(
                conn, signal.created_at, risk_config.executability.same_template_cooldown_days
            )
            is None
        ):
            cooldown_gap = {
                "key": "same_template_cooldown",
                "reason": GapReason.NO_SOURCE.value,
                "message": "同模板冷却交易日历缺失或覆盖不足",
            }
        else:
            cooldown_gap = None
    signal = add_same_template_gap(signal, cooldown_gap)
    signature = {
        "signal": signal.model_dump(mode="json"),
        "source_id": str(source.id),
        "version_id": str(version.id),
        "instance_id": str(instance.id),
        "policy_id": str(policy.id),
        "components": confidence["components"],
        "risk_account_id": str(owned_risk.account_id) if owned_risk.account_id else None,
        "risk_control_evaluation": risk_controls,
    }
    identifier = uuid.uuid5(uuid.NAMESPACE_URL, canonical(signature))
    signal = signal.model_copy(update={"snapshot_id": identifier})
    features = frame["features"]
    price = frame.get("market_price", frame.get("raw_close"))
    facts = MarketFacts(
        price=price,
        is_suspended=features.get("f.is_suspended"),
        list_days=features.get("f.list_days"),
        limit_locked_up=features.get("f.limit_locked_up"),
        limit_locked_down=features.get("f.limit_locked_down"),
    )
    items = signal_items(signal, facts) | {
        "engine_policy_version_no": policy.version_no,
        "content_sha256": policy.config["content_sha256"],
        "source_snapshot_id": str(source.id),
        "source_hash": source.hash,
        "stop_evaluations": stop_trace,
        "risk_account_id": str(owned_risk.account_id) if owned_risk.account_id else None,
        "risk_control_evaluation": risk_controls,
        "confidence_components": confidence["components"],
    }
    candidate_id = None
    if signal.proposed_action not in {"hold", "wait"}:
        identity = f"{owner}:{instance.id}:{version.id}:{identifier}:{signal.security_code}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        candidate_id = conn.scalar(
            select(candidate_signals.c.id).where(
                candidate_signals.c.user_id == owner,
                candidate_signals.c.instance_id == instance.id,
                candidate_signals.c.cooldown_key == key,
            )
        )
        if candidate_id is None:
            candidate_id = uuid.uuid5(uuid.NAMESPACE_URL, "tb74:" + identity)
        if predecessors is not None:
            predecessors.add(predecessor_key)
    row = Conclusion.model_validate(
        {
            "strategy_version_id": version.id,
            "strategy_key": strategy.key,
            "strategy_name": strategy.name,
            "version_no": version.version_no,
            "instance_id": instance.id,
            "horizon": instance.horizon,
            "lifecycle": version.lifecycle,
            "state": result["state"],
            "signal": signal,
            "candidate_signal_id": candidate_id,
            "priority_weight": "1",
            "priority_downweighted": False,
            "dimension_views": views,
            "confidence_components": confidence["components"],
            "reasons": [t for role in ["entry", "hold", "weakening", "exit"] for t in texts(role)],
        }
    )
    return PreparedConclusion(
        row,
        items,
        facts,
        risk_config.executability.same_template_cooldown_days,
        origin_signal_event_id,
    )


def conclusion(
    conn: Connection,
    *,
    owner: uuid.UUID,
    instance: Row[Any],
    version: Row[Any],
    strategy: Row[Any],
    result: dict[str, Any],
    registry: dict[str, dict[str, Any]],
    source: Row[Any],
    policy: Row[Any],
    settings: Settings,
    origin_signal_event_id: uuid.UUID | None = None,
) -> Conclusion:
    from app.signals.locks import owner_lock
    from app.signals.service import candidate_inputs_scope

    owner_lock(conn, owner)

    def discover(scope: LockScope) -> tuple[PreparedConclusion, LockScope]:
        prepared = prepare_conclusion(
            conn,
            owner=owner,
            instance=instance,
            version=version,
            strategy=strategy,
            result=result,
            registry=registry,
            source=source,
            policy=policy,
            settings=settings,
            origin_signal_event_id=origin_signal_event_id,
        )
        if origin_signal_event_id is not None:
            scope.include(
                conn,
                signal_events,
                select(signal_events).where(signal_events.c.id == origin_signal_event_id),
            )
        candidate_inputs_scope(conn, scope, owner, [(instance.id, prepared.row.signal)])
        scope.bindings.append(prepared)
        return prepared, scope

    prepared, locked_scope = verified(conn, discover)
    prepared.write(conn, owner, settings, locked_scope)
    return prepared.row


@dataclass
class PreparedArchive:
    content: SuggestionInput
    risk: events.PreparedRisk
    fresh_ids: set[uuid.UUID]
    scope: LockScope


def prepare_archive(
    conn: Connection,
    scope: LockScope,
    owner: uuid.UUID,
    code: str,
    rows: list[Conclusion],
    policy: Row[Any],
    *,
    nonce: uuid.UUID,
    snapshots: dict[uuid.UUID, dict[str, Any]] | None = None,
    settings: Settings | None = None,
    carry_from_snapshot_id: uuid.UUID | None = None,
) -> PreparedArchive:
    if not rows:
        raise ValueError("empty_archive_conclusions")
    at = max(r.signal.created_at for r in rows)
    raw = {
        "engine_policy_id": policy.id,
        "security_code": code,
        "snapshot_id": uuid.UUID(int=0),
        "feature_set_version": rows[0].signal.feature_set_version,
        "conclusions": rows,
        "data_status": "partial" if any(r.signal.gaps for r in rows) else "fresh",
        "data_as_of": max(r.signal.data_as_of for r in rows),
        "gaps": [g for r in rows for g in r.signal.gaps],
        "suitable": [],
        "user_overridden": False,
        "created_at": at,
    }
    content = SuggestionInput.model_validate(raw)
    identity: Any = content.model_dump(mode="json")
    if carry_from_snapshot_id is not None:
        identity = {"input": identity, "carried_from_snapshot_id": str(carry_from_snapshot_id)}
    identifier = uuid.uuid5(uuid.NAMESPACE_URL, canonical(identity))
    content = content.model_copy(update={"snapshot_id": identifier})
    archive_scope(conn, scope, owner, content)
    carried = verified_carried(conn, owner, code, carry_from_snapshot_id, at)
    fresh = [r for r in rows if carried.get(r.instance_id) != r.model_dump(mode="json")]
    ids = {r.candidate_signal_id for r in fresh if r.candidate_signal_id is not None}
    cooling_scope(conn, scope, owner, ids)
    scope.reason_snapshots(conn, owner, ids)
    scope.candidates(conn, owner, ids, drafts=ids)
    prepared = events.PreparedRisk()
    config = None
    name = conn.scalar(select(securities.c.name).where(securities.c.code == code))
    from app.strategy.runtime import shadow_access

    for row in fresh:
        if shadow_access(conn, owner, row.instance_id, row.strategy_version_id)[0]:
            continue
        sid = row.signal.snapshot_id
        cached = (snapshots or {}).get(sid)
        if cached is None:
            cached = conn.scalar(
                select(data_snapshots.c["items"]).where(
                    data_snapshots.c.id == sid, data_snapshots.c.user_id == owner
                )
            )
        if not cached or not cached.get("risk_control_evaluation"):
            continue
        if config is None:
            config = effective_config(
                conn, owner, (settings or get_settings()).business.risk_controls
            )
        account = cached.get("risk_account_id")
        events.plan_risk(
            conn,
            scope,
            prepared,
            nonce=nonce,
            owner=owner,
            account_id=uuid.UUID(account) if account else None,
            instance_id=row.instance_id,
            code=code,
            name=name or code,
            controls=cached["risk_control_evaluation"],
            evidence=[e.model_dump(mode="json") for e in row.signal.evidence],
            at=at,
            evaluated_at=row.signal.created_at,
            cooling_off_days=configured_cooling_off_days(config),
        )
    scope.bindings.append((identifier, prepared))
    return PreparedArchive(content, prepared, ids, scope)


def archive_conclusions(
    conn: Connection,
    owner: uuid.UUID,
    code: str,
    rows: list[Conclusion],
    policy: Row[Any],
    *,
    settings: Settings | None = None,
    carry_from_snapshot_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    if not rows:
        raise ValueError("empty_archive_conclusions")
    events.lock_risk(conn, owner)
    nonce = uuid.uuid4()
    prepared = verified(
        conn,
        lambda scope: prepare_archive(
            conn,
            scope,
            owner,
            code,
            rows,
            policy,
            nonce=nonce,
            settings=settings,
            carry_from_snapshot_id=carry_from_snapshot_id,
        ),
    )
    return write_archive(conn, owner, prepared, carry_from_snapshot_id)


def write_archive(
    conn: Connection,
    owner: uuid.UUID,
    prepared: PreparedArchive,
    carry_from_snapshot_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    content = prepared.content
    payload = suggestion_items(content)
    if carry_from_snapshot_id is not None:
        payload["carried_from_snapshot_id"] = str(carry_from_snapshot_id)
    persist(conn, owner, content.snapshot_id, payload, content.created_at)

    def prepare_gates(fresh: list[Conclusion], name: str) -> None:
        ids = {r.candidate_signal_id for r in fresh if r.candidate_signal_id}
        if ids != prepared.fresh_ids:
            raise ValueError("archive_fresh_binding_changed")
        prepared.risk.apply_cooling(conn)
        attach_cooling_to_candidates(conn, owner, ids, content.created_at, planned=True)

    archived = archive_locked(
        conn,
        user_id=owner,
        content=content,
        carry_from_snapshot_id=carry_from_snapshot_id,
        prepare_gates=prepare_gates,
        locked=prepared.scope,
    )
    events.append_projections(
        conn, prepared.risk.projections, uuid.UUID(archived["suggestion"]["id"])
    )
    return archived
