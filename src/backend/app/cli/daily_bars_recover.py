"""Plan the single-day recovery from each approved owner's current routine scope."""

from __future__ import annotations

import argparse
import datetime as dt
from typing import cast

import redis
from sqlalchemy import select

from app.cli.daily_bars_backfill import _APPLY_LOCK_END, _APPLY_LOCK_START, _is_open
from app.config import Settings
from app.db.tables.market import daily_bars
from app.ingest import daily_bars as ingest
from app.ingest import daily_lists
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING, backfill_start_blocked
from app.marketdata.daily_bars import DAILY_BARS_RECOVER, _approved_owners, daily_universe
from app.workers import jobs

RECOVERABLE_DATES = frozenset({dt.date(2026, 11, 30)})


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
    args = parser.parse_args(argv)
    try:
        day = dt.date.fromisoformat(args.trade_date)
    except ValueError:
        day = None
    if day is None or day not in RECOVERABLE_DATES or day.isoformat() != args.trade_date:
        print("refused: trade-date not recoverable")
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
        existing_keys = select(daily_bars.c.code).where(
            daily_bars.c.trade_date == day,
            daily_bars.c.adj_type == "none",
            daily_bars.c.code.in_(universe),
        )
        existing = set(conn.scalars(existing_keys))

    missing = {owner: sorted(codes - existing) for owner, codes in scopes.items()}
    total = sum(map(len, missing.values()))
    limit = ingest.DAILY_BARS_BACKFILL_BATCH_LIMIT
    if ingest.daily_bars_batch_budget(limit, "backfill").kind == "unset":
        print("refused: daily_bars_http_budget_unset")
        return 1
    batches = sum((len(codes) + limit - 1) // limit for codes in missing.values())
    distinct_missing = len(universe) - len(existing)
    print(f"trade_date={day}")
    print(f"recovered_at={bj.isoformat()}")
    print(f"owners={len(scopes)}")
    print(f"universe_union={len(universe)}")
    print(f"existing_union={len(existing)}")
    print(f"missing_union={distinct_missing}")
    print(f"missing_owner_sum={total}")
    print("batch_kind=backfill")
    print("window_trading_days=1")
    print(f"batch_limit={limit}")
    print(f"batches={batches}")
    print(f"estimated_calls={total}")
    print(f"estimated_calls_lower={distinct_missing}")
    if not args.apply:
        print("dry-run")
        return 0
    if any(len(codes) > limit for codes in missing.values()):
        print("refused: exceeds single batch")
        return 1
    if not total:
        print("nothing_to_recover")
        return 0

    client = jobs._redis(cfg) if redis_client is None else cast(redis.Redis, redis_client)
    try:
        for owner, codes in missing.items():
            if codes:
                jobs._push(client, DAILY_BARS_RECOVER, {
                    "trade_date": day.isoformat(),
                    "user_id": str(owner),
                    "codes": codes,
                    "recovery": "d1-1130",
                })
    finally:
        if redis_client is None:
            client.close()
    print(f"enqueued daily_bars_recover x{batches}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
