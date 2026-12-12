"""T-B76 durable DB progress behind the existing Redis worker, without vendor IO."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

from sqlalchemy import Connection, Row, func, insert, select, text, true, update

from app.aggregates.service import select_account
from app.api.v1.portfolio import _account, _Pos
from app.config import Settings
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import candidate_signals
from app.db.tables.strategy import (
    feature_catalog,
    strategies,
    strategy_card_versions,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users
from app.engine_policies import latest as latest_policy
from app.features.evaluation import evaluate_payload
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_finality import BACKFILL_LATEST_START
from app.marketdata.daily_snapshot import (
    ANALYZE_AS_OF,
    OWNED_VERSION,
    DailySource,
    build_owned_snapshot,
    daily_bars_ready,
    prepare_owned_snapshot,
    store_owned_snapshot,
    visible_final_bar_times,
)
from app.replay.baseline import VERSION, manifest_hash, require_isolated
from app.reports.adjustments import frozen_factors
from app.reports.service import DAILY_BAR_GAP_PREFIXES, build, canonical, covered, latest
from app.risk.events import lock_risk
from app.signals.locks import LockScope, ScopeChangedError, discover_before_write, prelock
from app.signals.models import SignalInput
from app.signals.screen import screen_membership
from app.signals.service import candidate_inputs_scope
from app.strategy.runtime import is_authorized_shadow, is_shadow_marked, runnable
from app.strategy.universe_norm import board_in_universe, normalize_universe
from app.workers.assembly import (
    PreparedArchive,
    PreparedConclusion,
    prepare_archive,
    prepare_conclusion,
    write_archive,
)

if TYPE_CHECKING:
    from redis import Redis
    from sqlalchemy import Engine


ANALYZE = "daily_analysis"
REPORT = "daily_report"
RECOVER = "daily_recover"
STRATEGY_EVAL = "daily_strategy_eval"
STRATEGY_EVAL_TIME = "18:00"
STRATEGY_EVAL_USER = "tb76.daily_strategy_eval.user"
BEIJING = dt.timezone(dt.timedelta(hours=8))


def strategy_eval_enabled(settings: Settings | None) -> bool:
    return getattr(settings, "post_close_strategy_eval_enabled", False) is True


def _analysis_scope(
    conn: Connection, owner: uuid.UUID, date: dt.date
) -> tuple[uuid.UUID | None, dict[str, _Pos], set[str], list[Row[Any]]]:
    account_id = select_account(conn, owner, None)
    positions = _account(conn, account_id, date).positions if account_id else {}
    watches = conn.scalars(
        select(watchlist_items.c.security_code).where(
            watchlist_items.c.user_id == owner, watchlist_items.c.removed_at.is_(None)
        )
    )
    instances = conn.execute(
        select(strategy_instances)
        .where(strategy_instances.c.user_id == owner, strategy_instances.c.status == "active")
        .order_by(strategy_instances.c.id)
    ).all()
    return account_id, positions, set(positions).union(watches), list(instances)


@dataclass
class AnalysisBatch:
    source: DailySource | None
    signals: list[PreparedConclusion]
    archives: list[PreparedArchive]
    output: dict[str, Any]
    instances: set[uuid.UUID]


def analyze(
    conn: Connection,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None = None,
    *, post_close_bar_recovery: bool = False,
) -> dict[str, Any]:
    lock_risk(conn, owner)
    nonce = uuid.uuid4()
    now = _phase_now()

    def attempt() -> tuple[AnalysisBatch, LockScope]:
        scope = LockScope()
        initial = _prepare_analysis(
            conn, scope, settings, owner, date, role, policy, nonce, now, post_close_bar_recovery,
        )
        prelock(conn, scope)
        checked = LockScope()
        batch = _prepare_analysis(
            conn, checked, settings, owner, date, role, policy, nonce, now, post_close_bar_recovery,
        )
        # A pause only removes work. Every remaining input is freshly evaluated under its lock.
        shrank = batch.instances < initial.instances and all(
            keys <= scope.keys.get(table, set()) for table, keys in checked.keys.items()
        )
        if scope != checked and not shrank:
            raise ScopeChangedError
        return batch, checked

    batch, locked = discover_before_write(conn, attempt)
    if batch.source:
        store_owned_snapshot(conn, owner, batch.source)
    elif not batch.instances and settings.daily_bars_source != "off":
        ready, ready_issues = (
            daily_bars_ready(conn, owner, date, now=now, post_close_bar_recovery=True)
            if post_close_bar_recovery
            else daily_bars_ready(conn, owner, date)
        )
        if ready:
            snapshot, build_issues = (
                build_owned_snapshot(conn, owner, date, now=now, post_close_bar_recovery=True)
                if post_close_bar_recovery
                else build_owned_snapshot(conn, owner, date)
            )
            batch.output["owned_snapshot_id"] = str(snapshot) if snapshot else None
            batch.output["issues"].extend((*ready_issues, *build_issues))
        else:
            batch.output["issues"].append("daily_bars_not_ready")
    for signal in batch.signals:
        signal.write(conn, owner, settings, locked)
    for archive in batch.archives:
        entry = write_archive(conn, owner, archive)
        batch.output["suggestion_ids"].append(entry["suggestion"]["id"])
        if entry["suggestion"]["gaps"]:
            batch.output["issues"].append(
                "evaluated_input_gaps:" + entry["suggestion"]["security_code"]
            )
    batch.output["issues"] = sorted(set(batch.output["issues"]))
    return batch.output


def _prepare_analysis(
    conn: Connection,
    scope: LockScope,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None,
    nonce: uuid.UUID,
    now: dt.datetime,
    post_close_bar_recovery: bool = False,
) -> AnalysisBatch:
    assembled: dict[str, list[PreparedConclusion]] = {}
    signals: list[PreparedConclusion] = []
    predecessors: set[tuple[uuid.UUID, str]] = set()
    issues: list[str] = []
    evaluations: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    account_id, positions, codes, instances = _analysis_scope(conn, owner, date)
    instance_ids = {i.id for i in instances}
    scope.parents(conn, owner, codes, instance_ids)
    scope.bindings.append((account_id, positions, codes))
    market = {
        r.code: r for r in conn.execute(select(securities).where(securities.c.code.in_(codes)))
    }
    scope.bindings.append(market)
    from app.db.tables.signals import user_restrictions

    scope.include(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            user_restrictions.c.user_id == owner,
            user_restrictions.c.removed_at.is_(None),
            user_restrictions.c.target_type == "security",
            user_restrictions.c.target_id.in_(codes),
        ),
    )
    if not instances:
        issues.append("active_instances_missing")
    owned_ready = False
    owned_source = None
    if instances and settings.daily_bars_source != "off":
        owned_ready, ready_issues = (
            daily_bars_ready(conn, owner, date, now=now, post_close_bar_recovery=True)
            if post_close_bar_recovery
            else daily_bars_ready(conn, owner, date)
        )
        if owned_ready:
            owned_source, build_issues = (
                prepare_owned_snapshot(conn, owner, date, now=now, post_close_bar_recovery=True)
                if post_close_bar_recovery
                else prepare_owned_snapshot(conn, owner, date, now=now)
            )
            issues.extend(ready_issues)
            issues.extend(build_issues)
    for instance in instances:
        if instance.account_id != account_id:
            continue
        version = conn.execute(
            select(strategy_versions)
            .join(strategies, strategies.c.id == strategy_versions.c.strategy_id)
            .where(
                strategy_versions.c.id
                == (instance.derived_strategy_version_id or instance.strategy_version_id),
                (strategies.c.owner_user_id.is_(None) | (strategies.c.owner_user_id == owner)),
            )
        ).one_or_none()
        if version is None:
            issues.append("version_unavailable")
            continue
        bindings.append(
            {
                "instance_id": str(instance.id),
                "version_id": str(version.id),
                "config_hash": version.config_hash,
                "lifecycle": version.lifecycle,
                "role": role,
            }
        )
        if is_shadow_marked(version, instance) or not runnable(version.lifecycle, role):
            issues.append("runtime_lifecycle_blocked:" + str(instance.id))
            continue
        # No real certificate reader/production price source exists here yet. Synthetic
        # offline replay is accepted ONLY inside the pre-existing isolated boundary.
        if settings.daily_bars_source == "off":
            if settings.app_env != "test":
                issues.append("owned_market_cache_adapter_missing")
                continue
            require_isolated(conn, app_env=settings.app_env)
            sources = conn.execute(
                select(data_snapshots)
                .where(
                    data_snapshots.c.user_id == owner,
                    data_snapshots.c.purpose == "report",
                    data_snapshots.c.licence_id.is_(None),
                )
                .order_by(data_snapshots.c.created_at.desc(), data_snapshots.c.id.desc())
            ).all()
            offline = next(
                (
                    row._mapping
                    for row in sources
                    if (row._mapping["items"] or {}).get("schema_version") == VERSION
                ),
                None,
            )
            source = None
            if offline is not None:
                if manifest_hash(offline["items"]) != offline["hash"]:
                    raise ValueError("owned_snapshot_hash_conflict")
                source = DailySource(offline["id"], offline["hash"], offline["items"])
        else:
            if not owned_ready:
                issues.append("daily_bars_not_ready")
                continue
            if owned_source is None:
                issues.append("owned_source_or_card_missing")
                continue
            source = owned_source
        card = conn.execute(
            select(strategy_card_versions.c.fields).where(
                strategy_card_versions.c.id == version.card_version_id
            )
        ).scalar_one_or_none()
        if source is None or card is None:
            issues.append("owned_source_or_card_missing")
            continue
        registry = {
            row.feature_key: {"unit": row.unit, "status": row.status, "source": row.source}
            for row in conn.execute(
                select(
                    feature_catalog.c.feature_key,
                    feature_catalog.c.unit,
                    feature_catalog.c.status,
                    feature_catalog.c.source,
                )
            )
        }
        if version.config.get("source_hash"):
            from app.strategy.cards.source_reviews import required_features, source_issues

            source_gaps = source_issues(
                registry,
                required_features(version.config.get("spec", version.config), card),
                version.lifecycle,
            )
            if source_gaps:
                issues.extend(
                    "runtime_source_gate:" + g["path"] + ":" + g["issue"] for g in source_gaps
                )
                continue
        instance_codes = (
            sorted(codes)
            if instance.scope == "account" and instance.account_id == account_id
            else [instance.security_code]
            if instance.scope == "security" and instance.security_code in codes
            else []
        )
        for code in instance_codes:
            security = market.get(code)
            if security is None or security.type != "stock" or security.listing_status != "listed":
                issues.append("security_not_eligible:" + code)
                continue
            position = positions.get(code)
            spec = copy.deepcopy(version.config.get("spec", version.config))
            for key, value in (instance.param_overrides or {}).items():
                if key not in spec["params_schema"]:
                    raise ValueError("instance_parameter_not_declared")
                spec["params_schema"][key]["default"] = value
            instrument = next(
                (i for i in source.items["instruments"] if i["security_code"] == code), None
            )
            if instrument is None:
                issues.append("owned_source_security_missing:" + code)
                continue
            result = evaluate_payload(
                source.items,
                snapshot_id=source.id,
                security_code=code,
                as_of=dt.datetime.combine(date, ANALYZE_AS_OF, BEIJING),
                card=card,
                spec=spec,
                registry=registry,
                market_rules=settings.business.market_rules,
                factors=instrument.get("factors", []),
                scalars=instrument.get("scalars", []),
                lots=instrument.get("lots", []) if "shadow_scalars" not in instrument else [],
                entry=instrument.get("entry") if "shadow_scalars" not in instrument else None,
                holding={
                    "qty": position.qty if position else 0,
                    "sellable": position.sellable if position else 0,
                },
            )
            evaluations.append(
                {
                    "instance_id": str(instance.id),
                    "security_code": code,
                    "simulation": True,
                    "source_hash": source.hash,
                    "state": result["state"],
                    "action": result["action"],
                    "rule_refs": result["rule_refs"],
                    "evidence": result["evidence"],
                    "gaps": result["gaps"],
                }
            )
            if policy is None:
                issues.append("engine_policy_seed_missing:" + code)
                continue
            strategy = conn.execute(
                select(strategies).where(strategies.c.id == version.strategy_id)
            ).one()
            produced = prepare_conclusion(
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
                predecessors=predecessors,
            )
            assembled.setdefault(code, []).append(produced)
            signals.append(produced)
    candidate_inputs_scope(conn, scope, owner, [(s.row.instance_id, s.row.signal) for s in signals])
    archives = (
        [
            prepare_archive(
                conn,
                scope,
                owner,
                code,
                [s.row for s in rows],
                policy,
                settings=settings,
                nonce=nonce,
                snapshots={s.row.signal.snapshot_id: s.items for s in rows},
            )
            for code, rows in assembled.items()
        ]
        if policy is not None
        else []
    )
    output = {
        "issues": sorted(set(issues)),
        "evaluations": evaluations,
        "bindings": bindings,
        "suggestion_ids": [],
        "engine_policy_id": str(policy.id) if policy else None,
        "owned_snapshot_id": str(owned_source.id) if owned_source is not None else None,
    }
    scope.bindings.append((signals, output))
    return AnalysisBatch(owned_source, signals, archives, output, instance_ids)


class _ScreenInputs(TypedDict):
    universe: dict[str, object] | None
    quantity: Decimal | int
    on_watchlist: bool
    mount_policy: str


@dataclass
class StrategyInput:
    instance: Row[Any]
    version: Row[Any]
    card: dict[str, Any]
    code: str
    position: _Pos | None
    membership: _ScreenInputs


class StrategyBatch:
    """A read-only plan until each qualifying conclusion can be committed together."""

    def __init__(self) -> None:
        self.receipts: list[dict[str, Any]] = []
        self.inputs: list[tuple[StrategyInput, dict[str, Any]]] = []
        self.signals: list[PreparedConclusion] = []
        self.archives: list[PreparedArchive] = []
        self.source: DailySource | None = None
        self.active_hash = ""
        self.deduped = False


def _strategy_hash(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _strategy_source(
    conn: Connection,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
) -> tuple[DailySource | None, str]:
    if settings.daily_bars_source != "off":
        now = _phase_now()
        ready, _ = daily_bars_ready(conn, owner, date, now=now)
        if not ready:
            return None, "daily_bars_not_ready"
        owned, _ = prepare_owned_snapshot(conn, owner, date, now=now)
        return owned, "owned_source_or_card_missing"

    if settings.app_env != "test":
        return None, "owned_market_cache_adapter_missing"
    try:
        require_isolated(conn, app_env=settings.app_env)
    except ValueError:
        return None, "owned_market_cache_adapter_missing"
    offline = conn.execute(
        select(data_snapshots)
        .where(
            data_snapshots.c.user_id == owner,
            data_snapshots.c.purpose == "report",
            data_snapshots.c.licence_id.is_(None),
            data_snapshots.c["items"]["schema_version"].astext == VERSION,
            data_snapshots.c["items"]["simulation"].astext == "true",
        )
        .order_by(data_snapshots.c.created_at.desc(), data_snapshots.c.id.desc())
        .limit(1)
    ).first()
    if offline is None or manifest_hash(offline.items) != offline.hash:
        return None, "owned_source_or_card_missing"
    return DailySource(offline.id, offline.hash, offline.items), ""


def _w01_noncore_main_net_only(spec: dict[str, Any]) -> bool:
    """Return True if f.main_net_20d is referenced only by non-core entry/counter rules."""
    refs = [r for r in spec.get("rules", []) if "f.main_net_20d" in str(r)]
    by_id = {r.get("id"): r for r in refs}
    if len(refs) != 2 or set(by_id) != {"A1", "C2"}:
        return False
    a, c = by_id["A1"], by_id["C2"]
    return (
        a.get("role") == "entry"
        and a.get("core") is False
        and a.get("missing_policy") == "dimension_unknown"
        and c.get("role") == "counter"
        and c.get("core", False) is False
    )


def _strategy_targets(
    instance: Row[Any],
    version: Row[Any] | None,
    card: dict[str, Any] | None,
    role: str,
    approved: bool,
    account_id: uuid.UUID | None,
    positions: dict[str, _Pos],
    codes: set[str],
    watches: set[str],
    market: dict[str, Row[Any]],
    registry: dict[str, dict[str, Any]],
    *,
    shadow_ok: bool = False,
    strategy_key: str | None = None,
) -> list[tuple[str | None, StrategyInput | None, str | None]]:
    from app.strategy.cards.source_reviews import required_features, source_issues

    code = instance.security_code
    if not approved:
        return [(code, None, "user_not_approved")]
    if instance.account_id != account_id:
        return [(code, None, "account_scope_mismatch")]
    if version is None:
        return [(code, None, "version_unavailable")]
    if is_shadow_marked(version, instance):
        if not shadow_ok:
            return [(code, None, "runtime_lifecycle_blocked:" + str(instance.id))]
    elif not runnable(version.lifecycle, role):
        return [(code, None, "runtime_lifecycle_blocked:" + str(instance.id))]
    fields = card or {}
    config = version.config
    spec = config.get("spec", config)
    rules = spec.get("rules", [])
    exit_only = bool(rules) and all(
        rule["role"] in {"weakening", "exit", "counter", "invalidation"} for rule in rules
    )
    if config.get("source_hash"):
        gaps = source_issues(
            registry, required_features(spec, fields), version.lifecycle
        )
        if (
            shadow_ok
            and strategy_key == "sw_ma_trend_pullback"
            and _w01_noncore_main_net_only(spec)
        ):
            gaps = [g for g in gaps if g.get("path") != "f.main_net_20d"]
        if gaps:
            return [
                (code, None, "runtime_source_gate:" + g["path"] + ":" + g["issue"]) for g in gaps
            ]
    if instance.scope == "watch_group":
        return [(code, None, "scope_deferred")]
    if instance.scope == "security" and code in codes:
        targets = [code]
    elif instance.scope == "account" and codes:
        targets = sorted(codes)
    else:
        return [(code, None, "scope_mismatch")]

    universe = normalize_universe(
        fields.get("universe", config.get("universe")),
        screen=config.get("screen", fields.get("screen")),
    )
    mount = str(fields.get("mount_policy", config.get("mount_policy", "user")) or "user")
    out: list[tuple[str | None, StrategyInput | None, str | None]] = []
    for code in targets:
        master = market.get(code)
        position = positions.get(code)
        quantity = position.qty if position else 0
        membership: _ScreenInputs = {
            "universe": universe,
            "quantity": quantity,
            "on_watchlist": code in watches,
            "mount_policy": mount,
        }
        # Holding eligibility is independent of the eventual proposed action.
        problem = screen_membership(**membership, proposed_action="reduce")
        if (exit_only or mount == "system_only") and quantity <= 0:
            problem = "system_exit_only"
        if not problem and (
            master is None
            or master.type != "stock"
            or master.listing_status != "listed"
            or master.type not in (universe or {}).get("security_types", [])
            or not board_in_universe((universe or {}).get("boards"), master.board)
        ):
            problem = "security_not_eligible:" + code
        out.append(
            (
                code,
                StrategyInput(instance, version, fields, code, position, membership),
                str(problem) if problem else None,
            )
        )
    return out


def _strategy_plan(
    conn: Connection,
    scope: LockScope,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None,
    require_report: bool,
) -> tuple[StrategyBatch, dict[str, dict[str, Any]]]:
    from app.cli.seed_shadow_strategies import sync_holdings

    batch = StrategyBatch()
    if strategy_eval_enabled(settings) and owner in settings.shadow_eval_user_ids:
        sync_holdings(conn, owner, dt.datetime.combine(date, dt.time(17, 30), BEIJING))
    account_id, positions, codes, instances = _analysis_scope(conn, owner, date)
    scope.parents(conn, owner, codes, {i.id for i in instances})
    user = conn.execute(select(users.c.role, users.c.status).where(users.c.id == owner)).first()
    approved = user is not None and user.status == "approved" and user.role == role
    watches = set(
        conn.scalars(
            select(watchlist_items.c.security_code).where(
                watchlist_items.c.user_id == owner,
                watchlist_items.c.removed_at.is_(None),
            )
        )
    )
    market = {
        r.code: r for r in conn.execute(select(securities).where(securities.c.code.in_(codes)))
    }
    registry = {
        r.feature_key: {"unit": r.unit, "status": r.status, "source": r.source}
        for r in conn.execute(select(feature_catalog))
    }
    ready = not require_report or latest(conn, owner, date) is not None
    issue = "daily_report_not_ready" if not ready else "owned_source_or_card_missing"
    instance_groups: dict[uuid.UUID, list[Any]] = {}
    targets = []
    for instance in instances:
        version_id = instance.derived_strategy_version_id or instance.strategy_version_id
        version = conn.execute(
            select(strategy_versions)
            .join(strategies, strategies.c.id == strategy_versions.c.strategy_id)
            .where(
                strategy_versions.c.id == version_id,
                (strategies.c.owner_user_id.is_(None) | (strategies.c.owner_user_id == owner)),
            )
        ).one_or_none()
        strategy = (
            conn.execute(
                select(strategies).where(strategies.c.id == version.strategy_id)
            ).one_or_none()
            if version is not None
            else None
        )
        card_ver = (
            conn.execute(
                select(strategy_card_versions).where(
                    strategy_card_versions.c.id == version.card_version_id,
                )
            ).one_or_none()
            if version is not None and version.card_version_id is not None
            else None
        )
        card = card_ver.fields if card_ver is not None else None
        if is_shadow_marked(version, instance) and owner not in settings.shadow_eval_user_ids:
            continue
        instance_groups.setdefault(version_id, []).append(
            (
                str(instance.id),
                instance.scope,
                instance.security_code,
                instance.param_overrides or {},
            )
        )
        shadow_ok = is_authorized_shadow(settings, owner, instance, version, strategy, conn=conn)
        for code, item, gate in _strategy_targets(
            instance,
            version,
            card,
            role,
            approved,
            account_id,
            positions,
            codes,
            watches,
            market,
            registry,
            shadow_ok=shadow_ok,
            strategy_key=strategy.key if strategy is not None else None,
        ):
            targets.append(
                (
                    instance.id,
                    version_id,
                    version.config_hash if version else None,
                    code,
                    item,
                    gate,
                    card is not None,
                )
            )

    if ready and any(gate is None for _, _, _, _, _, gate, _ in targets):
        batch.source, issue = _strategy_source(conn, settings, owner, date)
    instruments = (
        {
            instrument["security_code"]: instrument
            for instrument in batch.source.items["instruments"]
        }
        if batch.source
        else {}
    )
    group_hashes = {key: _strategy_hash(rows) for key, rows in instance_groups.items()}
    for instance_id, version_id, config_hash, code, item, gate, has_card in targets:
        missing = None
        if gate is None:
            if batch.source is None or not has_card:
                missing = issue or "owned_source_or_card_missing"
            elif code not in instruments:
                missing = "owned_source_security_missing:" + str(code)
            elif policy is None:
                missing = "engine_policy_seed_missing:" + str(code)
        receipt = {
            "key": [
                str(owner),
                date.isoformat(),
                str(version_id),
                batch.source.hash if batch.source else "missing:" + (missing or gate or issue),
            ],
            "instance_id": str(instance_id),
            "security_code": code,
            "instances_hash": group_hashes[version_id],
            "config_hash": config_hash,
            "state": "gate_rejected" if gate else "missing_input" if missing else "eligible",
            "reason": gate or missing,
        }
        batch.receipts.append(receipt)
        if item is not None and gate is None and missing is None:
            batch.inputs.append((item, instruments[item.code]))

    if not targets:
        batch.receipts.append(
            {"state": "missing_input", "reason": issue if not ready else "active_instances_missing"}
        )
    batch.active_hash = _strategy_hash(
        (
            batch.receipts,
            role,
            account_id,
            sorted(watches),
            sorted((code, pos.qty, pos.sellable) for code, pos in positions.items()),
            {str(i.version.id): (i.version.lifecycle, i.card) for i, _ in batch.inputs},
            str(policy.id) if policy else None,
            registry,
        )
    )
    scope.bindings.append(batch.active_hash)

    if any(r["state"] != "eligible" for r in batch.receipts):
        return batch, registry
    p = pipeline_runs.c
    previous = conn.scalar(
        select(p.stats)
        .where(
            p.step == STRATEGY_EVAL_USER,
            p.run_date == date,
            p.stats["user_id"].astext == str(owner),
            p.status.in_(("ok", "partial")),
        )
        .order_by(p.finished_at.desc(), p.id.desc())
        .limit(1)
    )
    if (
        previous
        and previous["active_versions_hash"] == batch.active_hash
        and not any(r["state"] == "gate_rejected" for r in previous["receipts"])
    ):
        batch.receipts = previous["receipts"]
        batch.deduped = True
    return batch, registry


def _strategy_outcome(
    item: StrategyInput,
    result: dict[str, Any],
) -> tuple[str, str | None]:
    action = result["action"]
    problem = screen_membership(**item.membership, proposed_action=action)
    if problem:
        return "gate_rejected", str(problem)
    refs = result["rule_refs"]
    if not result["evidence"] or not {"counter", "invalidation"} <= {r["role"] for r in refs}:
        return "missing_input", "rule_evidence_counter_invalidation_missing"
    if action in {"hold", "wait"}:
        if result["gaps"] or any(r["passed"] is None for r in refs):
            return "missing_input", "evaluation_inputs_incomplete"
        return "zero_hit", None
    return "archived", None


def _reuse_frozen_strategy_signal(
    conn: Connection,
    owner: uuid.UUID,
    prepared: PreparedConclusion,
) -> PreparedConclusion:
    signal = prepared.row.signal
    cooldown_key = "same_template_cooldown"
    if not any(gap.key == cooldown_key for gap in signal.gaps):
        return prepared

    # A candidate already frozen at 17:30 can now be its own cooldown predecessor.
    # With incomplete calendar coverage that adds a gap and changes the snapshot UUID.
    # Reuse the original identity only if that one derived gap accounts for the difference.
    c, snapshot = candidate_signals.c, data_snapshots.c
    items = snapshot["items"]
    prior = conn.execute(
        select(c.id, items)
        .join(data_snapshots, snapshot.id == c.snapshot_id)
        .where(
            c.user_id == owner,
            c.instance_id == prepared.row.instance_id,
            c.strategy_version_id == prepared.row.strategy_version_id,
            c.security_code == signal.security_code,
            c.created_at == signal.created_at,
            c.snapshot_id != signal.snapshot_id,
            snapshot.user_id == owner,
            snapshot.purpose == "signal",
            items["source_snapshot_id"].astext == prepared.items["source_snapshot_id"],
            items["source_hash"].astext == prepared.items["source_hash"],
        )
        .order_by(c.id)
    )
    for identifier, saved in prior:
        candidate = json.loads(canonical(prepared.items))
        for block in ("signal_input", "data_status_block"):
            new, previous = candidate[block], saved[block]
            new["gaps"] = [gap for gap in new["gaps"] if gap["key"] != cooldown_key]
            if not new["gaps"]:
                new["data_status"] = previous["data_status"]
        candidate["signal_input"]["snapshot_id"] = saved["signal_input"]["snapshot_id"]
        if candidate == saved:
            prepared.row = prepared.row.model_copy(
                update={
                    "signal": SignalInput.model_validate(saved["signal_input"]),
                    "candidate_signal_id": identifier,
                },
            )
            prepared.items = saved
            break
    return prepared


def _prepare_strategy_eval(
    conn: Connection,
    scope: LockScope,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None,
    require_report: bool,
    nonce: uuid.UUID,
) -> StrategyBatch:
    batch, registry = _strategy_plan(
        conn, scope, settings, owner, date, role, policy, require_report
    )
    if batch.deduped or batch.source is None or policy is None:
        return batch
    source = batch.source
    as_of = dt.datetime.combine(date, ANALYZE_AS_OF, BEIJING)
    pending = {
        (r["instance_id"], r["security_code"]): r
        for r in batch.receipts
        if r["state"] == "eligible"
    }
    assembled: dict[str, list[PreparedConclusion]] = {}
    predecessors: set[tuple[uuid.UUID, str]] = set()
    for item, instrument in batch.inputs:
        spec = copy.deepcopy(item.version.config.get("spec", item.version.config))
        receipt = pending[(str(item.instance.id), item.code)]
        if not (item.instance.param_overrides or {}).keys() <= spec.get("params_schema", {}).keys():
            receipt.update(state="gate_rejected", reason="instance_parameter_not_declared")
            continue
        for key, value in (item.instance.param_overrides or {}).items():
            spec["params_schema"][key]["default"] = value
        if source.items["schema_version"] == OWNED_VERSION:
            factors = frozen_factors(
                conn, owner, item.code, date, _phase_now(), instrument, eval_cutoff=as_of,
            )
        else:
            factors = instrument.get("factors", [])
        shadow = is_shadow_marked(item.version, item.instance)
        mask = (
            shadow
            and spec.get("key") == "sw_ma_trend_pullback"
            and _w01_noncore_main_net_only(spec)
        )
        scalars = list(instrument.get("scalars", []))
        if shadow:
            scalars.extend(instrument.get("shadow_scalars", []))
        result = evaluate_payload(
            source.items,
            snapshot_id=source.id,
            security_code=item.code,
            as_of=as_of,
            card=item.card,
            spec=spec,
            registry=registry,
            market_rules=settings.business.market_rules,
            factors=factors,
            scalars=[r for r in scalars if not mask or r["feature_key"] != "f.main_net_20d"],
            position_weight=instrument.get("position_weight") if shadow else None,
            lots=instrument.get("lots", []) if shadow or "shadow_scalars" not in instrument else [],
            entry=instrument.get("entry") if shadow or "shadow_scalars" not in instrument else None,
            holding={
                "qty": item.position.qty if item.position else 0,
                "sellable": item.position.sellable if item.position else 0,
            },
        )
        if shadow:
            result["gaps"] = sorted(set(result["gaps"]).union(result["inputs_missing"]))
        state, reason = _strategy_outcome(item, result)
        receipt.update(state=state, reason=reason, action=result["action"], gaps=result["gaps"])
        if state != "archived":
            continue
        strategy = conn.execute(
            select(strategies).where(
                strategies.c.id == item.version.strategy_id,
            )
        ).one()
        conclusion = prepare_conclusion(
            conn,
            owner=owner,
            instance=item.instance,
            version=item.version,
            strategy=strategy,
            result=result,
            registry=registry,
            source=source,
            policy=policy,
            settings=settings,
            predecessors=predecessors,
        )
        conclusion = _reuse_frozen_strategy_signal(conn, owner, conclusion)
        receipt["gaps"] = [gap.key for gap in conclusion.row.signal.gaps]
        assembled.setdefault(item.code, []).append(conclusion)
        batch.signals.append(conclusion)

    candidate_inputs_scope(
        conn, scope, owner, [(s.row.instance_id, s.row.signal) for s in batch.signals]
    )
    for code, rows in assembled.items():
        from app.strategy.runtime import shadow_access

        formal = [
            r
            for r in rows
            if not shadow_access(conn, owner, r.row.instance_id, r.row.strategy_version_id)[0]
        ]
        rows = formal or rows
        batch.archives.append(
            prepare_archive(
                conn,
                scope,
                owner,
                code,
                [s.row for s in rows],
                policy,
                settings=settings,
                nonce=nonce,
                snapshots={s.row.signal.snapshot_id: s.items for s in rows},
            )
        )
    scope.bindings.append((batch.signals, batch.receipts))
    return batch


def _run_strategy_eval(
    conn: Connection,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None,
    *,
    require_report: bool,
    parent_run_id: uuid.UUID | None,
) -> dict[str, Any]:
    lock_risk(conn, owner)
    nonce = uuid.uuid4()
    started = _phase_now()

    def attempt() -> tuple[StrategyBatch, LockScope]:
        scope = LockScope()
        _prepare_strategy_eval(
            conn,
            scope,
            settings,
            owner,
            date,
            role,
            policy,
            require_report,
            nonce,
        )
        prelock(conn, scope)
        checked = LockScope()
        batch = _prepare_strategy_eval(
            conn,
            checked,
            settings,
            owner,
            date,
            role,
            policy,
            require_report,
            nonce,
        )
        if scope != checked:
            raise ScopeChangedError
        return batch, checked

    batch, locked = discover_before_write(conn, attempt)
    issues = {r["reason"] for r in batch.receipts if r.get("reason")}
    issues.update(
        "evaluated_input_gaps:" + r["security_code"]
        for r in batch.receipts
        if r["state"] == "archived" and r["gaps"]
    )
    output: dict[str, Any] = {
        "user_id": str(owner),
        "parent_run_id": str(parent_run_id) if parent_run_id else None,
        "active_versions_hash": batch.active_hash,
        "receipts": batch.receipts,
        "issues": sorted(issues),
        "deduped": batch.deduped,
        "suggestion_ids": [],
    }
    if batch.deduped:
        return output
    if batch.archives and batch.source and settings.daily_bars_source != "off":
        store_owned_snapshot(conn, owner, batch.source)
    for signal in batch.signals:
        signal.write(conn, owner, settings, locked)
    for archive in batch.archives:
        suggestion = write_archive(conn, owner, archive)["suggestion"]
        output["suggestion_ids"].append(suggestion["id"])
        if suggestion["gaps"]:
            issues.add("evaluated_input_gaps:" + suggestion["security_code"])
    output["issues"] = sorted(issues)
    conn.execute(
        insert(pipeline_runs).values(
            id=uuid.uuid4(),
            kind="daily_batch",
            run_date=date,
            step=STRATEGY_EVAL_USER,
            status="partial" if issues else "ok",
            started_at=started,
            finished_at=func.clock_timestamp(),
            stats=json.loads(canonical(output)),
        )
    )
    return output


def strategy_eval(
    conn: Connection,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    policy: Row[Any] | None = None,
    *,
    parent_run_id: uuid.UUID | None = None,
) -> dict[str, Any] | Literal[0]:
    if not strategy_eval_enabled(settings):
        return 0
    local = _phase_now().astimezone(BEIJING)
    if date != local.date() or local.time() < dt.time.fromisoformat(STRATEGY_EVAL_TIME):
        return 0
    if not covered(conn, date):
        return 0
    return _run_strategy_eval(
        conn, settings, owner, date, role, policy, require_report=True, parent_run_id=parent_run_id
    )


def replay_strategy_eval(
    conn: Connection,
    settings: Settings,
    owner: uuid.UUID,
    date: dt.date,
    role: str,
    *,
    policy: Row[Any] | None = None,
    require_report: bool = False,
) -> dict[str, Any]:
    """Evaluate an isolated fixture in the caller's transaction."""
    if not strategy_eval_enabled(settings):
        raise ValueError("strategy_eval_disabled")
    require_isolated(conn, app_env=settings.app_env)
    return _run_strategy_eval(
        conn,
        settings,
        owner,
        date,
        role,
        policy if policy is not None else latest_policy(conn),
        require_report=require_report,
        parent_run_id=None,
    )


def _phase_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _session_date(instant: dt.datetime) -> dt.date:
    return instant.astimezone(BEIJING).date()


def phase(
    settings: Settings, phase: str, trade_date: str, user_id: str | None = None, *,
    post_close_bar_recovery: bool = False,
) -> int:
    from app.workers.jobs import _engine

    if phase == STRATEGY_EVAL:
        if not strategy_eval_enabled(settings):
            return 0
        if post_close_bar_recovery:
            raise ValueError("strategy_eval_recovery_not_supported")
    date = dt.date.fromisoformat(trade_date)
    if phase not in (ANALYZE, REPORT, STRATEGY_EVAL):
        raise ValueError("unknown_daily_phase")
    if phase == STRATEGY_EVAL:
        local = _phase_now().astimezone(BEIJING)
        if date > local.date() or (
            date == local.date() and local.time() < dt.time.fromisoformat(STRATEGY_EVAL_TIME)
        ):
            return 0
        if user_id is not None:
            uuid.UUID(user_id)
    engine = _engine(settings)
    # Session lock survives per-user commits; duplicate consumers never overlap.
    with engine.connect() as conn:
        lock = "tb76:" + phase + ":" + date.isoformat()
        locked = conn.execute(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key,76))"), {"key": lock}
        ).scalar_one()
        conn.commit()
        if not locked:
            return 0
        run_id = uuid.uuid4()
        try:
            # Membership, positions and strategy configuration are live views.
            # A delayed delivery must never reconstruct yesterday from today's views.
            start = _phase_now()
            today = _session_date(start)
            if date > today:
                return 0
            if date < today:
                # Retire only running jobs in this date, phase and owner scope.
                conn.execute(
                    update(pipeline_runs)
                    .where(
                        pipeline_runs.c.step.in_(("tb76." + phase, "tb76.intent." + phase)),
                        pipeline_runs.c.run_date == date,
                        pipeline_runs.c.status == "running",
                        pipeline_runs.c.stats["user_id"].astext.is_not_distinct_from(user_id)
                        if phase == STRATEGY_EVAL
                        else pipeline_runs.c.stats["user_id"].astext == user_id,
                    )
                    .values(status="skipped", finished_at=start, error="daily_date_expired")
                )
                conn.commit()
                return 0
            if (
                phase == STRATEGY_EVAL
                and start.astimezone(BEIJING).time() < dt.time.fromisoformat(STRATEGY_EVAL_TIME)
            ) or not covered(conn, date):
                conn.commit()
                return 0
            intent_scope = (
                pipeline_runs.c.step == "tb76.intent." + phase,
                pipeline_runs.c.run_date == date,
                pipeline_runs.c.stats["user_id"].astext.is_not_distinct_from(user_id),
            )
            intent = conn.execute(select(pipeline_runs.c.id, pipeline_runs.c.stats).where(
                *intent_scope, pipeline_runs.c.status == "running",
            ).order_by(pipeline_runs.c.started_at.desc()).limit(1)).first()
            intent_stats = (intent.stats or {}) if intent else {}
            if phase == STRATEGY_EVAL and intent_stats.get("post_close_bar_recovery"):
                conn.commit()
                return 0
            effective = post_close_bar_recovery or bool(intent_stats.get("post_close_bar_recovery"))
            if effective and intent is None and conn.scalar(select(pipeline_runs.c.id).where(
                *intent_scope, pipeline_runs.c.stats.contains({"post_close_bar_recovery": True}),
                pipeline_runs.c.status.in_(("ok", "partial", "failed")),
            ).limit(1)) is not None:
                conn.commit()
                return 0
            if effective and phase == REPORT and conn.scalar(select(pipeline_runs.c.id).where(
                pipeline_runs.c.step == "tb76.intent." + ANALYZE,
                pipeline_runs.c.run_date == date, pipeline_runs.c.status == "running",
                pipeline_runs.c.stats["user_id"].astext.is_not_distinct_from(user_id),
                pipeline_runs.c.stats.contains({"post_close_bar_recovery": True}),
            ).limit(1)) is not None:
                conn.commit()
                return 0
            run_stats: dict[str, Any] = {
                "user_id": user_id, "post_close_bar_recovery": effective,
            }
            if watermark := intent_stats.get("bar_watermark"):
                run_stats["bar_watermark"] = watermark
            conn.execute(
                update(pipeline_runs)
                .where(
                    pipeline_runs.c.step == "tb76." + phase,
                    pipeline_runs.c.run_date == date,
                    pipeline_runs.c.status == "running",
                    pipeline_runs.c.stats["user_id"].astext.is_not_distinct_from(user_id)
                    if phase == STRATEGY_EVAL
                    else (
                        pipeline_runs.c.stats["user_id"].astext == user_id if user_id else true()
                    ),
                )
                .values(status="skipped", finished_at=start)
            )
            conn.execute(
                insert(pipeline_runs).values(
                    id=run_id,
                    kind="daily_batch",
                    run_date=date,
                    step="tb76." + phase,
                    status="running",
                    started_at=start,
                    stats=run_stats,
                )
            )
            conn.commit()
            owner_gate: Any = true()
            if phase == STRATEGY_EVAL:
                # Keep the original formal domain (including owners without instances).
                i, v = strategy_instances.c, strategy_versions.c
                active = select(i.id).where(i.user_id == users.c.id, i.status == "active")
                formal = active.join(
                    strategy_versions,
                    v.id == func.coalesce(i.derived_strategy_version_id, i.strategy_version_id),
                ).where(
                    i.risk_settings_snapshot["shadow_batch"].astext.is_(None),
                    v.config["shadow_research"].astext.is_(None),
                )
                owner_gate = (
                    users.c.id.in_(settings.shadow_eval_user_ids)
                    | ~active.exists()
                    | formal.exists()
                )
            owners = conn.execute(
                select(users.c.id, users.c.role)
                .where(
                    users.c.status == "approved",
                    owner_gate,
                    users.c.id == uuid.UUID(user_id) if user_id else true(),
                )
                .order_by(users.c.id)
            ).all()
            conn.commit()
            # Freeze once for every owner in this job; later seeds do not change it mid-run.
            policy = latest_policy(conn)
            conn.commit()
            outcomes: dict[str, Any] = {}
            expired = False
            for owner in owners:
                now = _phase_now()
                if _session_date(now) != date:
                    expired = True
                    break
                with conn.begin() as tx:
                    outcome: dict[str, Any] | Literal[0]
                    if phase == STRATEGY_EVAL:
                        outcome = strategy_eval(
                            conn, settings, owner.id, date, owner.role, policy,
                            parent_run_id=run_id,
                        )
                    elif phase == ANALYZE:
                        outcome = analyze(
                            conn, settings, owner.id, date, owner.role, policy,
                            **({"post_close_bar_recovery": True} if effective else {}),
                        )
                    else:
                        report_id = build(
                            conn, owner.id, date, now,
                            roster_root=getattr(settings, "master_snapshot_path", None),
                            **({"post_close_bar_recovery": True} if effective else {}),
                        )
                        outcome = {"report_id": str(report_id)}
                    # Waiting for the owner's lock can carry a query past midnight.
                    if _session_date(_phase_now()) != date:
                        tx.rollback()
                        expired = True
                        break
                outcomes[str(owner.id)] = outcome
            status = "skipped" if expired and not outcomes else "partial"
            if phase == STRATEGY_EVAL:
                outcomes = {
                    owner_id: {
                        "deduped": value["deduped"],
                        "receipts": len(value["receipts"]),
                        "issues": value["issues"],
                    }
                    for owner_id, value in outcomes.items() if isinstance(value, dict)
                }
                if not expired and all(not value["issues"] for value in outcomes.values()):
                    status = "ok"
            reason = "daily_date_expired" if expired else None
            conn.execute(
                update(pipeline_runs)
                .where(pipeline_runs.c.id == run_id)
                .values(
                    status=status,
                    finished_at=_phase_now(),
                    error=reason,
                    stats=json.loads(canonical({**run_stats, "users": outcomes})),
                )
            )
            if intent is not None:
                p = pipeline_runs.c
                complete_intent = update(pipeline_runs).where(
                    p.id == intent.id, p.status == "running",
                )
                if not effective:
                    complete_intent = complete_intent.where(
                        ~p.stats.contains({"post_close_bar_recovery": True}),
                    )
                conn.execute(
                    complete_intent
                    .values(status=status, finished_at=_phase_now(), error=reason)
                )
            conn.commit()
            return len(outcomes)
        except Exception as exc:
            conn.rollback()
            conn.execute(
                update(pipeline_runs)
                .where(pipeline_runs.c.id == run_id)
                .values(status="failed", finished_at=_phase_now(), error=type(exc).__name__)
            )
            conn.commit()
            raise
        finally:
            conn.execute(
                text("SELECT pg_advisory_unlock(hashtextextended(:key,76))"), {"key": lock}
            )
            conn.commit()


def analysis_task(
    settings: Settings, trade_date: str, user_id: str | None = None, *,
    post_close_bar_recovery: bool = False,
) -> int:
    return phase(settings, ANALYZE, trade_date, user_id,
                 post_close_bar_recovery=post_close_bar_recovery)


def report_task(
    settings: Settings, trade_date: str, user_id: str | None = None, *,
    post_close_bar_recovery: bool = False,
) -> int:
    return phase(settings, REPORT, trade_date, user_id,
                 post_close_bar_recovery=post_close_bar_recovery)


def strategy_eval_task(
    settings: Settings, trade_date: str, user_id: str | None = None,
) -> int:
    if not strategy_eval_enabled(settings):
        return 0
    return phase(settings, STRATEGY_EVAL, trade_date, user_id)


def recover_task(settings: Settings, user_id: str | None = None) -> int:
    from app.workers.jobs import _engine, _redis, enqueue_daily_task

    now = _phase_now()
    cutoff = now - dt.timedelta(hours=1)
    engine = _engine(settings)
    tasks: tuple[str, ...] = (ANALYZE, REPORT)
    if strategy_eval_enabled(settings):
        tasks = (*tasks, STRATEGY_EVAL)
    steps = [prefix + task for task in tasks for prefix in ("tb76.", "tb76.intent.")]
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                pipeline_runs.c.id,
                pipeline_runs.c.step,
                pipeline_runs.c.run_date,
                pipeline_runs.c.stats,
            )
            .where(
                pipeline_runs.c.step.in_(steps),
                pipeline_runs.c.status == "running",
                pipeline_runs.c.started_at < cutoff,
                pipeline_runs.c.stats["user_id"].astext == user_id if user_id else true(),
            )
            .distinct()
        ).all()
    redis = _redis(settings)
    try:
        count = 0
        replayed = set()
        for row in rows:
            task = row.step.removeprefix("tb76.").removeprefix("intent.")
            stats = row.stats or {}
            owner = stats.get("user_id")
            recovery = bool(stats.get("post_close_bar_recovery"))
            today = _session_date(_phase_now())
            if row.run_date != today:
                if row.run_date < today:
                    # Retire under the same phase lock without publishing a recovery job.
                    phase(settings, task, str(row.run_date), owner)
                continue
            key = "tb76:recover:" + str(row.id)
            if task == STRATEGY_EVAL:
                local_time = _phase_now().astimezone(BEIJING).time()
                if recovery or local_time < dt.time.fromisoformat(STRATEGY_EVAL_TIME):
                    continue
                if redis.exists(key):
                    continue
                record_intent(settings, task, str(row.run_date), user_id=owner)
                if redis.set(key, 1, nx=True, ex=3600):
                    enqueue_daily_task(
                        redis, task, trade_date=str(row.run_date), user_id=owner, settings=settings,
                    )
                    count += 1
            elif recovery:
                if (task, owner) in replayed or redis.exists(key):
                    continue
                if task == REPORT and any(
                    other.run_date == row.run_date
                    and other.step == "tb76.intent." + ANALYZE
                    and (other.stats or {}).get("post_close_bar_recovery")
                    and (other.stats or {}).get("user_id") == owner
                    for other in rows
                ):
                    continue
                enqueue_daily_task(
                    redis, task, trade_date=str(row.run_date), user_id=owner,
                    post_close_bar_recovery=True,
                )
                redis.set(key, 1, ex=3600)
                replayed.add((task, owner))
                count += 1
            elif redis.set(key, 1, nx=True, ex=3600):
                enqueue_daily_task(
                    redis, task, trade_date=str(row.run_date), user_id=owner,
                )
                count += 1
        if getattr(settings, "daily_bars_source", "off") == "mairui":
            count += reconcile_post_close_bar_recovery(
                settings, engine, redis, now=now, user_id=user_id,
            )
        return count
    finally:
        redis.close()


def final_failure(settings: Settings, args: dict[str, Any], exc: BaseException) -> None:
    # phase() persisted the non-sensitive exception type; no payload/error-line logging.
    return None


def _write_intent(
    conn: Connection, task: str, date: dt.date, start: dt.datetime, *,
    user_id: str | None, bar_watermark: str | None,
) -> None:
    p = pipeline_runs.c
    query = select(p.id, p.stats).where(
        p.kind == "daily_batch", p.step == "tb76.intent." + task, p.run_date == date,
        p.stats["user_id"].astext.is_not_distinct_from(user_id),
    )
    if bar_watermark is not None:
        query = query.where(p.status == "running")
    existing = conn.execute(query.order_by(p.started_at.desc()).limit(1).with_for_update()).first()
    stats: dict[str, Any]
    if bar_watermark is None:
        stats = {"user_id": user_id} if user_id else {}
    else:
        stats = {
            "user_id": user_id, "post_close_bar_recovery": True, "bar_watermark": bar_watermark,
        }
    if existing is None:
        conn.execute(insert(pipeline_runs).values(
            kind="daily_batch", step="tb76.intent." + task, run_date=date, status="running",
            started_at=start, stats=stats,
        ))
    elif bar_watermark is not None and not (existing.stats or {}).get("post_close_bar_recovery"):
        conn.execute(update(pipeline_runs).where(p.id == existing.id).values(
            stats={**(existing.stats or {}), **stats},
        ))


def _intent_lock(conn: Connection, date: dt.date, user_id: str | None) -> None:
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,76))"),
        {"key": f"tb76.intent:{date}:{user_id or ''}"},
    )


def record_intent(
    settings: Settings, task: str, date: str, *, user_id: str | None = None,
    post_close_bar_recovery: bool = False, bar_watermark: str | None = None,
) -> None:
    from app.workers.jobs import _engine

    if task == STRATEGY_EVAL:
        if not strategy_eval_enabled(settings):
            return
        if post_close_bar_recovery or bar_watermark is not None:
            raise ValueError("strategy_eval_recovery_not_supported")
    if post_close_bar_recovery and (not user_id or not bar_watermark):
        raise ValueError("daily_recovery_intent_requires_owner_and_watermark")
    day = dt.date.fromisoformat(date)
    with _engine(settings).begin() as conn:
        _intent_lock(conn, day, user_id)
        _write_intent(
            conn, task, day, _phase_now(), user_id=user_id,
            bar_watermark=bar_watermark if post_close_bar_recovery else None,
        )


def _recovery_watermark(
    conn: Connection, owner: uuid.UUID, day: dt.date, now: dt.datetime,
) -> str | None:
    report = latest(conn, owner, day)
    if report is None:
        return None
    codes = {
        gap["key"].partition(":")[2]
        for gap in report.gaps or [] if gap.get("key", "").startswith(DAILY_BAR_GAP_PREFIXES)
    }
    codes.update(
        stock["security_code"] for stock in (report.body or {}).get("stocks", [])
        if isinstance(stock.get("security_code"), str) and stock.get("close") is None
        and stock.get("change_from_previous") != "removed"
    )
    if not codes:
        return None
    times = visible_final_bar_times(
        conn, owner, day, codes.intersection(daily_universe(conn, owner, day)), now,
        post_close_bar_recovery=True,
    )
    return max(times.values()).astimezone(dt.UTC).isoformat() if times else None


def _recovery_intents(
    conn: Connection, day: dt.date, owner: str,
) -> list[Row[tuple[uuid.UUID, str, str, dict[str, Any]]]]:
    p = pipeline_runs.c
    rows = conn.execute(select(p.id, p.step, p.status, p.stats).where(
        p.run_date == day, p.stats["user_id"].astext == owner,
        p.step.in_(("tb76.intent." + ANALYZE, "tb76.intent." + REPORT)),
        p.stats.contains({"post_close_bar_recovery": True}),
    ).order_by(p.started_at.desc(), p.id)).all()
    return [cast("Row[tuple[uuid.UUID, str, str, dict[str, Any]]]", row) for row in rows]


def reconcile_post_close_bar_recovery(
    settings: Settings, engine: Engine, redis_client: Redis, *, now: dt.datetime | None = None,
    user_id: str | None = None,
) -> int:
    """Publish pending intents after commit and repair a lost trigger from visible bars."""
    from app.workers.jobs import enqueue_daily_task

    now = now if now is not None else _phase_now()
    local = now.astimezone(BEIJING)
    day = local.date()
    if not ANALYZE_AS_OF < local.time() < BACKFILL_LATEST_START:
        return 0
    with engine.connect() as conn:
        is_open = select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        if not conn.scalar(is_open):
            return 0
        query = select(users.c.id).where(users.c.status == "approved").order_by(users.c.id)
        if user_id is not None:
            query = query.where(users.c.id == uuid.UUID(user_id))
        owners = conn.scalars(query).all()
    count = 0
    for owner in owners:
        uid = str(owner)
        with engine.begin() as conn:
            _intent_lock(conn, day, uid)
            intents = _recovery_intents(conn, day, uid)
            if not any(row.status == "running" for row in intents):
                watermark = _recovery_watermark(conn, owner, day, now)
                if watermark is None or any(
                    row.step == "tb76.intent." + REPORT
                    and row.status in {"partial", "ok"}
                    and row.stats["bar_watermark"] >= watermark
                    for row in intents
                ):
                    continue
                for task in (ANALYZE, REPORT):
                    _write_intent(conn, task, day, now, user_id=uid, bar_watermark=watermark)
        # A separate transaction ensures queue publication cannot precede the durable intents.
        with engine.begin() as conn:
            _intent_lock(conn, day, uid)
            intents = _recovery_intents(conn, day, uid)
            pending = {row.step: row for row in intents if row.status == "running"}
            for task in (ANALYZE, REPORT):
                if (intent := pending.get("tb76.intent." + task)) is None:
                    continue
                p = pipeline_runs.c
                active = conn.scalar(select(p.id).where(
                    p.step == "tb76." + task, p.run_date == day, p.status == "running",
                    p.stats["user_id"].astext == uid,
                    p.started_at >= now - dt.timedelta(hours=1),
                ).limit(1))
                key = f"tb76:post_close_push:{day}:{uid}:{intent.id}"
                if active is None and not redis_client.exists(key):
                    enqueue_daily_task(
                        redis_client, task, trade_date=str(day), user_id=uid,
                        post_close_bar_recovery=True,
                    )
                    redis_client.set(key, 1, ex=120)
                    count += 1
                break
    return count


def finish_failed_recovery_analysis(
    settings: Settings, trade_date: str, user_id: str | None,
) -> None:
    if not user_id:
        return
    from app.workers.jobs import _engine

    day = dt.date.fromisoformat(trade_date)
    with _engine(settings).begin() as conn:
        _intent_lock(conn, day, user_id)
        p = pipeline_runs.c
        conn.execute(update(pipeline_runs).where(
            p.step == "tb76.intent." + ANALYZE, p.run_date == day, p.status == "running",
            p.stats["user_id"].astext == user_id,
            p.stats.contains({"post_close_bar_recovery": True}),
        ).values(
            status="failed", finished_at=_phase_now(), error="daily_analysis_retries_exhausted",
        ))
