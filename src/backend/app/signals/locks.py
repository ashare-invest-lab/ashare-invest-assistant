"""Transaction lock order shared by candidate admission, archive and draft writes."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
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

from app.db.tables.accounts import accounts
from app.db.tables.market import securities
from app.db.tables.realtime import suggestion_threads, suggestions
from app.db.tables.signals import (
    candidate_signals,
    non_executable_reasons,
    plan_drafts,
    user_restrictions,
)
from app.db.tables.strategy import strategies, strategy_instances, strategy_versions
from app.db.tables.users import users

LOCK_BATCH = 128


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
    owner: uuid.UUID,
    codes: Collection[str],
    instances: Iterable[uuid.UUID],
    *,
    versions: Iterable[uuid.UUID] = (),
    archive: bool = False,
    draft_ids: Collection[uuid.UUID] = (),
    locked_instance_ids: set[uuid.UUID] | None = None,
) -> set[str]:
    """Return locked security codes and optionally collect the instance PKs locked here."""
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
