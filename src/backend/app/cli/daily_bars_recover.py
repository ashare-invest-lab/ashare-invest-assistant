"""Print the read-only recovery plan for the approved owner of the original intent."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.db.engine import engine_for
from app.db.tables.market import daily_bars, trading_calendar
from app.ingest import daily_bars as ingest
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_recovery as recovery

if TYPE_CHECKING:
    from app.config import Settings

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
    settings: Settings | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="daily-bars-recover", description="Print the recovery plan (dry-run)."
    )
    parser.add_argument("--trade-date", required=True)
    args = parser.parse_args(argv)
    if args.trade_date != recovery.DAY.isoformat():
        print("refused: trade-date not recoverable")
        return 1
    day = recovery.DAY

    stamp = now if now is not None else dt.datetime.now(dt.UTC)
    if stamp.tzinfo is None:
        print("now must be timezone-aware")
        return 1

    if settings is None:
        url = os.environ.get("DATABASE_URL")
    else:
        url = settings.database_url.get_secret_value() if settings.database_url else None
    if not url:
        raise RuntimeError("DATABASE_URL 未设置")

    with engine_for(url).connect() as conn:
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
        scopes = recovery.targets(conn, day, stamp)
        if len(scopes) != 1:
            print("refused: original_owner_not_unique")
            return 1
        owner_id, target = next(iter(scopes.items()))
        owner = uuid.UUID(owner_id)
        window = recovery.window_issue(conn, day, stamp)
        universe = target["codes"]
        v = daily_bars.c
        bars = select(daily_bars).where(
            v.trade_date == day, v.adj_type == "none", v.code.in_(universe)
        )
        existing = {row.code: row for row in conn.execute(bars)}
        counts = dict.fromkeys(STATUSES, 0)
        unfillable_reasons = {
            "suspension_unverified": "suspension_row_exists_unverified",
            "business_row_unreadable": "business_row_unreadable",
            "licence_unavailable": "licence_unavailable",
        }
        unfillable = dict.fromkeys(unfillable_reasons.values(), 0)
        for code in universe:
            row = existing.get(code)
            status = recovery.bar_status(conn, row, owner, target["licence_id"], day, stamp)
            counts[status] += 1
            if row is not None and status in unfillable_reasons:
                unfillable[unfillable_reasons[status]] += 1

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
    gap_reasons = ("business_row_unreadable", "licence_unavailable", "suspension_unverified")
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
    print("dry-run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
