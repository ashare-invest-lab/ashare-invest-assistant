"""Freeze one authorized Shanghai/Shenzhen universe per open day and feed the existing outbox."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Mapping, Sequence
from itertools import zip_longest
from pathlib import Path

from sqlalchemy import Connection, Engine, and_, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.market import trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs as runs
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_multiday as multi
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING, DailyBarsPlanError
from app.ingest.daily_bars_routine import ITEMS, routine
from app.marketdata.daily_bars_outbox import valid_grant
from app.marketdata.daily_finality import effective_daily_bars, final_at

STEP = "daily_bars.listed_close"
BJ_PRICE_WORKFLOW = "separate_listed_prices"
PREFIX = "DCLS-"
START = dt.time(17, 15)
PAGE_LIMIT = multi.MAX_CALLS_PER_TAG
OVERLAPPING_GAP = "daily_bars_listed_prior_settled_gap"


def _id(day: dt.date) -> uuid.UUID:
    # One physical day key, including when the operator replaces the file with another owner's.
    return uuid.uuid5(uuid.NAMESPACE_OID, f"{STEP}:{day}")


def _pool(conn: Connection, day: dt.date) -> list[str]:
    codes = fetcher.listed_sh_sz_history_codes(conn, day)
    sh = (code for code in codes if code.endswith(".SH"))
    sz = (code for code in codes if code.endswith(".SZ"))
    return [code for pair in zip_longest(sh, sz) for code in pair if code is not None]


def coverage(
    conn: Connection, pool: Sequence[str], day: dt.date, licence: uuid.UUID, now: dt.datetime
) -> dict[str, dict[str, int]]:
    """Count only the authorized licence's visible final prices or explicit suspensions."""
    b = effective_daily_bars(conn, now).c
    complete = and_(
        *(b[name].is_not(None) for name in ("open", "high", "low", "close", "volume", "amount"))
    )
    market_suffix = func.right(b.code, 2).label("market")
    rows = conn.execute(
        select(market_suffix, b.is_suspended, func.count())
        .where(
            b.trade_date == day,
            b.code.in_(pool),
            b.source == "mairui",
            b.source_licence_id == licence,
            b.adj_type == "none",
            b.fetched_at.between(final_at(day), now),
            b.is_suspended.is_(True) | (b.is_suspended.is_(False) & complete),
        )
        .group_by("market", b.is_suspended)
    )
    counts = {
        m: {"pool": sum(c.endswith("." + m) for c in pool), "priced": 0, "suspended": 0}
        for m in ("SH", "SZ")
    }
    for market, suspended, n in rows:
        counts[market]["suspended" if suspended else "priced"] = n
    for part in counts.values():
        part["missing"] = part["pool"] - part["priced"] - part["suspended"]
    return counts


def _request(conn: Connection, day: dt.date, now: dt.datetime) -> None:
    from app.ingest.daily_bars_consumer import _authorized

    if not conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)):
        return
    # Only a real regular intent of the single original grant can originate a day.
    candidates = ITEMS.where(
        outbox.c.trade_date == day,
        outbox.c.created_at >= dt.datetime.combine(day, START, BEIJING),
        outbox.c.created_at <= now,
        outbox.c.batch_kind == "daily",
        outbox.c.batch_seq == 0,
        outbox.c.kind == fetcher.KIND,
        runs.c.kind == "daily_batch", runs.c.run_date == day, runs.c.step == "daily_bars.fetch",
    )
    for item in conn.execute(candidates).mappings():
        owner = item["user_id"]
        if not routine(conn, item) or item["stats"].get("user_id") != str(owner):
            continue
        grant = fetcher.read_daily_bars_grant(now=now, user_id=owner)
        if not valid_grant(grant, owner, now) or not _authorized(conn, item, grant, now):
            continue
        pool = _pool(conn, day)
        stats = {
            "pool": pool,
            "owner": str(owner),
            "licence": str(grant.licence_id),
            "receipt_digest": grant.digest,
            "cursor": 0,
            "enqueued": 0,
            "protected": 0,
            "batch_limit": PAGE_LIMIT,
            "bj": BJ_PRICE_WORKFLOW,
            "markets": coverage(conn, pool, day, grant.licence_id, now),
        }
        conn.execute(
            insert(runs)
            .values(
                id=_id(day),
                kind="daily_batch",
                step=STEP,
                run_date=day,
                started_at=now,
                status="running",
                stats=stats,
            )
            .on_conflict_do_nothing(index_elements=[runs.c.id])
        )
        return


def settled_gap(tag: str, day: dt.date, state: str, error: str | None,
                ledger: Mapping[str, object], *, recheck_empty: bool = False) -> bool:
    """A proven, charged gap can release the next independent stock in these two workflows."""
    codes = ledger.get("codes_filter")
    if (not (tag.startswith(PREFIX) or recheck_empty) or state != "failed"
            or error != "daily_bars_multiday_incomplete"
            or not isinstance(codes, list) or len(codes) != 1):
        return False
    code, date = codes[0], day.isoformat()
    return (ledger.get("reserved") == ledger.get("settled") == ledger.get("missing") == 1
            and ledger.get("plan") == [[code, date, date]] and not ledger.get("response")
            and ledger.get("issues") == [f"daily_bars_missing:{code}"]
            and ledger.get("target_results") in [
                [{"code": code, "trade_date": date, "missing_reason": reason}]
                for reason in (("empty_response",) if recheck_empty else
                               ("empty_response", "target_date_missing"))])


def prior_paid_gap(conn: Connection, item: RowMapping, code: str, day: dt.date) -> bool:
    """Recognize a single settled overlapping page before marking a DCLS cell as skipped."""
    o, r = outbox.c, runs.c
    date = day.isoformat()
    previous = conn.execute(select(o.id, o.created_at, o.trade_date, r.stats)
                            .join_from(outbox, runs).where(
        o.id != item["id"], o.user_id == item["user_id"],
        o.source_licence_id == item["source_licence_id"], o.receipt_id == item["receipt_id"],
        o.receipt_digest == item["receipt_digest"], o.batch_kind == "backfill",
        o.trade_date >= day, o.attempted_at.is_not(None), o.status == "failed",
        o.error_code == "daily_bars_multiday_incomplete", r.error == o.error_code,
        r.stats["universe"].astext == "multiday_history", r.stats["codes_filter"] == [code],
        r.stats["target_results"].contains([{"code": code, "trade_date": date}]),
    )).all()
    if len(previous) != 1:
        return False
    key, created, end_day, ledger = previous[0]
    plan = ledger.get("plan")
    if (
        ledger.get("reserved") != 1 or ledger.get("settled") != 1 or ledger.get("response")
        or ledger.get("issues") != [f"daily_bars_missing:{code}"]
        or not isinstance(plan, list) or len(plan) != 1 or not isinstance(plan[0], list)
        or len(plan[0]) != 3 or plan[0][0] != code or not isinstance(plan[0][1], str)
        or plan[0][2] != end_day.isoformat() or not plan[0][1] <= date <= plan[0][2]
    ):
        return False
    targets = [v for v in ledger["target_results"]
               if isinstance(v, dict) and v.get("trade_date") == date]
    if targets not in [[{"code": code, "trade_date": date, "missing_reason": reason}]
                       for reason in ("empty_response", "target_date_missing")]:
        return False
    log = ingest_request_log.c
    evidence = conn.execute(select(log.dedup_key, log.licence_id, log.status, log.http_status,
                                   log.mairui_code, log.finished_at, log.requester, log.priority,
                                   log.dataset).where(
        log.requested_at >= min(created, item["created_at"]),
        log.endpoint_key == "daily_bars.history",
        log.status != "dropped", func.split_part(log.dedup_key, ":", 1) == "transport",
        func.split_part(log.dedup_key, ":", 2).in_([str(key), str(item["id"])]),
    )).all()
    if len(evidence) != 1:
        return False
    receipt = evidence[0]
    prefix = f"transport:{key}:{code}:{plan[0][1]}:{plan[0][2]}:"
    return bool(
        receipt.dedup_key.startswith(prefix) and receipt.licence_id == item["source_licence_id"]
        and receipt.requester == "ingest" and receipt.priority == "P2"
        and receipt.dataset == "daily_bars"
        and receipt.status == "done" and receipt.http_status == 200
        and receipt.mairui_code is None and receipt.finished_at
    )


def _group(
    conn: Connection, day: dt.date, tag: str, *, distinguish_expiry: bool = False
) -> dict[str, str]:
    o = outbox.c
    rows = conn.execute(ITEMS.add_columns(
        runs.c.status.label("run_status"), runs.c.error.label("run_error"),
    ).where(o.trade_date == day, runs.c.stats["call_cap"]["tag"].astext == tag)).mappings()
    progress = {}
    for item in rows:
        state, error, attempted = item["status"], item["error_code"], item["attempted_at"]
        run_state, run_error, ledger = item["run_status"], item["run_error"], item["stats"]
        codes = ledger.get("codes_filter")
        if attempted is not None and settled_gap(tag, day, state, error, ledger):
            state = "done"  # Transport settled; preserve the original missing data and failed row.
        elif (
            tag.startswith(PREFIX) and attempted is not None and state == run_state == "failed"
            and error == run_error == "daily_bars_network"
            and isinstance(codes, list) and len(codes) == 1
            and multi.exact_unknown_wire(conn, item, (codes[0], str(day), str(day)))
        ):
            state = "isolated_network"
        elif (attempted is None and state == run_state == "failed"
              and error == run_error == OVERLAPPING_GAP
              and ledger.get("reserved", 0) == ledger.get("settled", 0) == 0):
            state = "done"  # Original paid gap confirmed before reservation of this child.
        elif (distinguish_expiry and attempted is None and state == run_state == "failed"
              and error == run_error == "daily_bars_batch_expired"
              and ledger.get("reserved", 0) == ledger.get("settled", 0) == 0
              and not ledger.get("response")):
            state = "expired_unsent"
        elif run_state in {"failed", "partial"}:
            state = "failed"
        progress[str(item["id"])] = state
    return progress


def _stop_unsent(
    conn: Connection,
    ids: list[str],
    grant: fetcher.DailyBarsGrant,
    day: dt.date,
    tag: str,
    now: dt.datetime,
) -> None:
    reason = "daily_bars_listed_group_stopped"
    children = select(runs.c.id).where(
        runs.c.step == "daily_bars.fetch",
        runs.c.run_date == day,
        runs.c.stats["universe"].astext == "multiday_history",
        runs.c.stats["call_cap"]["tag"].astext == tag,
    )
    parents = conn.scalars(
        update(outbox)
        .where(
            outbox.c.id.in_([uuid.UUID(value) for value in ids]),
            outbox.c.status == "pending",
            outbox.c.attempted_at.is_(None),
            outbox.c.trade_date == day,
            outbox.c.user_id == grant.user_id,
            outbox.c.source_licence_id == grant.licence_id,
            outbox.c.receipt_digest == grant.digest,
            outbox.c.pipeline_run_id.in_(children),
        )
        .values(status="failed", error_code=reason, finished_at=now)
        .returning(outbox.c.pipeline_run_id)
    ).all()
    conn.execute(
        update(runs)
        .where(runs.c.id.in_(parents), runs.c.status == "running")
        .values(status="failed", error=reason, finished_at=now)
    )


def _eligible_plan(
    conn: Connection, now: dt.datetime
) -> tuple[RowMapping, fetcher.DailyBarsGrant] | None:
    from app.ingest.daily_bars_consumer import _authorized

    local = now.astimezone(BEIJING)
    today = local.date()
    query = select(runs).where(runs.c.step == STEP, runs.c.status == "running")
    if local.time() >= START:
        if not conn.scalar(select(runs.c.id).where(runs.c.id == _id(today))):
            _request(conn, today, now)
        query = query.where(runs.c.run_date <= today)
    else:
        query = query.where(runs.c.run_date < today)
    # Examine one parent at a time under its ordinary planning lock. A rotated
    # receipt need not stop work already authorized under the installed receipt.
    query = query.order_by(runs.c.run_date.desc()).limit(1)
    while (plan := conn.execute(query.with_for_update()).mappings().first()) is not None:
        day, stats = plan["run_date"], plan["stats"]
        if plan["id"] == _id(day):
            owner = uuid.UUID(stats["owner"])
            grant = fetcher.read_daily_bars_grant(now=now, user_id=owner)
            if valid_grant(grant, owner, now) and grant.digest == stats["receipt_digest"]:
                subject = {
                    "user_id": owner, "source_licence_id": uuid.UUID(stats["licence"]),
                    "receipt_id": grant.receipt_id, "receipt_digest": stats["receipt_digest"],
                }
                if _authorized(conn, subject, grant, now):
                    return plan, grant
            if plan["error"] != "data_licence_unavailable":
                conn.execute(update(runs).where(runs.c.id == plan["id"]).values(
                    error="data_licence_unavailable"))
        query = query.where(runs.c.run_date < day)
    return None


def advance(
    engine: Engine, *, now: dt.datetime, stop: Path, halt: Path, paused: Callable[[], bool]
) -> None:
    """Called after personal maintenance. Stage at most one bounded group in one transaction."""
    from app.ingest.daily_bars_consumer import _halted
    from app.ingest.daily_bars_schedule import delayed_until

    local = now.astimezone(BEIJING)
    if local.time() >= BACKFILL_LATEST_START:
        return
    with engine.begin() as conn:
        eligible = _eligible_plan(conn, now)
        if eligible is None:
            return
        plan, grant = eligible
        day = plan["run_date"]
        previous = day != local.date()
        stats = dict(plan["stats"])
        owner, licence = uuid.UUID(stats["owner"]), uuid.UUID(stats["licence"])
        save = update(runs).where(runs.c.id == plan["id"])

        def hold(reason: str) -> None:
            if plan["error"] != reason:
                conn.execute(save.values(error=reason))

        pool = stats["pool"]
        if stop.exists() or halt.exists():
            hold("daily_bars_upstream_halted")
            return
        tag = stats.get("active_tag")
        offset = stats["cursor"]
        if tag:
            group = _group(conn, day, tag, distinguish_expiry=True)
            blocked = {"failed", "halted"}.intersection(group.values())
            expired = [key for key, state in group.items() if state == "expired_unsent"]
            log = ingest_request_log.c
            has_wire = expired and conn.scalar(select(log.id).where(
                log.requested_at >= dt.datetime.combine(day, START, BEIJING),
                log.endpoint_key == "daily_bars.history", log.status != "dropped",
                func.split_part(log.dedup_key, ":", 1) == "transport",
                func.split_part(log.dedup_key, ":", 2).in_(expired)).limit(1))
            if set(group) != set(stats["active_ids"]) or blocked or has_wire:
                _stop_unsent(conn, stats["active_ids"], grant, day, tag, now)
                stats["markets"] = coverage(conn, pool, day, licence, now)
                conn.execute(
                    save.values(
                        status="partial",
                        error="daily_bars_listed_group_stopped",
                        stats=stats,
                        finished_at=now,
                    )
                )
                return
            terminal = {"done", "expired_unsent", "isolated_network"}
            if any(state not in terminal for state in group.values()):
                return
            if expired:
                if not previous or tag.endswith(f"-R{local:%Y%m%d}"):
                    hold("daily_bars_batch_expired")
                    return
                # Re-plan the same slice. The existing no-replay check excludes every
                # previous paid attempt, including settled responses with no price.
                offset = stats["group_start"]
        if offset == len(pool):
            stats["markets"] = coverage(conn, pool, day, licence, now)
            complete = bool(pool) and all(m["missing"] == 0 for m in stats["markets"].values())
            conn.execute(
                save.values(
                    status="ok" if complete else "partial", error=None, stats=stats, finished_at=now
                )
            )
            return
        if delayed_until(conn, now, "backfill", 1):
            hold("daily_bars_history_window_held")
            return
        if _halted(conn, False) or _halted(conn, True):
            hold("daily_bars_halted_or_unresolved")
            return
        if multi.held(conn, now, halt, paused):
            hold("daily_bars_priority_or_pause")
            return
        suffix = f"-R{local:%Y%m%d}" if previous else ""
        batch = multi.MultidayBatch(
            f"{PREFIX}{day:%Y%m%d}-{offset}{suffix}", PAGE_LIMIT,
            page_days=1, recheck_settled_empty=not previous,
        )
        part = pool[offset : offset + PAGE_LIMIT]
        try:
            with conn.begin_nested():
                if _group(conn, day, batch.tag):
                    raise DailyBarsPlanError("daily_bars_listed_tag_already_used")
                result = multi.schedule(
                    conn,
                    owner=owner,
                    codes=part,
                    start=day,
                    end=day,
                    batch=batch,
                    now=now,
                    apply=True,
                    grant_reader=lambda _: grant,
                )
                ids = list(_group(conn, day, batch.tag))
                if (
                    result.uncertain_days
                    or result.enqueued != result.pages
                    or len(ids) != result.enqueued
                ):
                    raise DailyBarsPlanError("daily_bars_listed_plan_unverified")
        except DailyBarsPlanError as exc:
            stats["markets"] = coverage(conn, pool, day, licence, now)
            conn.execute(
                save.values(status="partial", error=str(exc), finished_at=now, stats=stats)
            )
            return
        stats.update(
            cursor=offset + len(part),
            group_start=offset,
            active_tag=batch.tag,
            active_ids=ids,
            enqueued=stats["enqueued"] + result.enqueued,
            protected=stats["protected"] + result.protected,
        )
        conn.execute(save.values(stats=stats, error=None))


def check_group(
    conn: Connection,
    tag: str,
    day: dt.date,
    item: RowMapping,
    code: str,
) -> None:
    """Validate a scheduled page's cohort even when process() is called directly."""
    plan = conn.execute(
        select(runs.c.status, runs.c.stats).where(
            runs.c.id == _id(day),
            runs.c.step == STEP,
        )
    ).first()
    if plan is None:
        raise DailyBarsPlanError("daily_bars_listed_scope_changed")
    s = plan.stats
    if (
        plan.status != "running"
        or s.get("active_tag") != tag
        or s["owner"] != str(item["user_id"])
        or s["licence"] != str(item["source_licence_id"])
        or s["receipt_digest"] != item["receipt_digest"]
        or item["window_trading_days"] != 1 or str(item["id"]) not in s["active_ids"]
        or code not in s["pool"][s["group_start"] : s["cursor"]]
    ):
        raise DailyBarsPlanError("daily_bars_listed_scope_changed")
    if {"failed", "halted"}.intersection(_group(conn, day, tag).values()):
        raise DailyBarsPlanError("daily_bars_listed_group_stopped")


def status(conn: Connection, day: dt.date, now: dt.datetime) -> dict[str, object]:
    row = conn.execute(
        select(runs.c.status, runs.c.stats, runs.c.error).where(
            runs.c.id == _id(day),
            runs.c.step == STEP,
        )
    ).first()
    if row is None:
        return {"day": day.isoformat(), "state": "no_plan"}
    stats = row.stats
    state = row.status
    if state == "running" and now.astimezone(BEIJING).time() >= BACKFILL_LATEST_START:
        state = "window_ended"
    return {
        "day": day.isoformat(),
        "state": state,
        "issue": row.error,
        "markets": coverage(conn, stats["pool"], day, uuid.UUID(stats["licence"]), now),
        "bj": stats["bj"],
        "examined": stats["cursor"],
        "enqueued": stats["enqueued"],
        "protected": stats["protected"],
        "batch_limit": stats["batch_limit"],
    }
