"""T-B202 PIT and restriction-concurrency checks with synthetic rows only."""

from __future__ import annotations

import datetime as dt
import inspect
import uuid
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

from app.api.v1 import restrictions
from app.db.tables.signals import (
    candidate_signals,
    non_executable_reasons,
    user_restrictions,
)
from app.signals import service
from sqlalchemy import Update, and_, or_, select, tuple_

from tests.backend.restriction_fakes import RecheckConnection, Row

USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
BASE = dt.datetime(2026, 11, 21, 12, tzinfo=dt.UTC)


def _effective_at(
    *,
    created_at: dt.datetime,
    removed_at: dt.datetime | None,
    until: dt.datetime | None,
    candidate_at: dt.datetime,
) -> bool:
    """Evaluate the persisted restriction interval for the PIT boundary table."""
    return (
        created_at <= candidate_at
        and (removed_at is None or removed_at > candidate_at)
        and (until is None or until > candidate_at)
    )


def test_pit_boundaries_keep_history_at_candidate_time() -> None:
    created_at = BASE
    assert not _effective_at(
        created_at=created_at,
        removed_at=None,
        until=None,
        candidate_at=BASE - dt.timedelta(seconds=1),
    )
    assert _effective_at(
        created_at=created_at,
        removed_at=BASE + dt.timedelta(hours=1),
        until=None,
        candidate_at=BASE + dt.timedelta(minutes=1),
    )
    assert not _effective_at(
        created_at=created_at,
        removed_at=BASE + dt.timedelta(minutes=1),
        until=None,
        candidate_at=BASE + dt.timedelta(minutes=1),
    )
    assert not _effective_at(
        created_at=created_at,
        removed_at=None,
        until=BASE + dt.timedelta(minutes=1),
        candidate_at=BASE + dt.timedelta(minutes=1),
    )

    source = inspect.getsource(service.write_candidate)
    assert "user_restrictions.c.created_at <= content.created_at" in source
    assert "user_restrictions.c.removed_at > content.created_at" in source
    assert "restriction.until <= content.created_at" in source


def test_delete_and_recheck_paths_use_row_locks(monkeypatch) -> None:
    target = Row(
        id=uuid.uuid4(),
        user_id=USER_ID,
        kind="blocklist",
        target_type="security",
        target_id="999991.SH",
        reason="synthetic",
        until=None,
        removed_at=None,
        created_at=BASE - dt.timedelta(hours=1),
    )
    other = Row(**(vars(target) | {"id": uuid.uuid4()}))
    conn = RecheckConnection(USER_ID, [target, other], [], [])
    monkeypatch.setattr(restrictions, "_target_name", lambda *args: "虚构证券")
    restrictions.delete_restriction(
        target.id,
        SimpleNamespace(user_id=USER_ID),
        SimpleNamespace(begin=lambda: nullcontext(conn)),
    )
    assert (
        conn.statements[0].text
        == "SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"
    )
    assert conn.statements[1].text == "SAVEPOINT scope_discovery"
    writes = [i for i, stmt in enumerate(conn.statements) if isinstance(stmt, Update)]
    assert len(writes) == 1
    u = user_restrictions.c
    read = select(user_restrictions).where(u.user_id == USER_ID, u.id == target.id)
    lock = (
        select(u.id)
        .where(tuple_(u.id).in_(sorted([(target.id,), (other.id,)])))
        .order_by(u.id)
        .with_for_update(of=user_restrictions)
    )
    # Both the deleted row and the remaining active restriction are locked before the re-read and write.
    before_write = conn.statements[: writes[0]]
    reads = [i for i, stmt in enumerate(before_write) if stmt.compare(read)]
    locks = [i for i, stmt in enumerate(before_write) if stmt.compare(lock)]
    assert len(reads) == 2 and len(locks) == 1
    assert reads[0] < locks[0] < reads[1]

    recheck_source = inspect.getsource(service.recheck_restriction)
    assert "select(signals)" in recheck_source
    assert (
        ".with_for_update()"
        in recheck_source[recheck_source.index("select(signals)") :]
    )


def test_no_matching_candidate_leaves_other_reasons_untouched() -> None:
    restriction = Row(
        user_id=USER_ID,
        removed_at=None,
        id=uuid.uuid4(),
        kind="blocklist",
        target_type="security",
        target_id="600000.SH",
        created_at=BASE - dt.timedelta(hours=1),
        until=None,
    )
    connection = RecheckConnection(USER_ID, [restriction], [], [])

    released, remaining, gaps = service.recheck_restriction(
        connection,
        user_id=USER_ID,
        restriction=restriction,
        at=BASE,
    )

    assert released == []
    assert remaining == []
    assert gaps == []
    u, s, r = user_restrictions.c, candidate_signals.c, non_executable_reasons.c
    reads = [
        select(user_restrictions).where(u.user_id == USER_ID, u.id == restriction.id),
        select(u.id)
        .where(
            u.user_id == USER_ID, or_(u.id == restriction.id, u.removed_at.is_(None))
        )
        .order_by(u.id),
        select(candidate_signals)
        .where(
            s.user_id == USER_ID,
            s.created_at < BASE,
            s.created_at >= restriction.created_at,
            s.security_code == restriction.target_id,
        )
        .order_by(s.id, s.created_at),
        select(s.id, s.created_at)
        .where(s.user_id == USER_ID, s.id.in_([]))
        .order_by(s.id, s.created_at),
        select(r.id)
        .where(
            r.user_id == USER_ID,
            or_(r.id.in_([]), and_(r.signal_id.in_([]), r.status == "active")),
        )
        .order_by(r.id),
    ]
    lock = (
        select(u.id)
        .where(tuple_(u.id).in_([(restriction.id,)]))
        .order_by(u.id)
        .with_for_update(of=user_restrictions)
    )
    owner_lock, savepoint, *queries, release = connection.statements
    assert (
        owner_lock.text == "SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"
    )
    assert savepoint.text == "SAVEPOINT scope_discovery"
    assert release.text == "RELEASE SAVEPOINT scope_discovery"
    for actual, expected in zip(queries, [*reads, lock, *reads], strict=True):
        assert actual.compare(expected)


def _recheck_fixture(
    *,
    candidate_at: dt.datetime,
    restriction_a: Any,
    signal_id: uuid.UUID,
) -> tuple[Any, Any]:
    candidate = SimpleNamespace(
        id=signal_id,
        user_id=USER_ID,
        security_code=restriction_a.target_id,
        instance_id=None,
        strategy_version_id=None,
        created_at=candidate_at,
    )
    reason = Row(
        id=uuid.uuid4(),
        signal_id=signal_id,
        user_id=USER_ID,
        code="BLOCKLISTED",
        status="active",
    )
    candidate.state = "blocked"
    return candidate, reason


def test_recheck_releases_after_later_restriction_was_deleted() -> None:
    created_a = BASE - dt.timedelta(hours=2)
    created_b = BASE - dt.timedelta(hours=1)
    candidate_at = BASE
    restriction_a = Row(
        user_id=USER_ID,
        id=uuid.uuid4(),
        kind="blocklist",
        target_type="security",
        target_id="600000.SH",
        created_at=created_a,
        until=None,
        removed_at=None,
    )
    restriction_b = Row(
        user_id=USER_ID,
        id=uuid.uuid4(),
        kind="blocklist",
        target_type="security",
        target_id="600000.SH",
        created_at=created_b,
        until=None,
        removed_at=None,
    )
    signal_id = uuid.uuid4()
    candidate, reason = _recheck_fixture(
        candidate_at=candidate_at,
        restriction_a=restriction_a,
        signal_id=signal_id,
    )

    first_connection = RecheckConnection(
        USER_ID, [restriction_b, restriction_a], [candidate], [reason]
    )
    released, remaining, gaps = service.recheck_restriction(
        first_connection,
        user_id=USER_ID,
        restriction=restriction_b,
        at=BASE + dt.timedelta(hours=1),
    )
    assert released == []
    assert remaining == [reason.id]
    assert gaps == []

    restriction_b.removed_at = BASE + dt.timedelta(hours=1)
    second_connection = RecheckConnection(
        USER_ID, [restriction_a, restriction_b], [candidate], [reason]
    )
    released, remaining, gaps = service.recheck_restriction(
        second_connection,
        user_id=USER_ID,
        restriction=restriction_a,
        at=BASE + dt.timedelta(hours=2),
    )
    assert released == [reason.id]
    assert remaining == []
    assert gaps == []


def test_recheck_keeps_reason_for_prior_active_restriction() -> None:
    created_a = BASE - dt.timedelta(hours=2)
    restriction_a = Row(
        user_id=USER_ID,
        id=uuid.uuid4(),
        kind="blocklist",
        target_type="security",
        target_id="600000.SH",
        created_at=created_a,
        until=None,
        removed_at=None,
    )
    restriction_b = Row(
        user_id=USER_ID,
        id=uuid.uuid4(),
        kind="blocklist",
        target_type="security",
        target_id="600000.SH",
        created_at=BASE - dt.timedelta(hours=1),
        until=None,
        removed_at=None,
    )
    signal_id = uuid.uuid4()
    candidate, reason = _recheck_fixture(
        candidate_at=BASE,
        restriction_a=restriction_a,
        signal_id=signal_id,
    )
    connection = RecheckConnection(
        USER_ID, [restriction_a, restriction_b], [candidate], [reason]
    )

    released, remaining, gaps = service.recheck_restriction(
        connection,
        user_id=USER_ID,
        restriction=restriction_a,
        at=BASE + dt.timedelta(hours=1),
    )

    assert released == []
    assert remaining == [reason.id]
    assert gaps == []
