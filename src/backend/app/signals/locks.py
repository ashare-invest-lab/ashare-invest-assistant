"""Transaction lock order shared by candidate admission, archive and draft writes."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import (
    Connection,
    Row,
    Select,
    String,
    Table,
    and_,
    any_,
    cast,
    or_,
    select,
    text,
    tuple_,
)

from app.common.errors import AppError, ErrorCode
from app.db.tables.accounts import accounts
from app.db.tables.licences import user_data_licences
from app.db.tables.market import securities
from app.db.tables.notify import notifications
from app.db.tables.realtime import signal_events, suggestion_threads, suggestions
from app.db.tables.research import action_plans, alert_rules, plan_conditions
from app.db.tables.reviews import data_snapshots
from app.db.tables.signals import (
    candidate_signals,
    non_executable_reasons,
    plan_drafts,
    user_restrictions,
)
from app.db.tables.strategy import (
    engine_policies,
    market_rule_versions,
    strategies,
    strategy_instances,
    strategy_versions,
)
from app.db.tables.users import users

LOCK_BATCH = 128


STAGES = (
    users,
    securities,
    strategy_instances,
    accounts,
    strategy_versions,
    strategies,
    action_plans,
    user_restrictions,
    candidate_signals,
    non_executable_reasons,
    suggestion_threads,
    suggestions,
    plan_drafts,
    plan_conditions,
    alert_rules,
    data_snapshots,
    engine_policies,
    signal_events,
    notifications,
    user_data_licences,
    market_rule_versions,
)
KEY_SHARE = (
    plan_conditions, alert_rules, data_snapshots, engine_policies, signal_events,
    user_data_licences, market_rule_versions,
)
SHARED = (users, securities, strategy_versions, strategies)


class ScopeUnstableError(AppError):
    def __init__(self) -> None:
        super().__init__(ErrorCode.MAINTENANCE, details={"issue": "scope_unstable"})


class ScopeChangedError(Exception):
    """Only discovery/verification may request another attempt."""


_discovering: ContextVar[Connection | None] = ContextVar("scope_discovery", default=None)


def discover_before_write[T](conn: Connection, attempt: Callable[[], T]) -> T:
    if _discovering.get() is conn:
        # Only the outer planner retries. Any invalidated nested input restarts the whole batch.
        return attempt()
    token = _discovering.set(conn)
    try:
        for _ in range(3):
            conn.execute(text("SAVEPOINT scope_discovery"))
            try:
                result = attempt()
            except ScopeChangedError:
                conn.execute(text("ROLLBACK TO SAVEPOINT scope_discovery"))
                conn.execute(text("RELEASE SAVEPOINT scope_discovery"))
                continue
            except BaseException:
                if not conn.invalidated:
                    conn.execute(text("ROLLBACK TO SAVEPOINT scope_discovery"))
                    conn.execute(text("RELEASE SAVEPOINT scope_discovery"))
                raise
            conn.execute(text("RELEASE SAVEPOINT scope_discovery"))
            return result
        raise ScopeUnstableError
    finally:
        _discovering.reset(token)


@dataclass
class LockScope:
    keys: dict[Table, set[tuple[Any, ...]]] = field(default_factory=dict)
    # Dependencies which may change without changing the set of physical keys.
    bindings: list[object] = field(default_factory=list)

    def include(self, conn: Connection, table: Table, query: Select[Any]) -> None:
        pk = list(table.primary_key)
        rows = conn.execute(query.with_only_columns(*pk).order_by(None).order_by(*pk))
        self.keys.setdefault(table, set()).update(tuple(row) for row in rows)

    def acquire(self, conn: Connection) -> None:
        for table in STAGES:
            keys = sorted(self.keys.get(table, ()))
            pk = list(table.primary_key)
            for start in range(0, len(keys), LOCK_BATCH):
                batch = keys[start : start + LOCK_BATCH]
                rows = conn.execute(
                    select(*pk)
                    .where(tuple_(*pk).in_(batch))
                    .order_by(*pk)
                    .with_for_update(
                        of=table,
                        read=table in SHARED or table in KEY_SHARE,
                        key_share=table in KEY_SHARE,
                    )
                )
                if [tuple(row) for row in rows] != batch:
                    raise ScopeChangedError

    def candidates(
        self,
        conn: Connection,
        owner: uuid.UUID,
        ids: Collection[uuid.UUID],
        *,
        drafts: Collection[uuid.UUID] = (),
        extra_reasons: Collection[uuid.UUID] = (),
    ) -> None:
        s, r, d = candidate_signals.c, non_executable_reasons.c, plan_drafts.c
        self.include(
            conn,
            candidate_signals,
            select(candidate_signals).where(
                s.user_id == owner,
                s.id.in_(ids),
            ),
        )
        self.include(
            conn,
            non_executable_reasons,
            select(non_executable_reasons).where(
                r.user_id == owner,
                or_(r.id.in_(extra_reasons), and_(r.signal_id.in_(ids), r.status == "active")),
            ),
        )
        if drafts:
            pending = (
                select(d.id)
                .where(
                    d.user_id == owner, d.status == "pending", d.signal_ids.op("&&")(list(drafts))
                )
                .order_by(d.id)
            )
            pending_ids = set(conn.scalars(pending))
            if not pending_ids:
                return
            from app.signals.service import _draft_ids, _unconsumed_interruptions

            candidates = conn.execute(
                select(candidate_signals)
                .where(s.user_id == owner, s.id.in_(drafts), s.state.in_(["blocked", "drafted"]))
                .order_by(s.id, s.created_at)
            )
            original: dict[uuid.UUID, set[uuid.UUID]] = {}
            entering: set[uuid.UUID] = set()
            for candidate in candidates:
                row = candidate._mapping
                if row["state"] == "drafted":
                    entering.add(row["id"])
                    continue
                marks = _unconsumed_interruptions(conn, candidate)
                if len(marks) == 1 and marks[0]._mapping["at"] == row["state_changed_at"]:
                    for draft_id in _draft_ids(marks[0]._mapping["detail"]["pending_draft_ids"]):
                        original.setdefault(draft_id, set()).add(row["id"])
            for draft in conn.execute(select(d.id, d.signal_ids).where(d.id.in_(pending_ids))):
                identifier = draft._mapping["id"]
                if (entering | original.get(identifier, set())).intersection(
                    draft._mapping["signal_ids"]
                ):
                    self.keys.setdefault(plan_drafts, set()).add((identifier,))

    def snapshots(self, conn: Connection, owner: uuid.UUID, ids: Collection[uuid.UUID]) -> None:
        if ids:
            self.include(
                conn,
                data_snapshots,
                select(data_snapshots).where(
                    data_snapshots.c.user_id == owner, data_snapshots.c.id.in_(ids)
                ),
            )

    def reason_snapshots(
        self, conn: Connection, owner: uuid.UUID, ids: Collection[uuid.UUID]
    ) -> None:
        if ids:
            s = candidate_signals.c
            self.include(
                conn,
                data_snapshots,
                select(data_snapshots).where(
                    data_snapshots.c.user_id == owner,
                    data_snapshots.c.id.in_(
                        select(s.snapshot_id).where(s.user_id == owner, s.id.in_(ids))
                    ),
                ),
            )

    def parents(
        self,
        conn: Connection,
        owner: uuid.UUID,
        codes: Collection[str],
        instance_ids: Collection[uuid.UUID],
        *,
        versions: Collection[uuid.UUID] = (),
        account_ids: Collection[uuid.UUID] = (),
    ) -> None:
        self.include(conn, users, select(users).where(users.c.id == owner))
        self.include(conn, securities, select(securities).where(securities.c.code.in_(codes)))
        i = strategy_instances.c
        instances = conn.execute(
            select(
                i.id,
                i.account_id,
                i.strategy_version_id,
                i.derived_strategy_version_id,
                i.status,
                i.scope,
                i.security_code,
            )
            .where(i.user_id == owner, i.id.in_(instance_ids))
            .order_by(i.id)
        ).all()
        self.bindings.append(instances)
        self.keys.setdefault(strategy_instances, set()).update(
            (row._mapping["id"],) for row in instances
        )
        self.include(
            conn,
            accounts,
            select(accounts).where(
                accounts.c.user_id == owner,
                accounts.c.id.in_(
                    set(account_ids) | {row._mapping["account_id"] for row in instances}
                ),
            ),
        )
        version_ids = set(versions) | {
            row._mapping["derived_strategy_version_id"] or row._mapping["strategy_version_id"]
            for row in instances
        }
        owned = (
            select(strategy_versions)
            .join(strategies, strategies.c.id == strategy_versions.c.strategy_id)
            .where(
                strategy_versions.c.id.in_(version_ids),
                or_(strategies.c.owner_user_id == owner, strategies.c.owner_user_id.is_(None)),
            )
        )
        self.include(conn, strategy_versions, owned)
        self.include(
            conn,
            strategies,
            select(strategies).where(
                strategies.c.id.in_(owned.with_only_columns(strategy_versions.c.strategy_id))
            ),
        )

    def archive_heads(self, conn: Connection, owner: uuid.UUID, codes: Collection[str]) -> None:
        t = suggestion_threads.c
        rows = conn.execute(
            select(t.id, t.current_suggestion_id)
            .where(t.user_id == owner, t.security_code.in_(codes))
            .order_by(t.id)
        ).all()
        self.bindings.append(rows)
        self.keys.setdefault(suggestion_threads, set()).update((r._mapping["id"],) for r in rows)
        self.include(
            conn,
            suggestions,
            select(suggestions).where(
                suggestions.c.user_id == owner,
                suggestions.c.id.in_([r._mapping["current_suggestion_id"] for r in rows]),
            ),
        )


def verified[T](conn: Connection, discover: Callable[[LockScope], T]) -> T:
    """Only the transaction entry point discovers. Nested writers consume its locked input."""

    def attempt() -> T:
        before = LockScope()
        discover(before)
        before.acquire(conn)
        after = LockScope()
        result = discover(after)
        if before != after:
            raise ScopeChangedError
        return result

    return discover_before_write(conn, attempt)


def owner_lock(conn: Connection, owner: uuid.UUID) -> None:
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"), {"owner": str(owner)}
    )


def lock_rows(conn: Connection, table: Table, query: Select[Any]) -> list[Row[Any]]:
    """Discover primary keys, then lock bounded groups in database PK order."""
    pk = list(table.primary_key)
    keys = conn.execute(query.with_only_columns(*pk).order_by(*pk)).all()

    locked: list[Row[Any]] = []
    shared = table in (users, securities, strategies, strategy_versions)
    for start in range(0, len(keys), LOCK_BATCH):
        group = keys[start : start + LOCK_BATCH]
        group_query = (
            query.with_only_columns(*pk)
            .where(tuple_(*pk).in_([tuple(key) for key in group]))
            .order_by(*pk)
            .with_for_update(of=table, read=shared)
        )
        locked.extend(conn.execute(group_query))
    return locked


def lock_restrictions(conn: Connection, owner: uuid.UUID) -> None:
    lock_rows(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            user_restrictions.c.user_id == owner,
            user_restrictions.c.removed_at.is_(None),
        ),
    )


def lock_signal_rows(
    conn: Connection, owner: uuid.UUID, ids: Collection[uuid.UUID] | Select[Any]
) -> None:
    lock_rows(
        conn,
        candidate_signals,
        select(candidate_signals).where(
            candidate_signals.c.user_id == owner,
            candidate_signals.c.id.in_(ids),
        ),
    )
    lock_rows(
        conn,
        non_executable_reasons,
        select(non_executable_reasons).where(
            non_executable_reasons.c.user_id == owner,
            non_executable_reasons.c.signal_id.in_(ids),
            non_executable_reasons.c.status == "active",
        ),
    )


def prelock(
    conn: Connection,
    owner: uuid.UUID | LockScope,
    codes: Collection[str] = (),
    instances: Iterable[uuid.UUID] = (),
    *,
    versions: Iterable[uuid.UUID] = (),
    archive: bool = False,
    draft_ids: Collection[uuid.UUID] = (),
    locked_instance_ids: set[uuid.UUID] | None = None,
) -> set[str]:
    """Return locked security codes and optionally collect the instance PKs locked here."""
    if isinstance(owner, LockScope):
        owner.acquire(conn)
        return {key[0] for key in owner.keys.get(securities, ())}
    lock_rows(conn, users, select(users).where(users.c.id == owner))
    locked_securities = lock_rows(
        conn, securities, select(securities).where(securities.c.code.in_(codes))
    )
    instance_query = select(strategy_instances).where(
        strategy_instances.c.user_id == owner, strategy_instances.c.id.in_(set(instances))
    )
    locked = lock_rows(conn, strategy_instances, instance_query)
    if locked_instance_ids is not None:
        actual_ids = {row.id for row in locked}
        locked_instance_ids.update(actual_ids)
        instance_query = instance_query.where(strategy_instances.c.id.in_(actual_ids))
    bindings = conn.execute(instance_query).all()
    lock_rows(
        conn,
        accounts,
        select(accounts).where(
            accounts.c.user_id == owner, accounts.c.id.in_({i.account_id for i in bindings})
        ),
    )
    version_ids = set(versions) | {
        i.derived_strategy_version_id or i.strategy_version_id for i in bindings
    }
    owned_versions = (
        select(strategy_versions)
        .join(strategies, strategies.c.id == strategy_versions.c.strategy_id)
        .where(
            strategy_versions.c.id.in_(version_ids),
            or_(strategies.c.owner_user_id == owner, strategies.c.owner_user_id.is_(None)),
        )
    )
    lock_rows(conn, strategy_versions, owned_versions)
    lock_rows(
        conn,
        strategies,
        select(strategies).where(
            strategies.c.id.in_(owned_versions.with_only_columns(strategy_versions.c.strategy_id))
        ),
    )

    scoped = select(candidate_signals).where(
        candidate_signals.c.user_id == owner, candidate_signals.c.security_code.in_(codes)
    )
    peer_instances = scoped.with_only_columns(cast(candidate_signals.c.instance_id, String))
    peer_versions = scoped.with_only_columns(candidate_signals.c.strategy_version_id)
    strategy_targets = select(cast(strategy_versions.c.strategy_id, String)).where(
        or_(strategy_versions.c.id.in_(peer_versions), strategy_versions.c.id.in_(version_ids))
    )
    r = user_restrictions.c
    lock_rows(
        conn,
        user_restrictions,
        select(user_restrictions).where(
            r.user_id == owner,
            r.removed_at.is_(None),
            or_(
                and_(r.target_type == "security", r.target_id.in_(codes)),
                and_(
                    r.target_type == "instance",
                    or_(
                        r.target_id.in_(peer_instances),
                        r.target_id.in_([str(i.id) for i in bindings]),
                    ),
                ),
                and_(r.target_type == "strategy", r.target_id.in_(strategy_targets)),
            ),
        ),
    )
    ids = scoped.with_only_columns(candidate_signals.c.id)
    lock_signal_rows(conn, owner, ids)
    if archive:
        threads = select(suggestion_threads).where(
            suggestion_threads.c.user_id == owner, suggestion_threads.c.security_code.in_(codes)
        )
        lock_rows(conn, suggestion_threads, threads)
        lock_rows(
            conn,
            suggestions,
            select(suggestions).where(
                suggestions.c.user_id == owner,
                suggestions.c.id.in_(
                    threads.with_only_columns(suggestion_threads.c.current_suggestion_id)
                ),
            ),
        )
    lock_rows(
        conn,
        plan_drafts,
        select(plan_drafts).where(
            plan_drafts.c.user_id == owner,
            or_(
                plan_drafts.c.id.in_(draft_ids),
                (plan_drafts.c.status == "pending")
                & scoped.where(candidate_signals.c.id == any_(plan_drafts.c.signal_ids)).exists(),
            ),
        ),
    )
    return {row.code for row in locked_securities}
