"""Plan the single-day recovery from each approved owner's current routine scope."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import uuid
from typing import Any, cast

import redis
from sqlalchemy import Row, select

from app.cli.daily_bars_backfill import _APPLY_LOCK_END, _APPLY_LOCK_START, _is_open
from app.config import Settings
from app.db.tables.market import daily_bars
from app.ingest import daily_bars as ingest
from app.ingest import daily_lists
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING, backfill_start_blocked
from app.marketdata.daily_bars import DAILY_BARS_RECOVER, _approved_owners, daily_universe
from app.marketdata.daily_snapshot import active_licence_id
from app.workers import jobs

RECOVERABLE_DATES = frozenset({dt.date(2026, 11, 30)})
RECOVERY = "d1-1130"
STATUSES = (
    "readable", "suspended_verified", "business_row_unreadable", "licence_unavailable", "missing",
)


def _status(
    row: Row[*tuple[Any, ...]] | None, licence: uuid.UUID | None,
    close_time: dt.datetime, now: dt.datetime,
) -> str:
    if licence is None:
        return "licence_unavailable"
    if row is None:
        return "missing"
    if row.source == "mairui" and row.source_licence_id == licence:
        if row.is_suspended is True:
            return "suspended_verified"
        if (
            row.is_suspended is False
            and None not in (row.open, row.high, row.low, row.close)
            and row.fetched_at is not None
            and close_time <= row.fetched_at <= now
        ):
            return "readable"
    return "business_row_unreadable"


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
    if day is None or day not in RECOVERABLE_DATES or day.isoformat() != args.trade_date:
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
            if _APPLY_LOCK_START <= bj.time() < _APPLY_LOCK_END:
                today_open = _is_open(conn, bj.date())
                if today_open is None:
                    print("calendar_not_covered")
                    return 1
                if today_open:
                    print("refused: open-day 17:00-17:45 Beijing lock window")
                    return 1
            if daily_lists.STOP.exists() or ingest.HALT.exists():
                print("refused: STOP_or_halt_present")
                return 1
        scopes = {owner: set(daily_universe(conn, owner, day)) for owner in _approved_owners(conn)}
        universe = {code for codes in scopes.values() for code in codes}
        v = daily_bars.c
        bars = select(
            v.code, v.source, v.source_licence_id, v.is_suspended,
            v.open, v.high, v.low, v.close, v.fetched_at,
        ).where(v.trade_date == day, v.adj_type == "none", v.code.in_(universe))
        existing = {row.code: row for row in conn.execute(bars)}
        close_time = dt.datetime.combine(day, dt.time(15), BEIJING)
        counts = dict.fromkeys(STATUSES, 0)
        unions: dict[str, set[str]] = {status: set() for status in STATUSES}
        missing: dict[str, list[str]] = {}
        for owner, codes in scopes.items():
            licence = active_licence_id(conn, owner, stamp)
            requested = []
            for code in sorted(codes):
                status = _status(existing.get(code), licence, close_time, stamp)
                counts[status] += 1
                unions[status].add(code)
                if status == "missing":
                    requested.append(code)
            missing[str(owner)] = requested

    scope = {"trade_date": day.isoformat(), "recovery": RECOVERY, "owners": missing}
    canonical = json.dumps(scope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    scope_sha256 = hashlib.sha256(canonical).hexdigest()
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
    print("batch_kind=backfill")
    print("window_trading_days=1")
    print(f"batch_limit={limit}")
    print(f"batches={batches}")
    print(f"estimated_calls={total}")
    print(f"estimated_calls_lower={len(unions['missing'])}")
    print(f"scope_sha256={scope_sha256}")
    print(f"requested_calls={total}")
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
                jobs._push(client, DAILY_BARS_RECOVER, {
                    "trade_date": day.isoformat(),
                    "user_id": owner_id,
                    "codes": requested,
                    "recovery": RECOVERY,
                })
    finally:
        if redis_client is None:
            client.close()
    print(f"enqueued daily_bars_recover x{batches}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
