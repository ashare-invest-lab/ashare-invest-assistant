"""Worker-side durable daily-bar intents. No HTTP, vault or Redis dependency."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TypedDict, TypeGuard

from sqlalchemy import Connection, Insert, event, insert, select, text, update
from sqlalchemy.engine import ExecutionContext

from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.ingest import daily_bars as ingest
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata.daily_bars import _approved_owners, _empty_stats, _record_run

GrantReader = Callable[[uuid.UUID], ingest.DailyBarsGrant | None]
RECOVERY_APPROVED_AT: ContextVar[dt.datetime | None] = ContextVar(
    "RECOVERY_APPROVED_AT", default=None,
)
_CALL_CAP_TAG = re.compile(r"[A-Z0-9][A-Z0-9_-]{0,31}")
#: BE-RETRY-UNCERTAIN-1209：单股单日单笔的重试意图带这个作用域前缀和一块 ``retry`` 审计。
RETRY_PREFIX = "retry-"


class CallCap(TypedDict):
    tag: str
    max_calls: int


def codes_key(codes: Sequence[str]) -> str:
    """Identity of an ordered list, as stored on the outbox and its continuations."""
    return ":codes=" + hashlib.sha256(",".join(codes).encode()).hexdigest()[:16]


def parse_call_cap(value: object) -> CallCap:
    if isinstance(value, dict):
        tag, cap = value.get("tag"), value.get("max_calls")
        if isinstance(tag, str) and type(cap) is int and cap >= 1:
            try:
                return {"tag": str(uuid.UUID(tag)), "max_calls": cap}
            except ValueError:
                if _CALL_CAP_TAG.fullmatch(tag):
                    return {"tag": tag, "max_calls": cap}
    raise ValueError("call_cap requires a valid tag and a positive integer max_calls")


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def parse_recovery_approved_at(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value)
        return stamp.astimezone(dt.UTC) if stamp.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


@contextmanager
def _guard_delivery_writes(conn: Connection, universe: str | None) -> Iterator[None]:
    from app.marketdata.daily_bars import DELIVERY_DAY, DeliveryExpiredError

    expected = DELIVERY_DAY.get() if universe is not None else None
    if expected is None:
        yield
        return

    def check_delivery_day(
        _conn: Connection, _cursor: object, _sql: str, _parameters: object,
        context: ExecutionContext, _executemany: bool,
    ) -> None:
        if not context.isinsert or context.compiled is None:
            return
        stmt = context.compiled.statement
        if (
            isinstance(stmt, Insert)
            and stmt.table in (pipeline_runs, outbox)
            and utcnow().astimezone(BEIJING).date() != expected
        ):
            raise DeliveryExpiredError

    # Both enqueue and _record_run use Core INSERTs on this connection.
    event.listen(conn, "before_cursor_execute", check_delivery_day)
    try:
        yield
    finally:
        event.remove(conn, "before_cursor_execute", check_delivery_day)


def batch_budget(batch_kind: str) -> ingest.DailyBarsBudget:
    if batch_kind not in {"daily", "backfill"}:
        raise ValueError("invalid daily-bar batch kind")
    limit = (
        ingest.DAILY_BARS_BACKFILL_BATCH_LIMIT
        if batch_kind == "backfill"
        else ingest.DAILY_BARS_BATCH_LIMIT
    )
    return ingest.daily_bars_batch_budget(limit, batch_kind)


def valid_grant(
    grant: object, owner: uuid.UUID, now: dt.datetime
) -> TypeGuard[ingest.DailyBarsGrant]:
    return bool(
        isinstance(grant, ingest.DailyBarsGrant)
        and grant.user_id == owner
        and isinstance(grant.licence_id, uuid.UUID)
        and isinstance(grant.receipt_id, uuid.UUID)
        and grant.digest
        and grant.start.tzinfo is not None
        and grant.end.tzinfo is not None
        and grant.start <= now < grant.end
    )


def lock_listed(conn: Connection, owner: uuid.UUID, day: dt.date, window: int | None) -> None:
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:chain, 0))"),
                 {"chain": f"{owner}:{day}:{window}:backfill:listed_sh_sz"})


def enqueue(
    conn: Connection,
    *,
    trade_date: dt.date,
    user_id: uuid.UUID | None = None,
    window_trading_days: int | None = None,
    batch_kind: str = "daily",
    batch_seq: int = 0,
    grant_reader: GrantReader | None = None,
    now: dt.datetime | None = None,
    codes: Sequence[str] | None = None,
    universe: str | None = None,
    remaining: Sequence[list[str]] | None = None,
    auto_cap: int | None = None,
    multiday: str | None = None,
    history_expires_at: dt.datetime | None = None,
    recovery: str | None = None,
    approval: dict[str, object] | None = None,
    call_cap: CallCap | None = None,
    retry: Mapping[str, object] | None = None,
    b1_retry: bool = False,
) -> int:
    with _guard_delivery_writes(conn, universe):
        return _enqueue(
            conn, trade_date=trade_date, user_id=user_id,
            window_trading_days=window_trading_days, batch_kind=batch_kind,
            batch_seq=batch_seq, grant_reader=grant_reader, now=now, codes=codes,
            universe=universe, remaining=remaining,
            recovery=recovery, approval=approval, auto_cap=auto_cap, call_cap=call_cap,
            multiday=multiday, history_expires_at=history_expires_at, retry=retry,
            b1_retry=b1_retry,
        )


def _enqueue(
    conn: Connection,
    *,
    trade_date: dt.date,
    user_id: uuid.UUID | None = None,
    window_trading_days: int | None = None,
    batch_kind: str = "daily",
    batch_seq: int = 0,
    grant_reader: GrantReader | None = None,
    now: dt.datetime | None = None,
    codes: Sequence[str] | None = None,
    universe: str | None = None,
    remaining: Sequence[list[str]] | None = None,
    auto_cap: int | None = None,
    multiday: str | None = None,
    history_expires_at: dt.datetime | None = None,
    recovery: str | None = None,
    approval: dict[str, object] | None = None,
    call_cap: CallCap | None = None,
    retry: Mapping[str, object] | None = None,
    b1_retry: bool = False,
) -> int:
    """Commit intent and its pipeline row together; DB is the durable queue.

    Budget is checked before receipt access. Callers own the transaction. A repeated
    intent returns the existing item without creating an orphan running pipeline row.
    """
    if b1_retry and (
        batch_kind != "daily" or batch_seq != 1 or window_trading_days is not None
        or user_id is None or codes is None or len(codes) != 1
        or universe is not None or remaining is not None or call_cap is not None
    ):
        raise ValueError("B1 retry requires a single personal daily code")
    if auto_cap is not None and (
        type(auto_cap) is not int or auto_cap < 1 or user_id is None
        or recovery is not None or call_cap is not None
        or batch_kind != "backfill" or window_trading_days != 1
        or universe is not None or codes is None or len(codes) != 1 or batch_seq != 0
    ):
        raise ValueError("automatic gapfill requires one code, one day and a backfill batch")
    if recovery is not None and (
        not isinstance(recovery, str) or not recovery or batch_kind != "backfill"
        or not codes or universe is not None or window_trading_days != 1
    ):
        raise ValueError("recovery requires a tag, backfill, explicit codes and a one-day window")
    if approval is not None:
        from app.marketdata.daily_bars_recovery import APPROVAL_FIELDS

        if recovery is None or approval.keys() - set(APPROVAL_FIELDS):
            raise ValueError("invalid recovery approval fields")
    if call_cap is not None:
        call_cap = parse_call_cap(call_cap)
        if recovery is not None:
            raise ValueError("call_cap cannot combine with recovery")
    if multiday is not None:
        if (universe is not None or batch_seq != 0 or user_id is None or remaining is not None
                or call_cap is None or call_cap["max_calls"] > 500
                or not re.fullmatch(
                    r"(?:(?:empty|503|retry)-)?[0-9a-f]{64}:[0-9a-f]{64}:[0-9-]{10}", multiday,
                )):
            raise ValueError("invalid multiday scope")
        universe = "multiday_history"
    elif universe == "multiday_history":
        raise ValueError("missing multiday scope")
    if (retry is not None) != (multiday is not None and multiday.startswith(RETRY_PREFIX)):
        raise ValueError("a retry scope and a retry record go together")
    if retry is not None and (
        batch_kind != "backfill" or batch_seq != 0 or codes is None or len(codes) != 1
        or window_trading_days != 1 or remaining is not None or recovery is not None
        or approval is not None or auto_cap is not None or call_cap is None
        or call_cap["max_calls"] != 1
    ):
        raise ValueError("a retry needs one code, one day and a single-call backfill batch")
    if retry is not None and (codes is None or retry.get("code") != codes[0]):
        # The registry slot is (parent, code): the record must name the code it retries.
        raise ValueError("a retry record must name the code of its batch")
    ingest.validate_backfill_universe(
        universe, batch_kind, codes,
        capped_list=call_cap is not None, window_trading_days=window_trading_days,
    )
    if window_trading_days is not None and (
        type(window_trading_days) is not int or window_trading_days <= 0
    ):
        raise ValueError("window_trading_days must be positive")
    if type(batch_seq) is not int or batch_seq < 0:
        raise ValueError("batch_seq must be nonnegative")
    stamp = now if now is not None else utcnow()
    if stamp.tzinfo is None:
        raise ValueError("now must include timezone")
    approved_at = RECOVERY_APPROVED_AT.get() if recovery is not None else None
    unapproved = recovery is not None and approved_at is None
    if approved_at is not None and (
        approved_at > stamp
        or approved_at.astimezone(BEIJING).date() != stamp.astimezone(BEIJING).date()
    ):
        return 0
    suffix = ""
    if codes is not None:
        if (
            not isinstance(codes, Sequence)
            or isinstance(codes, str)
            or not codes
            or any(not isinstance(c, str) or not c for c in codes)
        ):
            raise ValueError("codes must contain nonempty strings")
        codes = sorted(set(codes))
        suffix = codes_key(codes)
        if recovery is not None:
            # Unapproved messages reuse the legacy key to preserve existing rows.
            suffix = f":recover={recovery}"
            if approved_at is not None:
                # Queue redelivery and scheduled wakes keep the original approval identity.
                suffix += f":approved={approved_at.isoformat()}"

    if b1_retry:
        assert codes is not None  # noqa: S101 - checked above.
        suffix = f":b1_slot=1719:codes={codes[0]}"
    if auto_cap is not None:
        suffix += f":auto_gapfill={stamp.astimezone(BEIJING):%Y%m%d}"
    if universe is not None:
        suffix += f":universe={universe}:d={stamp.astimezone(BEIJING):%Y%m%d}"
    if call_cap is not None:
        if multiday is not None:
            suffix += f":md={multiday}:limit={call_cap['max_calls']}"
        suffix += f":call_cap={call_cap['tag']}"
    if not unapproved and batch_budget(batch_kind).kind == "unset":
        _record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="skipped",
            stats=_empty_stats(
                user_id, window_trading_days, issues=["daily_bars_http_budget_unset"]
            ),
        )
        return 0
    owners = [user_id] if user_id is not None else _approved_owners(conn)
    count = 0
    for owner in owners:
        grant = (
            grant_reader(owner)
            if grant_reader is not None
            else ingest.read_daily_bars_grant(now=stamp, user_id=owner)
        )
        if not valid_grant(grant, owner, stamp):
            if unapproved:
                continue
            _record_run(
                conn,
                trade_date,
                owner,
                window_trading_days,
                status="skipped",
                stats=_empty_stats(owner, window_trading_days, issues=["data_licence_unavailable"]),
            )
            continue
        if universe:
            lock_listed(conn, owner, trade_date, window_trading_days)
        key = f"{owner}:{trade_date}:{window_trading_days}:{batch_kind}:{batch_seq}{suffix}"
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('daily_bars_outbox'), hashtext(:key))"),
            {"key": key},
        )
        existing = conn.execute(
            select(outbox).where(outbox.c.idempotency_key == key).with_for_update()
        ).first()
        if existing:
            if (
                not unapproved
                and remaining is not None
                and existing.status == "pending"
                and existing.attempted_at is None
            ):
                run = pipeline_runs.c.id == existing.pipeline_run_id
                stats = conn.scalar(select(pipeline_runs.c.stats).where(run))
                assert stats is not None  # noqa: S101 - existing outbox item references its run.
                allowed = set(map(tuple, stats.get("remaining", remaining)))
                narrowed = [page for page in remaining if tuple(page) in allowed]
                conn.execute(
                    update(pipeline_runs).where(run).values(stats={**stats, "remaining": narrowed})
                )
            continue
        stats = _empty_stats(owner, window_trading_days)
        error = ingest.RECOVERY_STOPPED if unapproved else None
        finished_at = stamp if unapproved else None
        if unapproved:
            stats.update(issues=[ingest.RECOVERY_STOPPED], reserved=0, settled=0)
        if recovery is not None:
            recovery_stats = {
                **(approval or {}), "tag": recovery, "requested_at": stamp.isoformat(),
            }
            if approved_at is not None:
                recovery_stats["approved_at"] = approved_at.isoformat()
            stats["recovery"] = recovery_stats
        if remaining is not None:
            stats["remaining"] = list(remaining)
        if auto_cap is not None:
            from app.ingest.daily_bars_gapfill import DailyGap

            assert codes is not None  # noqa: S101 - single-code guard above
            cell = DailyGap(owner, trade_date, codes[0], grant.licence_id)
            stats.update(auto_gapfill=True, auto_cap=auto_cap,
                         auto_scope=cell.scope_digest(auto_cap))
        if multiday is not None:
            stats["multiday"] = multiday
            if retry is not None:
                stats["retry"] = dict(retry)
            if history_expires_at is not None:
                stats["history_expires_at"] = history_expires_at.isoformat()
        if call_cap is not None:
            stats["call_cap"] = call_cap
        if codes is not None:
            stats["codes_filter"] = codes
        if b1_retry:
            from app.ingest.daily_bars_routine import B1_DEADLINE

            deadline = dt.datetime.combine(trade_date, B1_DEADLINE, BEIJING)
            stats["b1_retry"] = {"slot": "17:19", "wire_deadline": deadline.isoformat()}
        if universe is not None:
            stats["universe"] = universe
        run_id = conn.execute(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                step="daily_bars.fetch",
                run_date=trade_date,
                status="failed" if unapproved else "running",
                started_at=stamp,
                finished_at=finished_at,
                error=error,
                stats=stats,
            )
            .returning(pipeline_runs.c.id)
        ).scalar_one()
        conn.execute(
            insert(outbox).values(
                pipeline_run_id=run_id,
                idempotency_key=key,
                kind=ingest.KIND,
                trade_date=trade_date,
                user_id=owner,
                window_trading_days=window_trading_days,
                batch_kind=batch_kind,
                batch_seq=batch_seq,
                source_licence_id=grant.licence_id,
                receipt_id=grant.receipt_id,
                receipt_digest=grant.digest,
                status="failed" if unapproved else "pending",
                created_at=approved_at or stamp,
                finished_at=finished_at,
                error_code=error,
            )
        )
        count += 1
    if not owners:
        _record_run(
            conn,
            trade_date,
            user_id,
            window_trading_days,
            status="ok",
            stats=_empty_stats(user_id, window_trading_days),
        )
    return count
