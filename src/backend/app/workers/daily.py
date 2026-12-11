"""T-B76 durable DB progress behind the existing Redis worker, without vendor IO."""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Connection, Row, insert, select, text, true, update

from app.aggregates.service import select_account
from app.api.v1.portfolio import _account, _Pos
from app.config import Settings
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.db.tables.reviews import data_snapshots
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
    DailySource,
    build_owned_snapshot,
    daily_bars_ready,
    prepare_owned_snapshot,
    store_owned_snapshot,
    visible_final_bar_times,
)
from app.replay.baseline import VERSION, manifest_hash, require_isolated
from app.reports.service import DAILY_BAR_GAP_PREFIXES, build, canonical, covered, latest
from app.risk.events import lock_risk
from app.signals.locks import LockScope, ScopeChangedError, discover_before_write, prelock
from app.signals.service import candidate_inputs_scope
from app.strategy.runtime import runnable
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
BEIJING = dt.timezone(dt.timedelta(hours=8))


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
        if not runnable(version.lifecycle, role):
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
                lots=instrument.get("lots", []),
                entry=instrument.get("entry"),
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


def _phase_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _session_date(instant: dt.datetime) -> dt.date:
    return instant.astimezone(BEIJING).date()


def phase(
    settings: Settings, phase: str, trade_date: str, user_id: str | None = None, *,
    post_close_bar_recovery: bool = False,
) -> int:
    import json

    from app.workers.jobs import _engine

    date = dt.date.fromisoformat(trade_date)
    if phase not in (ANALYZE, REPORT):
        raise ValueError("unknown_daily_phase")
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
                        pipeline_runs.c.stats["user_id"].astext == user_id,
                    )
                    .values(status="skipped", finished_at=start, error="daily_date_expired")
                )
                conn.commit()
                return 0
            if not covered(conn, date):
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
                    pipeline_runs.c.stats["user_id"].astext == user_id if user_id else true(),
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
            owners = conn.execute(
                select(users.c.id, users.c.role)
                .where(
                    users.c.status == "approved",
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
                    if phase == ANALYZE:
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


def recover_task(settings: Settings, user_id: str | None = None) -> int:
    from app.workers.jobs import _engine, _redis, enqueue_daily_task

    now = _phase_now()
    cutoff = now - dt.timedelta(hours=1)
    engine = _engine(settings)
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                pipeline_runs.c.id,
                pipeline_runs.c.step,
                pipeline_runs.c.run_date,
                pipeline_runs.c.stats,
            )
            .where(
                pipeline_runs.c.step.in_(
                    [
                        "tb76." + ANALYZE,
                        "tb76." + REPORT,
                        "tb76.intent." + ANALYZE,
                        "tb76.intent." + REPORT,
                    ]
                ),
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
            if recovery:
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
