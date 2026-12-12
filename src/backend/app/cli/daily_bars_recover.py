"""Plan recovery for the original owner and enqueue it with explicit approval."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import uuid
from typing import cast

import redis
from sqlalchemy import select

from app.config import Settings
from app.db.engine import engine_for
from app.db.tables.market import daily_bars, trading_calendar
from app.ingest import daily_bars as ingest
from app.ingest import daily_bars_consumer, daily_lists
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import DAILY_BARS_RECOVER
from app.workers import jobs

STATUSES = (
    "readable",
    "early_not_final",
    "suspended_verified",
    "business_row_unreadable",
    "licence_unavailable",
    "suspension_unverified",
    "missing",
)


def main(
    argv: list[str] | None = None,
    *,
    now: dt.datetime | None = None,
    redis_client: object | None = None,
    settings: Settings | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="daily-bars-recover")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--approved-scope")
    parser.add_argument("--max-calls", type=int)
    args = parser.parse_args(argv)
    if args.trade_date != recovery.DAY.isoformat():
        print("refused: trade-date not recoverable")
        return 1
    day = recovery.DAY
    if args.apply and (not args.approved_scope or not args.max_calls or args.max_calls < 1):
        print("refused: approval_required")
        return 1

    stamp = now if now is not None else dt.datetime.now(dt.UTC)
    if stamp.tzinfo is None:
        print("now must be timezone-aware")
        return 1

    if settings is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL 未设置")
        engine = engine_for(url)
    else:
        engine = jobs._engine(settings)

    with engine.connect() as conn:
        conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        opened = conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        )
        if opened is None:
            print("calendar_not_covered")
            return 1
        if not opened:
            print("refused: trade-date is not an open trading day")
            return 1
        window = recovery.window_issue(conn, day, stamp)
        if args.apply:
            if window:
                print(f"refused: {window}")
                return 1
            if (
                daily_lists.STOP.exists() or ingest.HALT.exists() or ingest.ROUTINE_HALT.exists()
                or daily_bars_consumer._halted(conn, True, uncertain_blocks=False)
                or daily_bars_consumer._halted(conn, False, uncertain_blocks=False)
            ):
                print("refused: STOP_or_halt_present")
                return 1
        scopes = recovery.targets(conn, day, stamp)
        if len(scopes) != 1:
            print("refused: original_owner_not_unique")
            return 1
        owner_id, target = next(iter(scopes.items()))
        owner = uuid.UUID(owner_id)
        universe = target["codes"]
        v = daily_bars.c
        bars = select(daily_bars).where(
            v.trade_date == day, v.adj_type == "none", v.code.in_(universe)
        )
        existing = {row.code: row for row in conn.execute(bars)}
        counts = dict.fromkeys(STATUSES, 0)
        unfillable_reasons = recovery.UNFILLABLE_REASONS
        unfillable = dict.fromkeys(unfillable_reasons.values(), 0)
        requested = []
        for code in universe:
            row = existing.get(code)
            status = recovery.bar_status(conn, row, owner, target["licence_id"], day, stamp)
            counts[status] += 1
            if status == "missing":
                requested.append(code)
            elif row is not None and status in unfillable_reasons:
                unfillable[unfillable_reasons[status]] += 1
        cap_ok = not (args.apply and requested) or recovery.cap_available(
            conn, recovery.TAG, args.max_calls, additional=1
        )

    scope_sha256 = recovery.digest(day, recovery.TAG, scopes)
    total = counts["missing"]
    limit = ingest.DAILY_BARS_BACKFILL_BATCH_LIMIT
    if ingest.daily_bars_batch_budget(limit, "backfill").kind == "unset":
        print("refused: daily_bars_http_budget_unset")
        return 1
    batches = (total + limit - 1) // limit
    print(f"trade_date={day}")
    print(f"recovered_at={stamp.astimezone(BEIJING).isoformat()}")
    print(f"window_issue={window or ''}")
    print(f"owners={len(scopes)}")
    print(f"universe_union={len(universe)}")
    print(f"existing_union={len(existing)}")
    # Each code belongs to the sole owner, so owner counts equal union counts.
    for status, count in counts.items():
        print(f"{status}_owner_sum={count}")
        print(f"{status}_union={count}")
    expected = len(universe) - counts["suspended_verified"]
    readable = counts["readable"]
    gap = expected - readable
    print(f"target={len(universe)}")
    print(f"target_union={len(universe)}")
    print(f"suspended_verified={counts['suspended_verified']}")
    print(f"expected_close={expected}")
    print(f"expected_close_union={expected}")
    print(f"terminal_readable={readable}")
    print(f"terminal_readable_union={readable}")
    print(f"terminal_gap={gap}")
    print(f"terminal_missing_owner_sum={gap}")
    print(f"terminal_gap_union={gap}")
    gap_reasons = (
        "business_row_unreadable", "licence_unavailable", "suspension_unverified",
        "early_not_final",
    )
    for reason in gap_reasons:
        print(f"{reason}={counts[reason]}")
    print(f"unfillable_this_batch={sum(unfillable.values())}")
    print("unfillable_this_batch_reasons=" + ",".join(
        f"{reason}:{count}" for reason, count in unfillable.items() if count
    ))
    if not total and gap:
        print(f"remaining_gap={gap}")
        print("remaining_gap_reasons=" + ",".join(
            f"{reason}:{counts[reason]}" for reason in gap_reasons if counts[reason]
        ))
    print("batch_kind=backfill")
    print("window_trading_days=1")
    print(f"batch_limit={limit}")
    print(f"batches={batches}")
    print(f"estimated_calls={total}")
    print(f"estimated_calls_lower={total}")
    print(f"scope_sha256={scope_sha256}")
    print(f"requested_calls={total}")
    print(f"requested_calls_union={total}")
    if not args.apply:
        print("dry-run")
        return 0
    if args.approved_scope != scope_sha256:
        print("refused: scope_changed")
        return 1
    if not cap_ok or total > args.max_calls:
        print("refused: exceeds_approved_calls")
        return 1
    if total > limit:
        print("refused: exceeds single batch")
        return 1
    if not total:
        print("nothing_to_recover")
        return 0
    client = jobs._redis(settings or Settings()) if redis_client is None else cast(
        redis.Redis, redis_client
    )
    try:
        jobs._push(client, DAILY_BARS_RECOVER, {
            "trade_date": day.isoformat(), "user_id": owner_id, "codes": requested,
            "recovery": recovery.TAG, "approved_scope": scope_sha256, "frozen_targets": scopes,
            "max_calls": args.max_calls,
            "approved_on": stamp.astimezone(BEIJING).date().isoformat(),
        }, approved_at=stamp)
    finally:
        if redis_client is None:
            client.close()
    print(f"enqueued daily_bars_recover x{batches}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
