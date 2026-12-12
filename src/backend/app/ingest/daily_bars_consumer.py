"""DB-owned daily-bar consumer with no default live transport.

Windows use real open days and an explicitly verified page size. The tick
coordinates durable quota continuation; process remains a single-batch primitive.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard, cast

import redis
from sqlalchemy import Connection, DateTime, Engine, case, func, insert, select, update
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_multiday as multi
from app.ingest import daily_bars_plan, egress, ip_limit, runtime
from app.ingest.daily_bars import CALL_CAP_REACHED
from app.ingest.daily_bars import RECOVERY_STOPPED as RECOVERY_STOPPED
from app.ingest.daily_bars_empty import proven_b1_attempts
from app.ingest.daily_bars_gapfill import (
    DailyGap,
    GapfillInputs,
    booked_today,
    budget,
    enqueue_gaps,
)
from app.ingest.daily_bars_plan import (
    BEIJING,
    DailyBarsPlanError,
    ready_for_window,
    segments,
    window_days,
)
from app.ingest.daily_bars_routine import B1_DEADLINE, B1_START, is_b1_1719, personal_close
from app.ingest.daily_bars_routine import ITEMS as ITEMS
from app.ingest.daily_bars_routine import routine as routine
from app.ingest.daily_bars_schedule import HistoryWindowDeferredError, delay, delayed_until
from app.ingest.daily_lists import STOP as LISTS_STOP
from app.ingest.daily_lists import daily_bars_seam
from app.ingest.daily_reference_audit import (
    PAGE_HELD,
    UNAVAILABLE,
    AuditUnconfirmedError,
    DailyReferenceAudit,
)
from app.ingest.egress import EgressDenied, WireNetworkError, single_egress
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata import daily_bars_outbox as intents
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_amount_unit import parser_sha256
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, daily_universe
from app.marketdata.daily_bars_outbox import CallCap, batch_budget, valid_grant
from app.marketdata.daily_finality import EARLY_FINAL, is_final_daily_bar
from app.marketdata.local_daily_reference import replaceable_local_day
from app.marketdata.timestamps import parse_zoned_timestamp
from app.master.vendor import licence_available
from app.notify.transport import publish

if TYPE_CHECKING:
    from app.ingest.core import IngestCore

GrantReader = Callable[[uuid.UUID], fetcher.DailyBarsGrant | None]
IntentRow = RowMapping | Mapping[str, object]
RESUME_PENDING = "daily_bars_resume_pending"
RESUME_STALLED = "daily_bars_resume_stalled"
RECOVERY_WINDOW_HELD = "daily_bars_recovery_window_held"
SEGMENT_YIELDED = "daily_bars_segment_yielded"
_RESPONSE_STOP_ERRORS = tuple(
    f"daily_bars_{signal.value}" for signal in Signal if signal != Signal.OK
)
log = logging.getLogger(__name__)


class UpstreamHaltError(RuntimeError):
    """Persist STOP independently from the rolled-back bars transaction."""


def halt_file(listed: Path, is_routine: bool) -> Path:
    return listed.with_name(fetcher.ROUTINE_HALT.name) if is_routine else listed


UNCERTAIN = (
    outbox.c.status.in_(["pending", "running"]) & outbox.c.attempted_at.is_not(None)
)
HALT_CLEARED = "daily_bars_halt_cleared"
HALTED = (outbox.c.status == "halted") | (
    (outbox.c.status == "failed") & outbox.c.error_code.is_distinct_from(HALT_CLEARED)
    & pipeline_runs.c.stats.contains({"recovery_hard_halt": True})
)


def _halted(conn: Connection, is_routine: bool, current: uuid.UUID | None = None,
            *, uncertain_blocks: bool = True) -> bool:
    blocked = ITEMS.where(outbox.c.kind == fetcher.KIND,
                          HALTED | UNCERTAIN if uncertain_blocks else HALTED)
    if current:
        blocked = blocked.where(outbox.c.id != current)
    return any(
        _held_plan(row) is None and personal_close(conn, row) == is_routine
        for row in conn.execute(blocked).mappings()
    )


def _intent_halted(conn: Connection, item: RowMapping, is_routine: bool,
                   current: uuid.UUID | None = None, *, uncertain_blocks: bool = True) -> bool:
    return _halted(conn, is_routine, current, uncertain_blocks=uncertain_blocks) or (
        ("recovery" in item["stats"] or "multiday" in item["stats"]
         or item["stats"].get("auto_gapfill") is True)
        and _halted(conn, not is_routine, current, uncertain_blocks=not is_routine)
    )


def _continuation_tag(item: RowMapping) -> str | None:
    key: str = item.get("idempotency_key", "")
    if item["batch_kind"] == "backfill" and ":universe=multiday_history:" in key:
        # Explicit deadlines also bind a custom tag and its same-tag narrowed pages.
        # Only legacy resident tags can recover a missing deadline from a parent.
        tag = key.rpartition(":call_cap=")[2]
        if ("history_expires_at" in item["stats"]
                or re.fullmatch(r"HIST-[A-F0-9]{20}-[A-F0-9]{6}", tag)):
            return tag
    return None


def _cutoff(item: RowMapping, conn: Connection | None = None) -> dt.datetime:
    day = item["created_at"].astimezone(BEIJING).date()
    if is_b1_1719(item):
        return dt.datetime.combine(day, B1_DEADLINE, BEIJING)
    if item["batch_kind"] == "backfill":
        daily = dt.datetime.combine(day, daily_bars_plan.BACKFILL_LATEST_START, BEIJING)
        if (tag := _continuation_tag(item)) is not None:
            from app.ingest.daily_history_continuation import legacy_expiry

            stats = item["stats"]
            expiry = None
            if "history_expires_at" in stats:
                with suppress(TypeError, ValueError):
                    expiry = dt.datetime.fromisoformat(stats["history_expires_at"])
            elif conn is not None:
                expiry = legacy_expiry(conn, item, tag)
            if expiry is None or expiry.utcoffset() is None:
                # No verifiable range deadline. Never fall back to a longer day window.
                return dt.datetime.min.replace(tzinfo=dt.UTC)
            return min(daily, expiry)
        return daily
    return dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), BEIJING)


def _pause(
    conn: Connection, item: IntentRow, now: dt.datetime, *, core: IngestCore | None = None
) -> dt.datetime | None:
    paused = conn.scalar(select(licences.c.paused_until).where(
        licences.c.id == item["source_licence_id"], licences.c.user_id == item["user_id"],
        licences.c.status.in_(["active", "ip_limited", "quota_exceeded"])))
    saved = pipeline_runs.c.stats
    # Recovery retries must not delay other intents for this licence.
    retry = case((
        saved["recovery"].is_(None),
        saved["retry_at"].astext.cast(DateTime(timezone=True)),
    ))
    prior = conn.scalar(select(func.max(retry)).select_from(outbox.join(pipeline_runs)).where(
        outbox.c.source_licence_id == item["source_licence_id"], retry > now))
    stats = cast(Mapping[str, object], item["stats"])
    own = cast(str | None, stats.get("retry_at"))
    deadlines = [paused, prior, dt.datetime.fromisoformat(own) if own else None]
    if core is None:
        core = runtime.get_ingest_core()
    if core is not None and core.engine is conn.engine:
        owner = cast(uuid.UUID, item["user_id"])
        cfg = core.cfg.ip_limited_escalate
        shared = ip_limit.rehydrate(
            conn, owner, window_s=cfg.window_s, pause_s=cfg.pause_s, now=now
        )
        deadlines.extend((shared.escalated_until, core._user_mem(owner).escalated_until))
        if item["source_licence_id"] in core.licences:
            state = core.state(cast(uuid.UUID, item["source_licence_id"]))
            deadlines.extend((state.paused_until, state.backoff_until))
    return max((value for value in deadlines if value and value > now), default=None)


def _operator_paused(paused_check: Callable[[], bool] | None) -> bool:
    try:
        return paused_check is not None and paused_check()
    except (OSError, redis.RedisError):
        return True


def _authorized(conn: Connection, item: IntentRow, grant: object, now: dt.datetime) -> bool:
    if not valid_grant(grant, cast(uuid.UUID, item["user_id"]), now):
        return False
    return bool(
        (grant.licence_id, grant.receipt_id, grant.digest)
        == (item["source_licence_id"], item["receipt_id"], item["receipt_digest"])
        and licence_available(conn, grant.licence_id, now)
        and conn.execute(
            select(licences.c.id).where(
                licences.c.id == grant.licence_id,
                licences.c.user_id == grant.user_id,
            )
        ).first()
        and conn.execute(
            select(users.c.id).where(
                users.c.id == grant.user_id,
                users.c.status == "approved",
            )
        ).first()
    )


def _recovery_attempted(stats: Mapping[str, object], at: dt.datetime | None = None) -> bool:
    return "recovery" in stats and bool(
        at or stats.get("reserved") or stats.get("response") or stats.get("prior_stops")
    )


def _call_cap_available(conn: Connection, cap: CallCap) -> bool:
    return recovery.cap_available(
        conn, cap["tag"], cap["max_calls"], additional=1, scope="call_cap"
    )


def _latest_capped_list_start(conn: Connection) -> dt.datetime | None:
    """A new capped dispatch is not approval to resume any earlier listed batch."""
    started = conn.scalar(
        select(func.max(outbox.c.created_at))
        .join(pipeline_runs)
        .where(
            outbox.c.kind == fetcher.KIND,
            outbox.c.batch_seq == 0,
            pipeline_runs.c.stats.has_key("call_cap"),
        )
    )
    return started if isinstance(started, dt.datetime) else None


def _superseded_listed_resume(conn: Connection, item: RowMapping) -> bool:
    stats = item["stats"]
    if stats.get("universe") != "listed_sh_sz" or "call_cap" in stats:
        return False
    capped_start = _latest_capped_list_start(conn)
    return capped_start is not None and item["created_at"] <= capped_start


def _needs_recovery_reapproval(item: RowMapping) -> bool:
    stats = item["stats"]
    if "recovery" not in stats:
        return False
    approval = stats["recovery"]
    if not isinstance(approval, dict):
        return True
    # New intents use approval time as created_at and never retry an unsent recovery.
    approved_at = intents.parse_recovery_approved_at(approval.get("approved_at"))
    return approved_at != item["created_at"] or (
        item["status"] == "pending" and item["attempted_at"] is None and "retry_at" in stats
    )


def _recovery_tag_stopped(
    conn: Connection, tag: object, created_at: dt.datetime, run_id: uuid.UUID,
) -> bool:
    if not isinstance(tag, str):
        return False
    stats = pipeline_runs.c.stats
    # A fully sent batch with missing bars can also report RECOVERY_STOPPED.
    legacy_response_stop = (pipeline_runs.c.status == "failed") & (
        pipeline_runs.c.error.in_(_RESPONSE_STOP_ERRORS)
        | stats["issues"].has_any(array(_RESPONSE_STOP_ERRORS))
    )
    stopped = select(pipeline_runs.c.id).where(
        pipeline_runs.c.id != run_id,
        pipeline_runs.c.finished_at >= created_at,
        stats["recovery"]["tag"].astext == tag,
        stats.contains({"recovery_tag_stopped": True})
        | stats.contains({"recovery_hard_halt": True})
        | stats["response"].astext.is_not(None)
        | legacy_response_stop,
    )
    return bool(conn.scalar(select(stopped.exists())))


def _finish_with_issue(conn: Connection, item: RowMapping, issue: str,
                       now: dt.datetime | None = None, *, halted: bool = False,
                       unfillable: dict[str, int] | None = None) -> str:
    run = pipeline_runs.c.id == item["pipeline_run_id"]
    stats = conn.scalar(select(pipeline_runs.c.stats).where(run))
    assert stats is not None  # noqa: S101 - item references its run.
    if unfillable:
        stats["unfillable_this_batch"] = unfillable
    issues = [*stats.get("issues", []), issue]
    recovery_failed = now is not None and _recovery_attempted(stats, item["attempted_at"])
    if "recovery" in stats and halted:
        stats["recovery_tag_stopped"] = True
        stats.pop("retry_at", None)
    if recovery_failed:
        stats.pop("retry_at", None)
        if issue != RECOVERY_STOPPED:
            issues.append(RECOVERY_STOPPED)
        if halted:
            stats["recovery_hard_halt"] = True
    run_values: dict[str, object] = {"stats": {**stats, "issues": issues}}
    item_values: dict[str, object] = {"error_code": issue}
    if now is not None:
        run_values.update(status="failed", error=issue, finished_at=now)
        item_values.update(status="failed", finished_at=now)
    if halted and not recovery_failed:
        item_values["status"] = "halted"
    conn.execute(update(outbox).where(outbox.c.id == item["id"]).values(**item_values))
    conn.execute(update(pipeline_runs).where(run).values(**run_values))
    return str(item_values.get("status", item["status"]))



def _transport_evidence(
    engine: Engine, item_id: uuid.UUID, item: RowMapping,
    audit: dict[str, object], priority: Priority, clock: fetcher.Clock = intents.utcnow,
) -> Callable[[str, dict[str, object]], None]:
    """Keep one lifecycle row per attempt; evidence failures never retry or resend."""
    def observe(phase: str, data: dict[str, object]) -> None:
        page = f"{data.get('code')}:{data.get('start')}:{data.get('end')}"
        attempt = str(data.get("attempt_id") or "fixture")
        base = f"transport:{item_id}:{page}:{attempt}"
        row_id = uuid.uuid5(uuid.NAMESPACE_URL, base)
        now = fetcher._stamp(clock)
        try:
            with engine.begin() as conn:
                existing = conn.execute(select(
                    ingest_request_log.c.id, ingest_request_log.c.status
                ).where(ingest_request_log.c.id == row_id).limit(1)).mappings().first()
                if phase == "pre_send":
                    marker_id = uuid.uuid5(uuid.NAMESPACE_URL, base + ":pre_send")
                    if conn.scalar(select(ingest_request_log.c.id).where(
                        ingest_request_log.c.id.in_((row_id, marker_id))
                    ).limit(1)) is None:
                        conn.execute(insert(ingest_request_log).values(
                            id=marker_id, requester="ingest", priority=priority.name,
                            dataset="daily_bars", endpoint_key="daily_bars.history",
                            symbols_count=1, dedup_key=base + ":pre_send", status="dropped",
                            licence_id=item.get("source_licence_id"), requested_at=now,
                        ))
                    return
                if phase == "wire":
                    if existing is None:
                        conn.execute(insert(ingest_request_log).values(
                            id=row_id, requester="ingest", priority=priority.name,
                            dataset="daily_bars", endpoint_key="daily_bars.history",
                            symbols_count=1, dedup_key=base, status="queued",
                            licence_id=item.get("source_licence_id"), requested_at=now,
                        ))
                    return
                if existing is None:
                    return
                if phase == "wire_reject" and existing["status"] != "queued":
                    return
                if phase in {"error", "response"} and existing["status"] != "queued":
                    return
                if phase == "wire_reject":
                    conn.execute(update(ingest_request_log).where(
                        ingest_request_log.c.id == row_id
                    ).values(status="dropped", http_status=None, mairui_code=None,
                             finished_at=now))
                elif phase == "error":
                    conn.execute(update(ingest_request_log).where(
                        ingest_request_log.c.id == row_id
                    ).values(status="failed", http_status=data.get("http_status"),
                             mairui_code=fetcher._wire_token(
                                 str(data.get("token", "unknown_network_result"))
                             ),
                             finished_at=now))
                elif phase == "response":
                    conn.execute(update(ingest_request_log).where(
                        ingest_request_log.c.id == row_id
                    ).values(
                        status="done" if data.get("classification") == "ok" else "failed",
                        http_status=data.get("http_status"),
                        mairui_code=data.get("mairui_code"),
                        latency_ms=data.get("latency_ms"),
                    ))
                elif phase == "settled" and existing["status"] in {"done", "failed"}:
                    conn.execute(update(ingest_request_log).where(
                        ingest_request_log.c.id == row_id,
                        ingest_request_log.c.finished_at.is_(None),
                    ).values(finished_at=now))
        except Exception:  # noqa: BLE001 - evidence write must never change delivery
            audit["transport_evidence_write_failed"] = True
            log.warning("daily-bars transport evidence write failed", exc_info=False)
    return observe


def process(
    engine: Engine,
    item_id: uuid.UUID,
    *,
    transport: fetcher.Transport | None = None,
    grant_reader: GrantReader | None = None,
    clock: fetcher.Clock = lambda: dt.datetime.now(dt.UTC),
    stop: Path = LISTS_STOP,
    halt: Path = fetcher.HALT,
    page_days: int | None = None,
    continue_batches: bool = False,
    skip_blocked: bool = False,
    yield_history: bool = False,
    gapfill: GapfillInputs | None = None,
    paused_check: Callable[[], bool] | None = None,
) -> str:
    """Reserve before HTTP, never replay an uncertain batch, update its original run."""
    if transport is None:
        return "disabled"
    read = grant_reader or (lambda owner: fetcher.read_daily_bars_grant(now=clock(), user_id=owner))
    # Same outermost session lock as the daily lists, across reservation commits.
    with single_egress(engine) as lease:
        if lease is None:
            return "busy"
        with engine.begin() as conn:
            locked = ITEMS.where(outbox.c.id == item_id, outbox.c.kind == fetcher.KIND)
            item = conn.execute(locked.with_for_update()).mappings().first()
            if item is None:
                return "missing"
            if item["status"] not in {"pending", "running"}:
                return "noop"
            if _needs_recovery_reapproval(item):
                return "blocked"
            if (item["run_kind"], item["step"], item["run_date"], item["stats"].get("user_id")) != (
                "daily_batch", "daily_bars.fetch", item["trade_date"], str(item["user_id"]),
            ):
                raise RuntimeError("daily_bars_run_identity_changed")
            b1_retry = is_b1_1719(item)
            is_routine = personal_close(conn, item)
            halt = halt_file(halt, is_routine)
            now = fetcher._stamp(clock)
            if "b1_retry" in item["stats"] and not b1_retry:
                return _finish_with_issue(conn, item, "daily_bars_b1_scope_changed", now)
            if b1_retry and (
                not isinstance(transport, fetcher.MairuiDailyBarsSource)
                or (now.astimezone(BEIJING).time() < B1_START
                and now.astimezone(BEIJING).date() == item["trade_date"])
            ):
                return "blocked"
            multiday = ":universe=multiday_history:" in item["idempotency_key"]
            if multiday != ("multiday" in item["stats"]) or multiday != (
                item["stats"].get("universe") == "multiday_history"
            ):
                return _finish_with_issue(conn, item, "daily_bars_multiday_scope_changed", now,
                                          halted=item["attempted_at"] is not None)
            if multiday:
                if not isinstance(transport, fetcher.MairuiDailyBarsSource) or paused_check is None:
                    return "blocked"
                ledger = item["stats"]
                if (item["attempted_at"] is None and {"plan", "reserved", "settled"} & ledger.keys()
                        and any(type(ledger.get(k)) is not int or ledger[k] != 0
                                for k in ("reserved", "settled"))):
                    return _finish_with_issue(conn, item, "daily_bars_unverified_attempt", now)
                # A multiday intent binds exactly one page, including a shorter final gap.
                page_days = multi.MAX_PAGE_DAYS
            auto = item["stats"].get("auto_gapfill") is True
            if auto and (gapfill is None or not isinstance(transport, fetcher.MairuiDailyBarsSource)
                         or gapfill.held(halt, now)):
                return "blocked"
            approval = item["stats"].get("recovery")
            call_cap: CallCap | None = item["stats"].get("call_cap")
            held = None if multiday else _held_plan(item)
            segmented = not is_routine and (yield_history or item["error_code"] == SEGMENT_YIELDED)
            segment_waiting = item["error_code"] == SEGMENT_YIELDED and held is not None
            if approval is not None and (item["attempted_at"] is None or held is not None) and (
                _recovery_tag_stopped(
                    conn, approval.get("tag"), item["created_at"], item["pipeline_run_id"]
                )
            ):
                return _finish_with_issue(conn, item, RECOVERY_STOPPED, now)
            codes_filter = item["stats"].get("codes_filter")
            routine_stop = halt_file(halt, True) if approval is not None else None
            auto_cell = None
            still_missing = True
            if auto and item["attempted_at"] is None and now >= _cutoff(item):
                return _finish_with_issue(conn, item, "daily_bars_batch_expired", now)
            if auto and gapfill is not None and item["attempted_at"] is None:
                auto_cell = DailyGap.from_intent(item)
                if auto_cell is None:
                    return "blocked"
                needed = gapfill.needed(conn, auto_cell, item_id, now)
                if needed is None:
                    return "blocked"
                still_missing = needed

            def scope_valid(conn: Connection, now: dt.datetime) -> bool:
                return (isinstance(approval, dict) and isinstance(codes_filter, list)
                        and recovery.scope_matches(
                            conn, item["trade_date"], item["user_id"], codes_filter,
                            now, approval, item["source_licence_id"],
                        ))

            if routine_stop is not None and routine_stop.exists():
                return "blocked"
            if skip_blocked and (stop.exists() or halt.exists()):
                return "blocked"
            if _intent_halted(
                conn, item, is_routine,
                uncertain_blocks=item["attempted_at"] is None or held is not None,
            ):
                return "blocked" if skip_blocked else "halted"
            if item["attempted_at"] is not None and held is None:
                fetcher.persist_halt(halt)
                return _finish_with_issue(
                    conn, item, "daily_bars_uncertain_attempt_no_retry", now, halted=True
                )
            if held is None and _recovery_attempted(item["stats"]):
                return _finish_with_issue(conn, item, item["error_code"] or RECOVERY_STOPPED, now)
            if stop.exists() or halt.exists():
                fetcher.persist_halt(halt)
                _finish_with_issue(conn, item, "daily_bars_upstream_halted", now, halted=True)
                return "halted"
            paused = _pause(conn, item, now)
            cutoff = _cutoff(item, conn)
            if max(now, paused or now) >= cutoff:
                return _finish_with_issue(conn, item, "daily_bars_batch_expired", now)
            if (
                paused or (b1_retry and _operator_paused(paused_check))
                or (multiday and multi.held(conn, now, halt, paused_check))
            ):
                return "delayed"
            if batch_budget(item["batch_kind"]).kind == "unset":
                return "disabled"
            if item["window_trading_days"] not in (None, 1) and page_days is None:
                return _finish_with_issue(
                    conn, item, "daily_bars_history_page_size_unverified", clock()
                )
            if delayed_until(conn, clock(), item["batch_kind"], item["window_trading_days"]):
                return "delayed"
            if approval is not None and not scope_valid(conn, now):
                return _finish_with_issue(conn, item, recovery.SCOPE_CHANGED, now)
            if not _authorized(conn, item, read(item["user_id"]), clock()):
                if auto or multiday:
                    return _finish_with_issue(conn, item, "data_licence_unavailable", clock())
                if approval is not None:
                    return _finish_with_issue(conn, item, recovery.SCOPE_CHANGED, clock())
                fetcher.persist_halt(halt)
                _finish_with_issue(conn, item, "data_licence_unavailable", clock(), halted=True)
                return "halted"
            try:
                days = window_days(conn, item["trade_date"], item["window_trading_days"])
                segments(days, page_days)
            except DailyBarsPlanError as exc:
                _finish_with_issue(conn, item, str(exc), clock())
                return "failed"
            if not segment_waiting:
                conn.execute(update(outbox).where(outbox.c.id == item_id).values(status="running"))
        attempted = held is not None
        prior_plan, charged = held if held is not None else ([], 0)
        last_reserved_position = charged
        audit = dict(item["stats"])
        unfillable: dict[str, int] = {}
        if approval is not None:
            audit.pop("unfillable_this_batch", None)
        if previous := audit.pop("response", None):
            audit.setdefault("prior_stops", []).append(
                {**previous, "retry_at": audit.pop("retry_at", None)}
            )
        run_update = update(pipeline_runs).where(pipeline_runs.c.id == item["pipeline_run_id"])
        outcome = "done"
        issue = None
        position: dict[tuple[str, ...], int] = {}
        current_page: tuple[str, ...] | None = None
        universe = audit.get("universe")
        manual_history = universe is None and item["window_trading_days"] not in (None, 1)
        def may_replace(conn: Connection, lid: uuid.UUID) -> bool:
            return lid == item["source_licence_id"] and _authorized(
                conn, item, read(item["user_id"]), clock()
            )

        journal = (
            DailyReferenceAudit(item_id, item["pipeline_run_id"], may_replace)
            if is_routine or multiday or auto else None
        )
        audit_blocked: dict[tuple[str, str], str] = {}
        writable = False

        def b1_parents(
            conn: Connection, codes: Sequence[str], now: dt.datetime
        ) -> dict[str, frozenset[uuid.UUID]]:
            return proven_b1_attempts(
                conn, owner=item["user_id"], licence=item["source_licence_id"],
                codes=codes, day=item["trade_date"], now=now, exclude_outbox_id=item_id,
            )

        def save_plan(plan: list[list[str]]) -> list[list[str]]:
            with engine.connect() as conn:
                if approval is not None:
                    if not scope_valid(conn, clock()):
                        raise DailyBarsPlanError(recovery.SCOPE_CHANGED)
                    excluded = recovery.prior_attempts(conn, item["user_id"], item["trade_date"])
                    if excluded is None:
                        raise DailyBarsPlanError("daily_bars_unverified_attempt")
                    plan = [p for p in plan if p[0] not in excluded]
                elif not multiday:
                    allowed = b1_parents(conn, [page[0] for page in plan], clock()) if (
                        b1_retry or auto_cell is not None
                    ) else {}
                    if b1_retry:
                        plan = [page for page in plan if len(allowed.get(page[0], ())) == 1]
                    ignored = {parent for parents in allowed.values() for parent in parents}
                    listed_batch = item if call_cap and universe == "listed_sh_sz" else None
                    pool = pipeline_runs.c.stats["universe"].astext
                    same_pool = pool.is_not_distinct_from(universe)
                    if listed_batch is not None:
                        # A damaged run must not disappear from the deduplication check.
                        same_pool = same_pool | outbox.c.idempotency_key.contains(
                            ":universe=listed_sh_sz:", autoescape=True,
                        )
                    history = conn.execute(ITEMS.where(
                        outbox.c.user_id == item["user_id"],
                        outbox.c.trade_date == item["trade_date"],
                        outbox.c.batch_kind == item["batch_kind"],
                        outbox.c.attempted_at.is_not(None),
                        outbox.c.window_trading_days.is_not_distinct_from(item["window_trading_days"]),
                        same_pool, outbox.c.id.not_in(ignored),
                    )).mappings().all()
                    if auto_cell is not None:
                        # The automatic intent has one code. Ignore only proven disjoint lists.
                        history = [
                            row for row in history
                            if (scope := recovery.legacy_attempt_scope(row)) is None
                            or auto_cell.code in scope
                        ]
                    if manual_history:
                        # A new explicit window can repair a hole in a completed run.
                        history = [
                            row for row in history
                            if row["status"] != "done" or row["stats"].get("issues")
                        ]
                    plan = _unattempted(history, plan, listed_batch=listed_batch)
            # Keep the charged prefix in the ledger while giving the fetcher only the tail.
            audit.update(plan=[*prior_plan[:charged], *plan], reserved=charged, settled=charged)
            position.update((tuple(page), idx) for idx, page in enumerate(plan, charged + 1))
            with engine.begin() as conn:
                conn.execute(run_update.values(stats=audit))
            return plan

        resume_pending = window_deferred = finalizing = False
        history_window_deferred = False
        unready: set[str] = set()

        def code_ready(conn: Connection, code: str) -> bool | None:
            nonlocal writable
            if auto_cell is not None and gapfill is not None and (
                not still_missing
                or gapfill.outstanding(conn, auto_cell, item_id, now=clock()) is False
            ):
                return True
            if approval is not None:
                row = conn.execute(select(daily_bars).where(
                    daily_bars.c.trade_date == item["trade_date"], daily_bars.c.adj_type == "none",
                    daily_bars.c.code == code,
                )).first()
                if row is None:
                    return False
                status = recovery.bar_status(
                    conn, row, item["user_id"], str(item["source_licence_id"]),
                    item["trade_date"], clock(),
                )
                if reason := recovery.UNFILLABLE_REASONS.get(status):
                    unfillable[reason] = unfillable.get(reason, 0) + 1
                    audit["unfillable_this_batch"] = unfillable
                return True
            ready = ready_for_window(
                conn, code, item["source_licence_id"], days, now=clock(), user_id=item["user_id"]
            )
            if not ready:
                unready.add(code)
                local = select(daily_bars.c.code).where(
                    daily_bars.c.code == code, daily_bars.c.trade_date.in_(days),
                    replaceable_local_day(),
                ).limit(1)
                if journal is not None and not writable and conn.scalar(local) is not None:
                    try:
                        journal.append(None)
                        writable = True
                    except DailyBarsPlanError:
                        stored: dict[dt.date, bool] = dict(conn.execute(select(
                            daily_bars.c.trade_date, replaceable_local_day()
                        ).where(
                            daily_bars.c.code == code, daily_bars.c.trade_date.in_(days),
                            daily_bars.c.adj_type == "none",
                        )).tuples().all())
                        for day in days:
                            if stored.get(day):
                                audit_blocked[code, day.isoformat()] = UNAVAILABLE
                            elif day not in stored or not ready_for_window(
                                conn, code, item["source_licence_id"], (day,),
                                now=clock(), user_id=item["user_id"],
                            ):
                                audit_blocked[code, day.isoformat()] = PAGE_HELD
                        return None
            return ready

        def check_recovery_send(
            conn: Connection, current: IntentRow, grant: object, now: dt.datetime, additional: int
        ) -> None:
            if _recovery_tag_stopped(
                conn, approval["tag"], item["created_at"], item["pipeline_run_id"]
            ):
                raise DailyBarsPlanError(RECOVERY_STOPPED)
            if routine_stop is not None and routine_stop.exists():
                raise DailyBarsPlanError("daily_bars_upstream_halted")
            if not scope_valid(conn, now) or not _authorized(conn, current, grant, now):
                raise DailyBarsPlanError(recovery.SCOPE_CHANGED)
            assert current_page is not None  # noqa: S101 - send sets the active page.
            if code_ready(conn, current_page[0]):
                raise fetcher.PageAlreadyReadyError
            if not recovery.cap_available(conn, approval["tag"], approval.get("max_calls"),
                                          additional=additional):
                raise DailyBarsPlanError(recovery.CAP_EXCEEDED)

        def check_history_window(conn: Connection, now: dt.datetime) -> None:
            nonlocal window_deferred, history_window_deferred
            if delayed_until(conn, now, item["batch_kind"], item["window_trading_days"]):
                window_deferred = history_window_deferred = True
                raise HistoryWindowDeferredError()

        def release_unsent_reservation(conn: Connection) -> None:
            nonlocal attempted
            # Only the active page was stopped before HTTP. Keep prior charges and their marker.
            audit["reserved"] -= 1
            attempted = bool(audit["reserved"])
            if not attempted:
                conn.execute(update(outbox).where(outbox.c.id == item_id).values(attempted_at=None))
            conn.execute(run_update.values(stats=audit))
            conn.commit()

        def check_db_halt(conn: Connection, *, reserved: bool = False) -> None:
            if not _intent_halted(conn, item, is_routine, item_id):
                return
            if reserved and (auto or approval is not None):
                release_unsent_reservation(conn)
            if approval is not None:
                # The existing DB latch already blocks this recovery, without a new file latch.
                raise DailyBarsPlanError("daily_bars_upstream_halted")
            raise UpstreamHaltError()

        def reserve(*, mark: bool = True) -> None:
            nonlocal attempted, last_reserved_position, window_deferred
            exempt_parent: uuid.UUID | Set[uuid.UUID] | None = None
            with engine.begin() as conn:
                current = conn.execute(select(outbox).where(outbox.c.id == item_id)
                                       .with_for_update()).mappings().one()
                grant = read(item["user_id"])
                now = fetcher._stamp(clock)
                if (now.astimezone(BEIJING).date() != item["created_at"].astimezone(BEIJING).date()
                        or now >= cutoff):
                    raise DailyBarsPlanError("daily_bars_batch_expired")
                if stop.exists() or halt.exists():
                    raise UpstreamHaltError()
                check_db_halt(conn)
                if approval is not None:
                    check_recovery_send(conn, current, grant, now, additional=1)
                if b1_retry:
                    if _operator_paused(paused_check):
                        window_deferred = True
                        raise HistoryWindowDeferredError()
                    assert current_page is not None  # noqa: S101 - send selects the page.
                    code = current_page[0]
                    if len(b1_parents(conn, [code], now).get(code, ())) != 1:
                        raise fetcher.PageAlreadyReadyError
                if auto_cell is not None and gapfill is not None:
                    needed = gapfill.needed(conn, auto_cell, item_id, now)
                    if (needed is None or gapfill.held(halt, now)
                            or booked_today(conn, auto_cell, now) > (
                                budget(conn, auto_cell, gapfill, now) or 0)):
                        window_deferred = True
                        raise HistoryWindowDeferredError()
                    if not needed:
                        raise fetcher.PageAlreadyReadyError
                    exempt_parent = b1_parents(conn, [auto_cell.code], now).get(auto_cell.code)
                if multiday:
                    if multi.held(conn, now, halt, paused_check):
                        window_deferred = True
                        raise HistoryWindowDeferredError()
                    if mark:
                        exempt_parent = multi.check_page(conn, item, days, now)
                if _pause(conn, item, now):
                    window_deferred = True
                    raise HistoryWindowDeferredError()
                check_history_window(conn, now)
                first_after_yield = segment_waiting and last_reserved_position == charged
                expected = "pending" if first_after_yield else "running"
                if current["status"] != expected or bool(current["attempted_at"]) != attempted:
                    raise UpstreamHaltError("data_licence_unavailable")
                if approval is None and not _authorized(conn, current, grant, now):
                    if manual_history or auto or multiday:
                        raise DailyBarsPlanError("data_licence_unavailable")
                    raise UpstreamHaltError("data_licence_unavailable")
                if call_cap is not None and not _call_cap_available(conn, call_cap):
                    raise DailyBarsPlanError(CALL_CAP_REACHED)
                if not mark:
                    return
                if item["batch_kind"] == "backfill" and current_page is not None:
                    multi.guard_previous(
                        conn, item["user_id"], current_page, exempt_parent=exempt_parent,
                    )
                cursor = position[cast(tuple[str, ...], current_page)]
                if cursor <= last_reserved_position:
                    raise UpstreamHaltError("daily_bars_duplicate_reservation")
                if not attempted:
                    conn.execute(
                        update(outbox).where(outbox.c.id == item_id).values(attempted_at=now)
                    )
                if expected == "pending":
                    conn.execute(update(outbox).where(outbox.c.id == item_id).values(
                        status="running", error_code=None,
                    ))
                progress = {}
                original_position = cursor
                if approval is not None or call_cap is not None or segmented:
                    # Keep the charged plan prefix contiguous when skipped pages had no reservation.
                    skipped = cursor - last_reserved_position - 1
                    prefix_len = audit["reserved"]
                    if skipped:
                        del audit["plan"][prefix_len:prefix_len + skipped]
                        progress["plan"] = audit["plan"]
                    cursor = prefix_len + 1
                last_reserved_position = original_position
                audit["reserved"] = cursor
                progress["reserved"] = cursor
                conn.execute(run_update.values(stats=pipeline_runs.c.stats.concat(progress)))
            attempted = True
            with engine.connect() as conn:
                if approval is not None:
                    try:
                        check_recovery_send(
                            conn, item, read(item["user_id"]), clock(), additional=0
                        )
                    except fetcher.PageAlreadyReadyError:
                        # No HTTP started. Remove only this page from the charged prefix.
                        del audit["plan"][audit["reserved"] - 1]
                        release_unsent_reservation(conn)
                        raise
                if (
                    (b1_retry and _operator_paused(paused_check))
                    or (auto and gapfill is not None and gapfill.held(halt, fetcher._stamp(clock)))
                    or (multiday and multi.held(conn, fetcher._stamp(clock), halt, paused_check))
                ):
                    release_unsent_reservation(conn)
                    window_deferred = True
                    raise HistoryWindowDeferredError()
                try:
                    check_db_halt(conn, reserved=True)
                    if not egress.lease_is_valid(
                        lease, time.monotonic() + egress.WINDOW_RECHECK_BUDGET_S
                    ):
                        raise UpstreamHaltError()
                    if (stop.exists() or halt.exists()
                            or (routine_stop is not None and routine_stop.exists())):
                        raise UpstreamHaltError()
                    now = fetcher._stamp(clock)
                    if now >= cutoff:
                        raise DailyBarsPlanError("daily_bars_batch_expired")
                except (DailyBarsPlanError, UpstreamHaltError):
                    if call_cap is not None or b1_retry:
                        del audit["plan"][audit["reserved"] - 1]
                        release_unsent_reservation(conn)
                    raise
                if approval is not None:
                    try:
                        check_history_window(conn, now)
                    except HistoryWindowDeferredError:
                        release_unsent_reservation(conn)
                        raise

        def send(
            code: str, start: dt.date, end: dt.date
        ) -> tuple[int, DailyBar | DailyBarsResult | None]:
            nonlocal current_page, window_deferred, history_window_deferred
            current_page = (code, start.isoformat(), end.isoformat())
            previous_position = last_reserved_position
            if not adapter:
                reserve()
            try:
                result = bound_send(code, start, end)
            except fetcher.ResponseStopError as exc:
                if exc.evidence["http_status"]:
                    audit["settled"] += 1
                raise
            except WireNetworkError as exc:
                if approval is None:
                    if not (multiday and attempted and str(exc) == "uncertain_network_result"
                            and not audit.get("transport_evidence_write_failed")
                            and not stop.exists() and not halt.exists()):
                        raise
                    with engine.connect() as conn:
                        charged = conn.execute(ITEMS.where(outbox.c.id == item_id)).mappings().one()
                        if (charged["status"] != "running" or charged["attempted_at"] is None
                                or not multi.exact_unknown_wire(conn, charged, current_page)):
                            raise
                # Preserve the uncertain charge and fixed transport token without
                # installing a durable HALT.
                raise fetcher.ResponseStopError(
                    0, Signal.NETWORK, None, str(exc)
                ) from None
            except (ConnectionError, TimeoutError):
                if approval is None:
                    raise
                raise fetcher.ResponseStopError(0, Signal.NETWORK, None) from None
            except EgressDenied as exc:
                continuation = b1_retry or _continuation_tag(item) is not None
                deferred = exc.code in {
                    "higher_priority_pending", "shared_rate_limited", "shared_pause",
                    "shared_limiter_unavailable",
                }
                if continuation or deferred:
                    # A pre-send denial may refund only the active page's reservation.
                    if (previous_position < last_reserved_position == position[current_page]
                            and audit["reserved"] > audit["settled"]):
                        with engine.connect() as conn:
                            if segment_waiting:
                                conn.execute(update(outbox).where(outbox.c.id == item_id).values(
                                    status="pending", error_code=SEGMENT_YIELDED,
                                ))
                            release_unsent_reservation(conn)
                    if continuation and exc.code == "wire_authorization_denied":
                        raise DailyBarsPlanError("daily_bars_batch_expired") from None
                if deferred:
                    window_deferred = history_window_deferred = True
                    raise HistoryWindowDeferredError() from None
                if approval is not None:
                    audit["recovery_tag_stopped"] = True
                    raise DailyBarsPlanError(RECOVERY_STOPPED) from None
                with engine.connect() as conn:
                    pause = exc.until or _pause(conn, item, clock())
                    if pause:
                        audit["retry_at"] = pause.isoformat()
                        window_deferred = True
                        raise HistoryWindowDeferredError() from None
                raise UpstreamHaltError(exc.code) from None
            if result[0] and last_reserved_position == position[current_page]:
                audit["settled"] += 1
            return result

        def record(
            conn: Connection,
            day: dt.date,
            owner: uuid.UUID | None,
            window: int | None,
            *,
            status: str,
            stats: dict[str, object],
            error: str | None = None,
        ) -> None:
            nonlocal resume_pending, outcome, issue, finalizing
            yielded = stats.pop("segment_yielded", False)
            if audit_blocked:
                status = "partial"
                stats["issues"] = [*cast(Sequence[str], stats.get("issues", [])), UNAVAILABLE]
                stats["missing"] = cast(int, stats.get("missing", 0)) + len(audit_blocked)
                stats["reconcile_blocked_codes"] = len({code for code, _ in audit_blocked})
                stats["target_results"] = [
                    *cast(list[dict[str, str]], stats.get("target_results", [])),
                    *({"code": code, "trade_date": date, "missing_reason": reason}
                      for (code, date), reason in sorted(audit_blocked.items())),
                ]
                if multiday:
                    stats["missing_dates"] = sorted({
                        *cast(list[str], stats.get("missing_dates", [])),
                        *(date for _, date in audit_blocked),
                    })
            has_checkpoint = "history_checkpoint" in stats
            prior_details = audit.get("target_results", [])
            if evidence := stats.get("history_evidence"):
                # Previously checkpointed gaps for this code are now proven pre-listing.
                confirmed = cast(dict[str, object], evidence)
                prior_details = [row for row in prior_details if row["code"] not in confirmed]
                stats["history_evidence"] = {
                    **audit.get("history_evidence", {}), **confirmed,
                }
            new_details = cast(list[dict[str, str]], stats.get("target_results", []))
            if prior_details or "target_results" in audit:
                stats["target_results"] = [*prior_details, *new_details]
            stats = {**audit, **stats}
            if adapter and stats.get("fetched_at") and (version := parser_sha256()) is not None:
                stats["amount_parser_sha256"] = version
            issues = cast(Sequence[str], stats.get("issues", []))
            prior_issues = [
                i for i in item["stats"].get("issues", []) if i != RECOVERY_WINDOW_HELD
            ] if held is not None else []
            if prior_issues and status in {"ok", "skipped"}:
                status = "partial"
            response = cast(Mapping[str, object] | None, stats.get("response"))
            if "daily_bars_upstream_halted" in issues:
                # Bar writes from the current transaction roll back. A settled
                # target without a more specific response-side fact keeps the stop.
                reasons = {(r["code"], r["trade_date"]): r["missing_reason"] for r in new_details
                           if r["missing_reason"] != EARLY_FINAL}
                for code, start, end in audit.get("plan", [])[charged:audit.get("settled", 0)]:
                    for trade_day in days:
                        date = trade_day.isoformat()
                        if start <= date <= end:
                            reasons.setdefault((code, date), "daily_bars_upstream_halted")
                if reasons:
                    audit["target_results"] = [
                        *audit.get("target_results", []),
                        *({"code": code, "trade_date": date, "missing_reason": reason}
                          for (code, date), reason in sorted(reasons.items())),
                    ]
                if response:
                    audit["response"] = response
                raise UpstreamHaltError(error or "daily_bars_upstream_halted")
            if multiday and window_deferred and not attempted:
                outcome = "pending"
            elif multiday and (error or status != "ok" or stats.get("missing")):
                outcome = "failed"
                issue = error = error or "daily_bars_multiday_incomplete"
            elif (approval is not None and attempted and history_window_deferred
                    and response is None and _settled_plan(stats) is not None):
                outcome = "pending"
                issue = error = RECOVERY_WINDOW_HELD
                stats["issues"] = [i for i in issues if i != "daily_bars_quota_deferred"] + [issue]
                stats.pop("retry_at", None)
            elif segmented and response is None and (yielded or (
                segment_waiting and window_deferred and stats["reserved"] == charged
            )):
                if _settled_plan(stats) is None:
                    raise UpstreamHaltError("daily_bars_uncertain_attempt_no_retry")
                outcome = "pending"
                issue = error = SEGMENT_YIELDED
            elif "recovery" in audit and (
                response is not None or error == RECOVERY_STOPPED
                or (attempted and status in {"partial", "failed"})
                or ("daily_bars_quota_deferred" in issues and not window_deferred)
            ):
                if response is not None:
                    stats["recovery_tag_stopped"] = True
                outcome = status = "failed"
                issue = error = error or RECOVERY_STOPPED
                if RECOVERY_STOPPED not in issues:
                    stats["issues"] = [*issues, RECOVERY_STOPPED]
                stats.pop("retry_at", None)
            elif response:
                recognized = dt.datetime.fromisoformat(cast(str, response["recognized_at"]))
                retry = recognized + dt.timedelta(seconds=60)
                if response["classification"] == "quota":
                    retry = dt.datetime.combine(recognized.astimezone(BEIJING).date() +
                                                dt.timedelta(days=1), dt.time(), BEIJING)
                retry = max(retry, _pause(conn, item, recognized) or retry)
                stats["cutoff"] = cutoff.isoformat()
                outcome, issue = ("failed" if attempted else "pending"), error
                if response["classification"] != "data_missing":
                    stats["retry_at"] = retry.isoformat()
                    if cast(int, stats["reserved"]) < len(cast(Sequence[object], stats["plan"])):
                        resume_pending = retry < cutoff
                        if not resume_pending:
                            outcome, issue = "failed", "daily_bars_batch_expired"
            elif error in {"daily_bars_batch_expired", CALL_CAP_REACHED}:
                outcome, issue = "failed", error
            elif status == "failed":
                raise DailyBarsPlanError(error or "daily_bars_plan_invalid")
            elif "data_licence_unavailable" in issues:
                if approval is not None:
                    raise DailyBarsPlanError(recovery.SCOPE_CHANGED)
                raise UpstreamHaltError("data_licence_unavailable")
            elif window_deferred and not attempted:
                outcome = "pending"
            if held is not None:
                prior = item["stats"]
                for key in ("replaced", "final_confirmed", "final_revised"):
                    if key in prior or key in stats:
                        stats[key] = prior.get(key, 0) + cast(int, stats.get(key, 0))
                for key in ("inserted", "unchanged", "conflicts", "missing"):
                    stats[key] = prior.get(key, 0) + cast(int, stats[key])
                stats["codes"] = max(prior.get("codes", 0), stats["codes"])
                stats["issues"] = [
                    *prior_issues,
                    *(i for i in cast(Sequence[str], stats["issues"])
                      if not (outcome == "pending" and i == "daily_bars_quota_deferred")),
                ]
                if status in {"ok", "skipped"}:
                    status = "partial" if stats["issues"] else "ok"
            if (day, owner, window) != (
                item["trade_date"], item["user_id"], item["window_trading_days"]
            ):
                raise RuntimeError("daily_bars_run_identity_changed")
            quota_resume = (
                not multiday and issue != SEGMENT_YIELDED and (continue_batches or window_deferred)
                and "daily_bars_quota_deferred" in issues
            )
            cap_finished = (
                call_cap is not None and (resume_pending or quota_resume)
                and not _call_cap_available(conn, call_cap)
            )
            if cap_finished:
                outcome = status = "failed"
                error = issue = CALL_CAP_REACHED
                resume_pending = False
                if issue not in issues:
                    stats["issues"] = [*issues, issue]
                stats.pop("retry_at", None)
            if outcome != "pending" or (yielded and not has_checkpoint):
                stats.pop("history_checkpoint", None)
            finalizing = True
            conn.execute(run_update.values(status="running" if outcome == "pending" else status,
                                           stats=stats, error=error,
                                           finished_at=None if outcome == "pending" else clock()))
            if not (auto or b1_retry or cap_finished) and "recovery" not in audit and quota_resume:
                resume_pending = window_deferred or any(
                    ready_for_window(
                        conn, code, item["source_licence_id"], days,
                        now=clock(), user_id=item["user_id"],
                    )
                    for code in unready
                )
                if not resume_pending:
                    stats = {**stats, "issues": [*issues, RESUME_STALLED]}
                    conn.execute(run_update.values(stats=stats))

        try:
            with engine.connect() as gate:
                if stop.exists() or halt.exists():
                    raise UpstreamHaltError()
                check_db_halt(gate)
            adapter = isinstance(transport, fetcher.MairuiDailyBarsSource)
            bind = getattr(transport, "bind", None)
            bound_send: fetcher.Transport = transport
            if callable(bind):
                bound_send = bind(
                    engine=engine,
                    lease=lease,
                    licence_id=item["source_licence_id"],
                    user_id=item["user_id"],
                    clock=clock,
                    stop=stop,
                    halt=halt,
                    **(
                        {
                            "before_send": reserve, "preflight": lambda: reserve(mark=False),
                            **({"wire_deadline": cutoff}
                               if b1_retry or _continuation_tag(item) is not None else {}),
                            **({"persist_network_backoff": True} if multiday else {}),
                            "priority": Priority.P1 if is_routine else Priority.P2,
                            "on_transport": _transport_evidence(
                                engine, item_id, item, audit,
                                Priority.P1 if is_routine else Priority.P2, clock,
                            ),
                        }
                        if adapter
                        else {}
                    ),
                )
            with (journal.transaction(engine) if journal is not None else engine.begin()) as conn:
                daily_bars_seam(
                    fetcher.fetch_mairui_daily_bars,
                    conn,
                    trade_date=item["trade_date"],
                    user_id=item["user_id"],
                    window_trading_days=item["window_trading_days"],
                    batch_kind=item["batch_kind"],
                    sender=send,
                    remaining=prior_plan[charged:] if held is not None else audit.get("remaining"),
                    save_plan=save_plan,
                    codes_filter=codes_filter,
                    universe=universe,
                    capped_list=call_cap is not None,
                    grant_reader=lambda: read(item["user_id"]),
                    clock=clock,
                    stop_path=stop,
                    halt_path=halt,
                    run_recorder=record,
                    pipeline_run_id=item["pipeline_run_id"], outbox_id=item_id,
                    page_days=page_days,
                    code_ready=lambda code: code_ready(conn, code),
                    yield_after_page=segmented,
                    prior_calls=charged if segmented else 0,
                    history_checkpoint=audit.get("history_checkpoint") if segmented else None,
                    **({"reference_audit": journal} if journal is not None else {}),
                )
                conn.execute(
                    update(outbox)
                    .where(outbox.c.id == item_id)
                    .values(
                        status=outcome,
                        finished_at=None if outcome == "pending" else clock(),
                        error_code=RESUME_PENDING
                        if not auto and resume_pending and outcome != "pending"
                        else issue,
                    )
                )
            return "yielded" if issue == SEGMENT_YIELDED else (
                "delayed" if outcome == "pending" else outcome
            )
        except AuditUnconfirmedError:
            return "failed"
        except UpstreamHaltError as exc:
            # Even a failed fsync must leave the independently committed DB stop.
            persisted = fetcher.persist_halt(halt)
            with engine.begin() as conn:
                recovery_response = "recovery" in audit and "response" in audit
                if recovery_response and not persisted:
                    audit.setdefault("issues", []).append("daily_bars_halt_persist_failed")
                if "response" in audit:
                    conn.execute(run_update.values(stats=audit))
                elif "target_results" in audit:
                    conn.execute(run_update.values(stats=pipeline_runs.c.stats.concat(
                        {"target_results": audit["target_results"]}
                    )))
                return _finish_with_issue(
                    conn,
                    item,
                    (str(exc) or "daily_bars_upstream_halted")
                    if persisted or recovery_response
                    else "daily_bars_halt_persist_failed",
                    clock(),
                    halted=True,
                    unfillable=unfillable,
                )
        except DailyBarsPlanError as exc:
            with engine.begin() as conn:
                return _finish_with_issue(conn, item, str(exc), clock(), unfillable=unfillable)
        except Exception as exc:  # noqa: BLE001 - fixed audit token, never upstream exception text
            if isinstance(exc, OSError) and not attempted:
                return "busy"
            hard_stop = finalizing or not manual_history or stop.exists() or halt.exists()
            with engine.begin() as conn:
                if hard_stop:
                    fetcher.persist_halt(halt)
                return _finish_with_issue(
                    conn, item, "daily_bars_collection_failed_no_retry", clock(), halted=hard_stop,
                    unfillable=unfillable,
                )


def _resume_stopped(conn: Connection, item: RowMapping, stop: Path, halt: Path) -> bool:
    for gate in (stop, halt):
        try:
            gate.lstat()
        except FileNotFoundError:
            continue
        persisted = fetcher.persist_halt(halt)
        _finish_with_issue(
            conn,
            item,
            "daily_bars_upstream_halted" if persisted else "daily_bars_halt_persist_failed",
            halted=True,
        )
        return True
    return False


def _resume(
    engine: Engine,
    *,
    grant_reader: GrantReader | None,
    clock: fetcher.Clock,
    stop: Path,
    halt: Path,
) -> bool:
    """Recover committed progress under the same send lock, without replaying HTTP."""
    with single_egress(engine) as lease:
        if lease is None:
            return False
        with engine.begin() as conn:
            candidates = conn.execute(ITEMS.add_columns(
                pipeline_runs.c.finished_at.label("run_finished_at")
            ).where(outbox.c.kind == fetcher.KIND,
                outbox.c.status.in_(["done", "failed"]), outbox.c.error_code == RESUME_PENDING)
                .order_by(outbox.c.created_at, outbox.c.batch_seq, outbox.c.id)
                .with_for_update(of=outbox)).mappings()
            for item in candidates:
                if (
                    {"multiday", "b1_retry"} & item["stats"].keys()
                    or _needs_recovery_reapproval(item)
                ):
                    continue
                if "recovery" in item["stats"]:
                    _finish_with_issue(
                        conn, item, RECOVERY_STOPPED, item["run_finished_at"] or clock()
                    )
                    continue
                call_cap = item["stats"].get("call_cap")
                if call_cap is not None and not _call_cap_available(conn, call_cap):
                    _finish_with_issue(
                        conn, item, CALL_CAP_REACHED, item["run_finished_at"] or clock()
                    )
                    continue
                if _superseded_listed_resume(conn, item):
                    continue
                is_routine = routine(conn, item)
                if not _halted(conn, is_routine):
                    scoped = halt_file(halt, is_routine)
                    if _resume_stopped(conn, item, stop, scoped):
                        continue
                    pause = _pause(conn, item, clock())
                    if batch_budget(item["batch_kind"]).kind == "unset":
                        continue
                    if clock() < _cutoff(item) and delayed_until(
                        conn, clock(), item["batch_kind"], item["window_trading_days"]
                    ):
                        continue
                    if pause and pause < _cutoff(item):
                        continue
                    halt = scoped
                    break
            else:
                return False
            now = fetcher._stamp(clock)
            if max(now, pause or now) >= _cutoff(item):
                _finish_with_issue(conn, item, "daily_bars_batch_expired")
                return False
            owner = item["user_id"]
            grant = grant_reader(owner) if grant_reader else fetcher.read_daily_bars_grant(
                now=now, user_id=owner)
            now = fetcher._stamp(clock)
            if now >= _cutoff(item):
                _finish_with_issue(conn, item, "daily_bars_batch_expired")
                return False
            if not _authorized(conn, item, grant, now):
                fetcher.persist_halt(halt)
                _finish_with_issue(conn, item, "data_licence_unavailable", halted=True)
                return False
            if _resume_stopped(conn, item, stop, halt) or _halted(conn, is_routine):
                return False
            remaining = _unattempted([item], item["stats"].get("plan", []))
            if not remaining:
                _finish_with_issue(conn, item, "daily_bars_unverified_attempt")
                return False
            intents.enqueue(
                conn,
                trade_date=item["trade_date"],
                user_id=item["user_id"],
                window_trading_days=item["window_trading_days"],
                batch_kind=item["batch_kind"],
                batch_seq=item["batch_seq"] + 1,
                remaining=remaining,
                grant_reader=lambda _: grant,
                now=now,
                codes=item["stats"].get("codes_filter"),
                universe=item["stats"].get("universe"),
                call_cap=item["stats"].get("call_cap"),
            )
            conn.execute(update(outbox).where(outbox.c.id == item["id"]).values(
                error_code=item["stats"].get("response", {}).get("classification")))
            return True


def wake_delayed(
    engine: Engine,
    client: redis.Redis,
    *,
    clock: fetcher.Clock = lambda: dt.datetime.now(dt.UTC),
    stop: Path = LISTS_STOP,
    halt: Path = fetcher.HALT,
) -> None:
    """Rebuild stable Redis wakeups from durable DB intents, without receipt or HTTP."""
    if all(batch_budget(kind).kind == "unset" for kind in ("daily", "backfill")):
        return
    if stop.exists():
        return
    with engine.connect() as conn:
        items = (
            conn.execute(
                ITEMS.where(
                    outbox.c.kind == fetcher.KIND,
                    (outbox.c.status == "pending")
                    | (outbox.c.error_code == RESUME_PENDING),
                )
            )
            .mappings()
            .all()
        )
        for item in items:
            if _needs_recovery_reapproval(item):
                continue
            # The consumer polls these intents directly. A generic wake loses their scope.
            stats = item["stats"]
            if stats.get("auto_gapfill") or {"multiday", "b1_retry"} & stats.keys():
                continue
            if item["error_code"] == RESUME_PENDING and _superseded_listed_resume(conn, item):
                continue
            scope = routine(conn, item)
            if halt_file(halt, scope).exists() or _intent_halted(conn, item, scope):
                continue
            now = fetcher._stamp(clock)
            if (
                batch_budget(item["batch_kind"]).kind == "unset"
                or now >= _cutoff(item)
            ):
                continue
            until = max(filter(None, (_pause(conn, item, now), delayed_until(
                conn, now, item["batch_kind"], item["window_trading_days"]))), default=None)
            if until is not None and until < _cutoff(item):
                recovery_args = {}
                approved_at = None
                if "recovery" in item["stats"]:
                    saved = item["stats"]["recovery"]
                    if (not isinstance(saved, dict) or not saved.get("tag")
                            or _recovery_tag_stopped(
                                conn, saved["tag"], item["created_at"], item["pipeline_run_id"]
                            )):
                        continue
                    recovery_args = {k: saved[k] for k in recovery.APPROVAL_FIELDS if k in saved}
                    recovery_args["recovery"] = saved["tag"]
                    approved_at = saved.get("approved_at")
                # Redis is only a wakeup; either side of ZADD may fail without losing DB work.
                with suppress(redis.RedisError):
                    delay(
                        client,
                        {
                            "trade_date": item["trade_date"].isoformat(),
                            "user_id": str(item["user_id"]),
                            "window_trading_days": item["window_trading_days"],
                            "batch_kind": item["batch_kind"],
                            "batch_seq": item["batch_seq"],
                            **({"codes": item["stats"]["codes_filter"]}
                               if "codes_filter" in item["stats"] else {}),
                            **({"call_cap": item["stats"]["call_cap"]}
                               if "call_cap" in item["stats"] else {}),
                            **recovery_args,
                            **({"universe": item["stats"]["universe"]}
                               if "universe" in item["stats"] else {}),
                        },
                        until,
                        approved_at=approved_at,
                    )


def _listed_history(
    conn: Connection, owner: uuid.UUID, day: dt.date, *, newer_than: dt.datetime | None = None
) -> Sequence[RowMapping]:
    history = ITEMS.where(
        outbox.c.user_id == owner, outbox.c.trade_date == day,
        outbox.c.batch_kind == "backfill", outbox.c.window_trading_days == 1,
        pipeline_runs.c.stats["universe"].astext == "listed_sh_sz",
        ~pipeline_runs.c.stats.has_key("call_cap"),
        pipeline_runs.c.step == "daily_bars.fetch", pipeline_runs.c.run_date == day,
        pipeline_runs.c.stats["user_id"].astext == str(owner),
    )
    if newer_than is not None:
        history = history.where(outbox.c.created_at > newer_than)
    return conn.execute(
        history.order_by(outbox.c.created_at.desc(), outbox.c.batch_seq.desc())
    ).mappings().all()


def _page_list(value: object) -> TypeGuard[list[list[str]]]:
    return isinstance(value, list) and all(
        isinstance(page, list) and len(page) == 3 and all(isinstance(v, str) for v in page)
        for page in value
    )


def _settled_plan(stats: Mapping[str, object]) -> tuple[list[list[str]], int] | None:
    plan, reserved = stats.get("plan"), stats.get("reserved")
    settled = stats.get("settled")
    if (_page_list(plan) and type(reserved) is int and 0 < reserved <= len(plan)
            and type(settled) is int and settled == reserved):
        return plan, reserved
    return None


def _held_plan(item: RowMapping) -> tuple[list[list[str]], int] | None:
    # Exempt only a proven pending continuation from the HALT check.
    if item.get("status") != "pending" or item.get("attempted_at") is None:
        return None
    marker = item.get("error_code")
    if marker == SEGMENT_YIELDED or (
        marker == RECOVERY_WINDOW_HELD and "recovery" in item["stats"]
    ):
        return _settled_plan(item["stats"])
    return None


def _cleared_listed_prefix(
    row: RowMapping, batch: Mapping[str, Any] | RowMapping, history: Sequence[RowMapping],
) -> set[str] | None:
    """Prove which codes a cleared, capped one-day batch could have sent."""
    stats = row["stats"]
    if (row["status"] != "failed" or row["error_code"] != HALT_CLEARED
            or row["source_licence_id"] != batch["source_licence_id"]
            or stats.get("user_id") != str(batch["user_id"])
            or stats.get("universe") != "listed_sh_sz"
            or row["step"] != "daily_bars.fetch" or row["run_date"] != batch["trade_date"]):
        return None
    try:
        old_cap = intents.parse_call_cap(stats.get("call_cap"))
        new_cap = intents.parse_call_cap(batch["stats"].get("call_cap"))
    except ValueError:
        return None
    if old_cap["tag"] == new_cap["tag"]:
        return None

    plan, reserved, settled = stats.get("plan"), stats.get("reserved"), stats.get("settled")
    if (not _page_list(plan) or type(reserved) is not int or type(settled) is not int
            or not 0 <= settled < reserved <= min(len(plan), old_cap["max_calls"])):
        return None
    codes = stats.get("codes_filter")
    if (not isinstance(codes, list)
            or not all(isinstance(c, str) and fetcher.SH_SZ_CODE.fullmatch(c) for c in codes)
            or codes != sorted(set(codes))):
        return None
    scope = intents.codes_key(codes) + ":universe=listed_sh_sz:"
    tag = ":call_cap=" + old_cap["tag"]
    if scope not in row["idempotency_key"] or not row["idempotency_key"].endswith(tag):
        return None

    # Reconstruct the unspent suffix from the original list and each settled
    # parent. A shortened plan plus an equally shortened 'remaining' is not proof.
    day = batch["trade_date"].isoformat()
    expected = [[code, day, day] for code in codes]
    parents = sorted(
        (p for p in history if p["batch_seq"] < row["batch_seq"]
         and p["idempotency_key"].endswith(tag)),
        key=lambda p: p["batch_seq"],
    )
    if len(parents) != row["batch_seq"]:
        return None
    for seq, parent in enumerate(parents):
        proof = _settled_plan(parent["stats"])
        if (parent["batch_seq"] != seq or scope not in parent["idempotency_key"]
                or parent["source_licence_id"] != row["source_licence_id"]
                or parent["stats"].get("call_cap") != old_cap
                or proof is None or proof[0] != expected):
            return None
        expected = expected[proof[1]:]
    if plan != expected or (parents and stats.get("remaining") != expected):
        return None
    return {page[0] for page in plan[:reserved]}


def _unattempted(
    history: Sequence[RowMapping], candidates: list[list[str]], *,
    listed_batch: RowMapping | None = None,
) -> list[list[str]]:
    sent: set[tuple[str, ...]] = set()
    for row in history:
        proof = _settled_plan(row["stats"])
        if proof is None:
            if listed_batch is None:
                return []
            # Automatic resume still needs settlement. Only a fresh explicit list
            # wholly outside the cleared batch's reservations may proceed.
            prefix = _cleared_listed_prefix(row, listed_batch, history)
            if prefix is None or any(page[0] in prefix for page in candidates):
                raise DailyBarsPlanError("daily_bars_unverified_attempt")
            continue
        plan, reserved = proof
        sent.update(map(tuple, plan[:reserved]))
    return [page for page in candidates if tuple(page) not in sent]


def enqueue_listed_gaps(engine: Engine, *, grant_reader: GrantReader | None,
                        clock: fetcher.Clock, stop: Path, halt: Path) -> int:
    now = fetcher._stamp(clock).astimezone(BEIJING)
    if stop.exists() or halt.exists():
        return 0
    if not dt.time(19) <= now.time() < daily_bars_plan.BACKFILL_LATEST_START:
        return 0
    count = 0
    with single_egress(engine) as lease, engine.begin() as conn:
        if (lease is None or batch_budget("backfill").kind == "unset" or _halted(conn, False)
                or not conn.scalar(select(trading_calendar.c.is_open).where(
                    trading_calendar.c.date == now.date()))):
            return 0
        capped = select(outbox.c.id).join(pipeline_runs).where(
            outbox.c.kind == fetcher.KIND,
            outbox.c.status.in_(["pending", "running"]) | (outbox.c.error_code == RESUME_PENDING),
            pipeline_runs.c.stats.has_key("call_cap"),
        )
        if conn.scalar(select(capped.exists())):
            return 0
        capped_start = _latest_capped_list_start(conn)
        chains = (
            select(outbox.c.user_id, outbox.c.trade_date)
            .join(pipeline_runs)
            .where(
                outbox.c.batch_kind == "backfill",
                outbox.c.window_trading_days == 1,
                pipeline_runs.c.stats["universe"].astext == "listed_sh_sz",
                ~pipeline_runs.c.stats.has_key("call_cap"),
                outbox.c.trade_date < now.date(),
            )
        )
        if capped_start is not None:
            chains = chains.where(outbox.c.created_at > capped_start)
        for owner, day in conn.execute(
            chains.distinct().order_by(outbox.c.user_id, outbox.c.trade_date)
        ):
            intents.lock_listed(conn, owner, day, 1)
            history = _listed_history(conn, owner, day, newer_than=capped_start)
            if not history:
                continue
            row = history[0]
            stats = row["stats"]
            original = stats.get("plan")
            stalled = row["status"] == "done" and (
                row["error_code"] == RESUME_STALLED or RESUME_STALLED in stats.get("issues", [])
            )
            if (
                row["created_at"].astimezone(BEIJING).date() >= now.date()
                or any(
                    r["status"] in {"pending", "running", "halted"}
                    or r["error_code"] == RESUME_PENDING
                    for r in history
                )
                or (not stalled and row["error_code"] not in {
                    "daily_bars_batch_expired", HALT_CLEARED,
                    "daily_bars_data_missing", "daily_bars_quota",
                })
                or not conn.scalar(
                    select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
                )
            ):
                continue
            if not original:
                tail = stats.get("remaining")
                if ("plan" in stats or row["attempted_at"] is not None
                        or row["error_code"] != "daily_bars_batch_expired"
                        or not _page_list(tail) or not tail):
                    continue
                proven_history: list[RowMapping] = []
                unsent: set[tuple[str, ...]] = set()
                for prior in history[1:]:
                    proof = _settled_plan(prior["stats"])
                    if proof is None:
                        if prior["attempted_at"] is not None:
                            break
                        continue
                    plan, reserved = proof
                    proven_history.append(prior)
                    unsent.update(map(tuple, plan[reserved:]))
                else:
                    original = [page for page in tail if tuple(page) in unsent]
                    history = proven_history
                if not original:
                    continue
            else:
                filtered_history: list[RowMapping] = []
                older_unsent: set[tuple[str, ...]] = set()
                # Walk oldest first so only earlier settled plans can explain an expired tail.
                for prior in reversed(history[1:]):
                    prior_stats = prior["stats"]
                    proof = _settled_plan(prior_stats)
                    if proof is not None:
                        plan, reserved = proof
                        older_unsent.update(map(tuple, plan[reserved:]))
                    else:
                        tail = prior_stats.get("remaining")
                        if (prior["attempted_at"] is None
                                and prior["error_code"] == "daily_bars_batch_expired"
                                and "plan" not in prior_stats
                                and _page_list(tail) and tail
                                and older_unsent.issuperset(map(tuple, tail))):
                            continue
                    filtered_history.append(prior)
                history = [row, *reversed(filtered_history)]
            grant = grant_reader(owner) if grant_reader else fetcher.read_daily_bars_grant(
                now=now, user_id=owner)
            if not valid_grant(grant, owner, now):
                continue
            current = {**row, "source_licence_id": grant.licence_id, "receipt_id": grant.receipt_id,
                       "receipt_digest": grant.digest}
            if _pause(conn, current, now) or not _authorized(conn, current, grant, now):
                continue
            eligible = set(fetcher.listed_sh_sz_history_codes(conn, day))
            remaining = [
                page
                for page in _unattempted(history, original)
                if page[0] in eligible
                and page[1:] == [day.isoformat()] * 2
                and not ready_for_window(
                    conn, page[0], grant.licence_id, (day,), now=now, user_id=owner
                )
            ]
            stamp = fetcher._stamp(clock).astimezone(BEIJING)
            if (
                remaining
                and stamp.date() == now.date()
                and dt.time(19) <= stamp.time() < daily_bars_plan.BACKFILL_LATEST_START
                and not stop.exists()
                and not halt.exists()
                and not _halted(conn, False)
                and not _pause(conn, current, stamp)
                and _authorized(conn, current, grant, stamp)
            ):
                def read_grant(
                    _: uuid.UUID, g: fetcher.DailyBarsGrant = grant
                ) -> fetcher.DailyBarsGrant:
                    return g

                count += intents.enqueue(conn, user_id=owner, trade_date=day, window_trading_days=1,
                                         batch_kind="backfill", universe="listed_sh_sz", now=stamp,
                                         remaining=remaining, grant_reader=read_grant)
    return count


def _routine_close_complete(conn: Connection, item: RowMapping, now: dt.datetime) -> bool:
    rows = conn.execute(
        ITEMS.add_columns(pipeline_runs.c.status.label("run_status")).where(
            outbox.c.kind == fetcher.KIND,
            outbox.c.user_id == item["user_id"],
            outbox.c.trade_date == item["trade_date"],
            outbox.c.batch_kind == "daily",
            outbox.c.window_trading_days.is_(None),
        ).order_by(outbox.c.batch_seq)
    ).mappings()
    batches = [batch for batch in rows if routine(conn, batch)]
    if not batches or batches[-1]["run_status"] != "ok":
        return False
    for index, batch in enumerate(batches):
        stats = batch["stats"]
        if (
            batch["status"] != "done"
            or batch["error_code"] is not None
            or stats.get("recovery") is not None
            or stats.get("approval") is not None
        ):
            return False
        # Fully covered plans record inserted=0 and omit both replaced and fetched_at.
        counts = (stats.get("inserted"), stats.get("replaced", 0))
        if not all(type(count) is int and count == 0 for count in counts):
            raw_fetched_at = stats.get("fetched_at")
            if not isinstance(raw_fetched_at, str):
                return False
            fetched_at = parse_zoned_timestamp(raw_fetched_at)
            if fetched_at is None or fetched_at > now:
                return False
        if batch["run_status"] == "ok":
            continue
        # A quota-only partial can be cleared by a verified continuation of its exact tail.
        if (
            batch["run_status"] != "partial"
            or set(stats.get("issues", ())) != {"daily_bars_quota_deferred"}
        ):
            return False
        settled = _settled_plan(stats)
        if settled is None:
            return False
        plan, reserved = settled
        successor = batches[index + 1]
        tail = plan[reserved:]
        if (
            not tail
            or successor["batch_seq"] != batch["batch_seq"] + 1
            or successor["source_licence_id"] != batch["source_licence_id"]
            or successor["stats"].get("remaining") != tail
        ):
            return False
        # A changed universe can trim the tail before planning. A page skipped
        # by the successor counts only if the existing close is independently ready.
        successor_plan = successor["stats"].get("plan")
        if not _page_list(successor_plan):
            return False
        for code, _, _ in set(map(tuple, tail)) - set(map(tuple, successor_plan)):
            if not ready_for_window(
                conn, code, batch["source_licence_id"], (item["trade_date"],), now=now,
            ):
                return False
    return True


def _publish_routine_close(
    engine: Engine, client: redis.Redis, item: RowMapping, now: dt.datetime
) -> None:
    stats = pipeline_runs.c.stats
    try:
        with engine.connect() as conn:
            status, written, raw_fetched_at, recovery, approval = conn.execute(
                select(
                    pipeline_runs.c.status,
                    func.coalesce(stats["inserted"].as_integer(), 0)
                    + func.coalesce(stats["replaced"].as_integer(), 0),
                    stats["fetched_at"],
                    stats["recovery"].astext,
                    stats["approval"].astext,
                ).where(pipeline_runs.c.id == item["pipeline_run_id"])
            ).one()
            if (
                status not in {"ok", "partial"}
                or not written
                or not isinstance(raw_fetched_at, str)
                or recovery is not None
                or approval is not None
            ):
                return
            fetched_at = parse_zoned_timestamp(raw_fetched_at)
            if fetched_at is None or fetched_at > now:
                return
            try:
                received = fetched_at.astimezone(BEIJING)
            except OverflowError:
                return
            if received.date() != item["trade_date"] or received.time() <= dt.time(15):
                return
            fresh = (
                status == "ok"
                and is_final_daily_bar(item["trade_date"], fetched_at)
                and _routine_close_complete(conn, item, now)
            )
    except Exception as exc:  # noqa: BLE001 - the post-commit read is best-effort.
        log.warning("daily_bars_close_read_failed: %s", type(exc).__name__)
        return
    claimed_key: str | None = None
    try:
        owner = item["user_id"]
        # Only one batch can declare the day fresh, even if another one commits later.
        if fresh:
            key = f"p2n06:sse:{owner}:daily-close-fresh:{item['trade_date']}"
            if not client.set(key, "1", nx=True, ex=86400):
                return
            claimed_key = key
        frame_id = publish(
            client,
            owner,
            "data_status",
            {
                "dataset": "daily_bars",
                "data_status": "fresh" if fresh else "partial",
                "data_as_of": received.isoformat(),
            },
            now,
            f"daily-close:{item['id']}",
        )
        # A replay can become eligible after this batch already published a partial frame.
        if claimed_key is not None and frame_id == "":
            client.delete(claimed_key)
    except redis.RedisError as exc:
        if claimed_key is not None:
            try:
                client.delete(claimed_key)
            except redis.RedisError as release_exc:
                log.warning("daily_bars_close_release_failed: %s", type(release_exc).__name__)
        log.warning("daily_bars_close_publish_failed: %s", type(exc).__name__)


def enqueue_personal_b1_retry(
    engine: Engine, *, grant_reader: GrantReader | None, clock: fetcher.Clock,
    stop: Path, halt: Path, paused_check: Callable[[], bool] | None,
) -> int:
    now = fetcher._stamp(clock).astimezone(BEIJING)
    scoped_halt = halt_file(halt, True)
    if not B1_START <= now.time() < B1_DEADLINE or stop.exists() or scoped_halt.exists():
        return 0
    if _operator_paused(paused_check):
        return 0
    count = 0
    with single_egress(engine) as lease, engine.begin() as conn:
        if lease is None or _halted(conn, True):
            return 0
        day = now.date()
        rows = conn.execute(ITEMS.where(
            outbox.c.trade_date == day, outbox.c.batch_kind == "daily",
            outbox.c.batch_seq == 0, outbox.c.status == "done",
            outbox.c.window_trading_days.is_(None),
        )).mappings().all()
        for item in rows:
            if not routine(conn, item) or _pause(conn, item, now):
                continue
            owner, licence = item["user_id"], item["source_licence_id"]
            grant = (
                grant_reader(owner) if grant_reader is not None else
                fetcher.read_daily_bars_grant(now=now, user_id=owner)
            )
            if not valid_grant(grant, owner, now) or not _authorized(conn, item, grant, now):
                continue
            codes = daily_universe(conn, owner, day)
            eligible = proven_b1_attempts(
                conn, owner=owner, licence=licence, codes=codes, day=day, now=now,
            )

            def same_grant(
                _: uuid.UUID, value: fetcher.DailyBarsGrant = grant,
            ) -> fetcher.DailyBarsGrant:
                return value

            for code, parents in sorted(eligible.items()):
                stamp = fetcher._stamp(clock).astimezone(BEIJING)
                if stamp.date() != day or not B1_START <= stamp.time() < B1_DEADLINE:
                    return count
                if len(parents) == 1:
                    count += intents.enqueue(
                        conn, user_id=owner, trade_date=day, batch_seq=1, codes=[code],
                        grant_reader=same_grant, now=stamp, b1_retry=True,
                    )
    return count


def next_daily_work(
    conn: Connection, *, mairui: bool, clock: fetcher.Clock,
    stop: Path = LISTS_STOP, halt: Path = fetcher.HALT, yield_history: bool = False,
    allow_history: bool = True, gapfill: GapfillInputs | None = None,
    paused_check: Callable[[], bool] | None = None,
) -> tuple[RowMapping, bool] | None:
    """Read the same dispatchable intent used by the consumer, without claiming it."""
    pending = ITEMS.where(
        outbox.c.kind == fetcher.KIND, outbox.c.status.in_(["pending", "running"])
    ).order_by(outbox.c.created_at, outbox.c.batch_seq, outbox.c.id)
    scoped: Iterable[tuple[RowMapping, bool]] = (
        (item, personal_close(conn, item)) for item in conn.execute(pending).mappings()
    )
    if yield_history:
        scoped = sorted(scoped, key=lambda row: not row[1])
    for item, scope in scoped:
        if not scope and not allow_history:
            continue
        if _needs_recovery_reapproval(item) or batch_budget(item["batch_kind"]).kind == "unset":
            continue
        if "multiday" in item["stats"] and (
            not mairui
            or multi.held(conn, fetcher._stamp(clock), halt, paused_check)
        ):
            continue
        if item["stats"].get("auto_gapfill"):
            stamp = fetcher._stamp(clock)
            if (gapfill is None or not mairui
                    or gapfill.held(halt, stamp)):
                continue
            if item["attempted_at"] is None and stamp < _cutoff(item):
                cell = DailyGap.from_intent(item)
                if (cell is None or booked_today(conn, cell, stamp) > (
                        budget(conn, cell, gapfill, stamp) or 0)
                        or gapfill.needed(conn, cell, item["id"], stamp) is None):
                    continue
        unsent = item["attempted_at"] is None
        held = _held_plan(item)
        if "recovery" in item["stats"] and halt_file(halt, True).exists():
            continue
        if halt_file(halt, scope).exists() or _intent_halted(
            conn, item, scope, uncertain_blocks=unsent or held is not None
        ):
            continue
        if stop.exists():
            return None
        if held is None and (not unsent or _recovery_attempted(item["stats"])):
            return item, scope
        now = fetcher._stamp(clock)
        paused = _pause(conn, item, now)
        if max(now, paused or now) < _cutoff(item, conn) and (
            paused or (is_b1_1719(item) and _operator_paused(paused_check))
            or delayed_until(conn, now, item["batch_kind"], item["window_trading_days"])
        ):
            continue
        return item, scope
    return None


def tick(
    engine: Engine,
    *,
    redis_client: redis.Redis | None = None,
    sse_client: redis.Redis | None = None,
    transport: fetcher.Transport | None = None,
    grant_reader: GrantReader | None = None,
    clock: fetcher.Clock = lambda: dt.datetime.now(dt.UTC),
    stop: Path = LISTS_STOP,
    halt: Path = fetcher.HALT,
    page_days: int | None = None,
    yield_history: bool = False,
    allow_history: bool = True,
    gapfill: GapfillInputs | None = None,
    schedule_gapfill: bool = True,
    paused_check: Callable[[], bool] | None = None,
) -> int:
    """Poll durable daily-bar intents; no shared stream or list message is consumed."""
    if transport is None or all(batch_budget(k).kind == "unset" for k in ("daily", "backfill")):
        return 0
    try:
        if isinstance(transport, fetcher.MairuiDailyBarsSource):
            enqueue_personal_b1_retry(
                engine, grant_reader=grant_reader, clock=clock, stop=stop, halt=halt,
                paused_check=paused_check,
            )
        enqueue_listed_gaps(engine, grant_reader=grant_reader, clock=clock, stop=stop, halt=halt)
        _resume(engine, grant_reader=grant_reader, clock=clock, stop=stop, halt=halt)
        if gapfill is not None and schedule_gapfill:
            summary = enqueue_gaps(engine, gapfill, grant_reader=grant_reader, clock=clock,
                                   stop=stop, halt=halt)
            if summary.enqueued or summary.early_not_final or summary.quota_unknown:
                log.info("daily_bars_gapfill enqueued=%d early_not_final=%d quota_unknown=%d",
                         summary.enqueued, summary.early_not_final, summary.quota_unknown)
    except OSError:
        return 0
    if redis_client is not None:
        wake_delayed(engine, redis_client, clock=clock, stop=stop, halt=halt)
    with engine.connect() as conn:
        ready = next_daily_work(conn, mairui=isinstance(transport, fetcher.MairuiDailyBarsSource),
                                clock=clock, stop=stop, halt=halt,
                                yield_history=yield_history, allow_history=allow_history,
                                gapfill=gapfill, paused_check=paused_check)
        if ready is None:
            return 0
        item, scope = ready
    result = daily_bars_seam(
        process,
        engine,
        item["id"],
        sender=transport,
        grant_reader=grant_reader,
        clock=clock,
        stop=stop,
        halt=halt,
        page_days=page_days,
        continue_batches=True,
        skip_blocked=True,
        yield_history=yield_history,
        **({"paused_check": paused_check} if paused_check is not None else {}),
        **({"gapfill": gapfill} if gapfill is not None else {}),
    )
    if scope and result == "failed":
        # A batch can expire at the next send, after the tick first saw it as unsent.
        with engine.connect() as conn:
            missed_day = conn.scalar(
                select(outbox.c.trade_date).where(
                    outbox.c.id == item["id"],
                    outbox.c.status == "failed",
                    outbox.c.error_code == "daily_bars_batch_expired",
                    outbox.c.attempted_at.is_(None),
                )
            )
        if missed_day is not None:
            logging.getLogger(__name__).warning(
                "daily_bars_routine_missed trade_date=%s outbox_id=%s "
                "reason=daily_bars_batch_expired",
                missed_day,
                item["id"],
            )
    if result == "done":
        # The consumer has committed the bars and released the egress lock.
        if scope and not is_b1_1719(item) and sse_client is not None:
            _publish_routine_close(engine, sse_client, item, clock())
        # An IO failure leaves the durable marker pending, without replaying HTTP.
        with suppress(OSError):
            _resume(engine, grant_reader=grant_reader, clock=clock, stop=stop, halt=halt)
    if result in {"done", "delayed"} and redis_client is not None:
        wake_delayed(engine, redis_client, clock=clock, stop=stop, halt=halt)
    return int(result in {"done", "failed", "halted"})
