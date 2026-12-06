"""Register authorized historical gaps through the existing resident and outbox."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from sqlalchemy import Connection, Engine, event, insert, select, text, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import DBAPIError

from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs as runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_multiday as multi
from app.ingest.daily_bars_plan import BEIJING, DailyBarsPlanError, backfill_start_blocked
from app.ingest.daily_bars_schedule import delayed_until
from app.marketdata.daily_bars_outbox import valid_grant

ORDER_FILE = "daily-bars-history-continuation.json"
STEP = "daily_bars.history_continuation"
MAX_ORDER_BYTES = 128 * 1024
PROTECTED_GAPS = "daily_bars_history_protected_gaps"
REGISTERED_BATCH = "daily_bars_history_batch_registered"
RECHECK_INTERVAL = dt.timedelta(minutes=5)
PLANNING_BUDGET_S = 5.0


class _PlanningTimeExceededError(RuntimeError):
    """Abandon the registration transaction rather than commit part of a slow plan."""


def _bounded_plan(conn: Connection, plan: Callable[[], multi.Schedule]) -> multi.Schedule | None:
    deadline = monotonic() + PLANNING_BUDGET_S
    # A query already in flight at the deadline can use at most one more statement timeout.
    conn.execute(
        text("""
        SELECT set_config('statement_timeout', LEAST(NULLIF(setting::int, 0), :ms)::text, true)
        FROM pg_settings WHERE name = 'statement_timeout'
    """),
        {"ms": max(1, int(PLANNING_BUDGET_S * 1000))},
    )

    def check(*_: object) -> None:
        if monotonic() >= deadline:
            raise _PlanningTimeExceededError

    event.listen(conn, "before_cursor_execute", check)
    try:
        result = plan()
        check()
        return result
    except _PlanningTimeExceededError:
        return None
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "57014":  # PostgreSQL query canceled.
            raise
        return None
    finally:
        event.remove(conn, "before_cursor_execute", check)


def _check_due(value: object, now: dt.datetime) -> bool:
    if not isinstance(value, str):
        return False
    try:
        retry = dt.datetime.fromisoformat(value)
    except ValueError:
        return False
    return retry.utcoffset() is not None and retry <= now


@dataclass(frozen=True)
class HistoryOrder:
    owner: uuid.UUID
    receipt: str
    start: dt.date
    end: dt.date
    not_before: dt.datetime
    expires_at: dt.datetime
    codes: tuple[str, ...]
    batch_calls: int
    max_calls: int

    def key(self) -> str:
        # Keep progress across equivalent file contents and never reset it by editing a cap.
        return hashlib.sha256(
            f"{self.owner}:{self.receipt}:{self.start}:{self.end}:{','.join(self.codes)}".encode()
        ).hexdigest()

    def effective(self, now: dt.datetime) -> bool:
        return (
            self.end < now.astimezone(BEIJING).date() and self.not_before <= now < self.expires_at
        )


def _read_order(path: Path) -> HistoryOrder | None:
    if not fetcher._receipt_permission_ok(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(MAX_ORDER_BYTES + 1)
        if len(raw) > MAX_ORDER_BYTES:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or data.keys() != {
            "user_id",
            "receipt_sha256",
            "start",
            "end",
            "not_before",
            "expires_at",
            "codes",
            "batch_calls",
            "max_calls",
        }:
            return None
        owner, receipt = uuid.UUID(data["user_id"]), data["receipt_sha256"]
        start, end = dt.date.fromisoformat(data["start"]), dt.date.fromisoformat(data["end"])
        not_before = dt.datetime.fromisoformat(data["not_before"])
        expires_at = dt.datetime.fromisoformat(data["expires_at"])
        codes, batch_calls, max_calls = data["codes"], data["batch_calls"], data["max_calls"]
        if (
            not isinstance(receipt, str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt)
            or start > end
            or not_before.utcoffset() is None
            or expires_at.utcoffset() is None
            or not_before >= expires_at
            or not isinstance(codes, list)
            or not codes
            or not all(
                isinstance(code, str) and fetcher.SH_SZ_CODE.fullmatch(code) for code in codes
            )
            or type(batch_calls) is not int
            or not 1 <= batch_calls <= multi.MAX_CALLS_PER_TAG
            or type(max_calls) is not int
            or not 1 <= max_calls <= 0xFFFFFF
        ):
            return None
        return HistoryOrder(
            owner,
            receipt,
            start,
            end,
            not_before.astimezone(dt.UTC),
            expires_at.astimezone(dt.UTC),
            tuple(sorted(set(codes))),
            batch_calls,
            max_calls,
        )
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


def legacy_expiry(conn: Connection, item: RowMapping, tag: str) -> dt.datetime | None:
    """Old pages carry only a truncated order key. Recover the original parent's limit."""
    order = _read_order(fetcher.AUTHORIZATION.with_name(ORDER_FILE))
    if (order is None or order.owner != item["user_id"] or order.receipt != item["receipt_digest"]
            or not tag.startswith(f"HIST-{order.key()[:20].upper()}-")):
        return None
    progress = conn.scalar(select(runs.c.stats).where(
        runs.c.id == uuid.uuid5(uuid.NAMESPACE_OID, f"{STEP}:{order.key()}"),
        runs.c.step == STEP, runs.c.kind == "daily_batch", runs.c.run_date == order.end,
    ))
    if (not isinstance(progress, dict) or type(progress.get("batches")) is not int
            or not 0 <= int(tag[-6:], 16) < progress["batches"]):
        return None
    try:
        return dt.datetime.fromisoformat(progress["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None


def advance(
    engine: Engine,
    *,
    clock: Callable[[], dt.datetime],
    stop: Path,
    halt: Path,
    paused: Callable[[], bool],
    idle: Callable[[], bool],
) -> None:
    from app.ingest.daily_bars_consumer import _authorized, _halted, _pause

    now = clock()
    if backfill_start_blocked(now) or stop.exists() or halt.exists():
        return
    path = fetcher.AUTHORIZATION.with_name(ORDER_FILE)
    order = _read_order(path)
    if order is None or not order.effective(now) or not idle():
        return
    grant = fetcher.read_daily_bars_grant(now=now, user_id=order.owner)
    if not valid_grant(grant, order.owner, now) or grant.digest != order.receipt:
        return
    intent = {
        "user_id": order.owner,
        "source_licence_id": grant.licence_id,
        "receipt_id": grant.receipt_id,
        "receipt_digest": grant.digest,
        "stats": {},
    }
    key = order.key()
    run_id = uuid.uuid5(uuid.NAMESPACE_OID, f"{STEP}:{key}")
    run = runs.c.id == run_id
    limits = {
        "batch_calls": order.batch_calls,
        "max_calls": order.max_calls,
        "not_before": order.not_before.isoformat(),
        "expires_at": order.expires_at.isoformat(),
    }

    with engine.begin() as conn:
        if not conn.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:step),hashtext(:owner))"),
            {"step": STEP, "owner": str(order.owner)},
        ):
            return
        row = conn.execute(
            select(runs.c.status, runs.c.error, runs.c.stats).where(run)
        ).one_or_none()
        progress = row.stats if row else {**limits, "registered": 0, "batches": 0}
        if not isinstance(progress, dict):
            return
        if (
            row
            and row.status != "running"
            and not (
                row.status == "partial"
                and (
                    row.error == REGISTERED_BATCH
                    or (row.error == PROTECTED_GAPS and _check_due(progress.get("recheck_at"), now))
                )
            )
        ):
            return
        registered, batches = progress.get("registered"), progress.get("batches")
        if (
            any(progress.get(k) != v for k, v in limits.items())
            or type(registered) is not int
            or type(batches) is not int
            or not 0 <= batches <= registered <= order.max_calls
        ):
            return
        if (
            delayed_until(conn, now, "backfill", 1)
            or _halted(conn, False)
            or _halted(conn, True)
            or multi.held(conn, now, halt, paused)
            or not _authorized(conn, intent, grant, now)
            or _pause(conn, intent, now)
        ):
            return
        if (
            conn.scalar(
                select(outbox.c.id)
                .where(
                    outbox.c.kind == fetcher.KIND,
                    outbox.c.user_id == order.owner,
                    outbox.c.batch_kind == "backfill",
                    outbox.c.status.in_(("pending", "running")),
                )
                .limit(1)
            )
            is not None
        ):
            return
        remaining = order.max_calls - registered
        batch = multi.MultidayBatch(
            f"HIST-{key[:20].upper()}-{batches:06X}",
            max(1, min(remaining, order.batch_calls)),
        )
        plan = _bounded_plan(
            conn,
            lambda: multi.schedule(
                conn,
                owner=order.owner,
                codes=order.codes,
                start=order.start,
                end=order.end,
                batch=batch,
                now=now,
                apply=remaining > 0,
                history_expires_at=order.expires_at,
                grant_reader=lambda _: grant,
            ),
        )
        if plan is None:
            conn.rollback()
            return
        checked_at = clock()
        if (
            not order.effective(checked_at)
            or _read_order(path) != order
            or not valid_grant(grant, order.owner, checked_at)
            or fetcher.read_daily_bars_grant(now=checked_at, user_id=order.owner) != grant
            or backfill_start_blocked(checked_at)
            or stop.exists()
            or halt.exists()
            or paused()
            or delayed_until(conn, checked_at, "backfill", 1)
            or not idle()
        ):
            conn.rollback()
            return
        if plan.enqueued != min(remaining, plan.pages, plan.available_calls):
            raise DailyBarsPlanError("daily_bars_history_registration_conflict")
        progress = {
            **progress,
            "registered": registered + plan.enqueued,
            "batches": batches + int(plan.enqueued > 0),
            "missing": plan.missing,
            "protected": plan.protected,
        }
        progress.pop("recheck_at", None)
        if plan.missing == 0:
            status, error = "ok", None
        else:
            status = "partial"
            if plan.enqueued:
                # The real outbox and fetch runs already keep the original busy gate active.
                # This progress snapshot must never hold the gate after the last page settles.
                error = REGISTERED_BATCH
            elif plan.pages == 0 and remaining:
                error = PROTECTED_GAPS
                progress["recheck_at"] = (checked_at + RECHECK_INTERVAL).isoformat()
            else:
                error = "daily_bars_history_budget_exhausted"
        result = {
            "status": status,
            "stats": progress,
            "finished_at": checked_at,
            "error": error,
        }
        if row is None:
            conn.execute(
                insert(runs).values(
                    id=run_id,
                    kind="daily_batch",
                    step=STEP,
                    run_date=order.end,
                    started_at=now,
                    **result,
                )
            )
        else:
            conn.execute(update(runs).where(run).values(**result))
