"""Plan the single-day recovery for the approved owner with the original routine intent."""

from __future__ import annotations

import argparse
import datetime as dt
import uuid
from typing import cast

import redis
from sqlalchemy import select

from app.cli.daily_bars_backfill import _is_open
from app.config import Settings
from app.db.tables.market import daily_bars
from app.ingest import daily_bars as ingest
from app.ingest import daily_lists
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING, backfill_start_blocked
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import DAILY_BARS_RECOVER
from app.workers import jobs

STATUSES = (
    "readable",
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
    try:
        day = dt.date.fromisoformat(args.trade_date)
    except ValueError:
        day = None
    if day is None or day != recovery.DAY or day.isoformat() != args.trade_date:
        print("refused: trade-date not recoverable")
        return 1
    if args.apply and (args.approved_scope is None or args.max_calls is None or args.max_calls < 1):
        print("refused: approval_required")
        return 1

    stamp = now if now is not None else dt.datetime.now(dt.UTC)
    if stamp.tzinfo is None:
        print("now must be timezone-aware")
        return 1
    bj = stamp.astimezone(BEIJING)
    if args.apply and backfill_start_blocked(bj):
        print(f"refused: 北京时间最晚启动守卫 {BACKFILL_LATEST_START:%H:%M}")
        return 1

    cfg = settings if settings is not None else Settings()
    with jobs._engine(cfg).connect() as conn:
        conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
        opened = _is_open(conn, day)
        if opened is None:
            print("calendar_not_covered")
            return 1
        if not opened:
            print("refused: trade-date is not an open trading day")
            return 1
        if args.apply:
            if issue := recovery.window_issue(conn, day, stamp):
                print(f"refused: {issue}")
                return 1
            if daily_lists.STOP.exists() or ingest.HALT.exists() or ingest.ROUTINE_HALT.exists():
                print("refused: STOP_or_halt_present")
                return 1
        scopes = recovery.targets(conn, day, stamp)
        if len(scopes) != 1:
            print("refused: original_owner_not_unique")
            return 1
        universe = {code for target in scopes.values() for code in target["codes"]}
        v = daily_bars.c
        bars = select(daily_bars).where(
            v.trade_date == day, v.adj_type == "none", v.code.in_(universe)
        )
        existing = {row.code: row for row in conn.execute(bars)}
        counts = dict.fromkeys(STATUSES, 0)
        unions: dict[str, set[str]] = {status: set() for status in STATUSES}
        unfillable_reasons = {
            "suspension_unverified": "suspension_row_exists_unverified",
            "business_row_unreadable": "business_row_unreadable",
            "licence_unavailable": "licence_unavailable",
        }
        unfillable = dict.fromkeys(unfillable_reasons.values(), 0)
        missing: dict[str, list[str]] = {}
        for owner, target in scopes.items():
            requested = []
            for code in target["codes"]:
                status = recovery.bar_status(
                    conn, existing.get(code), uuid.UUID(owner), target["licence_id"], day, stamp
                )
                counts[status] += 1
                unions[status].add(code)
                if status == "missing":
                    requested.append(code)
                elif code in existing and status in unfillable_reasons:
                    unfillable[unfillable_reasons[status]] += 1
            missing[owner] = requested

    scope_sha256 = recovery.digest(day, recovery.TAG, scopes)
    total = counts["missing"]
    limit = ingest.DAILY_BARS_BACKFILL_BATCH_LIMIT
    if ingest.daily_bars_batch_budget(limit, "backfill").kind == "unset":
        print("refused: daily_bars_http_budget_unset")
        return 1
    batches = sum((len(codes) + limit - 1) // limit for codes in missing.values())
    print(f"trade_date={day}")
    print(f"recovered_at={bj.isoformat()}")
    print(f"owners={len(scopes)}")
    print(f"universe_union={len(universe)}")
    print(f"existing_union={len(existing)}")
    for status in STATUSES:
        print(f"{status}_owner_sum={counts[status]}")
        print(f"{status}_union={len(unions[status])}")
    gap_statuses = (
        "business_row_unreadable",
        "licence_unavailable",
        "suspension_unverified",
        "missing",
    )
    gap = sum(counts[s] for s in gap_statuses)
    gap_codes = set().union(*(unions[s] for s in gap_statuses))
    print(f"target={sum(counts.values())}")
    print(f"target_union={len(universe)}")
    print(f"suspended_verified={counts['suspended_verified']}")
    print(f"expected_close={gap + counts['readable']}")
    print(f"expected_close_union={len(gap_codes | unions['readable'])}")
    print(f"terminal_readable={counts['readable']}")
    print(f"terminal_readable_union={len(unions['readable'])}")
    print(f"terminal_gap={gap}")
    print(f"terminal_missing_owner_sum={gap}")
    print(f"terminal_gap_union={len(gap_codes)}")
    for reason in gap_statuses[:-1]:
        print(f"{reason}={counts[reason]}")
    print(f"unfillable_this_batch={sum(unfillable.values())}")
    print("unfillable_this_batch_reasons=" + ",".join(
        f"{reason}:{count}" for reason, count in unfillable.items() if count
    ))
    if not total and gap:
        print(f"remaining_gap={gap}")
        reasons = {s: counts[s] for s in gap_statuses[:-1]}
        print("remaining_gap_reasons=" + ",".join(f"{s}:{n}" for s, n in reasons.items() if n))
    print("batch_kind=backfill")
    print("window_trading_days=1")
    print(f"batch_limit={limit}")
    print(f"batches={batches}")
    print(f"estimated_calls={total}")
    print(f"estimated_calls_lower={len(unions['missing'])}")
    print(f"scope_sha256={scope_sha256}")
    print(f"requested_calls={total}")
    print(f"requested_calls_union={len({c for codes in missing.values() for c in codes})}")
    if not args.apply:
        print("dry-run")
        return 0
    if args.approved_scope != scope_sha256:
        print("refused: scope_changed")
        return 1
    if total > args.max_calls:
        print("refused: exceeds_approved_calls")
        return 1
    if any(len(codes) > limit for codes in missing.values()):
        print("refused: exceeds single batch")
        return 1
    if not total:
        print("nothing_to_recover")
        return 0

    client = jobs._redis(cfg) if redis_client is None else cast(redis.Redis, redis_client)
    try:
        for owner_id, requested in missing.items():
            if requested:
                jobs._push(
                    client,
                    DAILY_BARS_RECOVER,
                    {
                        "trade_date": day.isoformat(),
                        "user_id": owner_id,
                        "codes": requested,
                        "recovery": recovery.TAG,
                        "approved_scope": scope_sha256,
                        "frozen_targets": scopes,
                        "max_calls": args.max_calls,
                        "approved_on": bj.date().isoformat(),
                    },
                )
    finally:
        if redis_client is None:
            client.close()
    print(f"enqueued daily_bars_recover x{batches}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
