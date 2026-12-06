"""History scheduling; database intents survive lost Redis wakeups."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import redis
from sqlalchemy import Connection

from app.ingest.daily_bars_plan import BEIJING
from app.reports.service import covered


class HistoryWindowDeferredError(RuntimeError):
    """An unsent page reached the protected open-day history window."""


def benchmark_before_report(now: dt.datetime) -> bool:
    """17:15 personal close admission through, but excluding, the 17:30 report slot."""
    return dt.time(17, 15) <= now.astimezone(BEIJING).time() < dt.time(17, 30)


def delayed_until(
    conn: Connection, now: dt.datetime, batch_kind: str, window: int | None
) -> dt.datetime | None:
    if batch_kind != "backfill" and window is None:
        return None
    until = protected_until(now)
    return until if until and covered(conn, until.date()) else None


def protected_until(now: dt.datetime, *, realtime_tail: bool = False) -> dt.datetime | None:
    """Pure open-day schedule, also usable after the last blocking authorization check."""
    local = now.astimezone(BEIJING)
    afternoon_end = dt.time(15) if realtime_tail else dt.time(14, 57)
    for start, end in ((dt.time(9, 30), dt.time(11, 30)), (dt.time(13), afternoon_end),
                       (dt.time(17), dt.time(17, 45))):
        if start <= local.time() < end:
            return dt.datetime.combine(local.date(), end, BEIJING)
    return None


def delay(
    client: redis.Redis, args: dict[str, Any], until: dt.datetime,
    *, approved_at: str | None = None,
) -> None:
    # Stable member: repeated polls or Redis failures never multiply wakeups.
    args = {
        "user_id": None,
        "window_trading_days": None,
        "batch_kind": "daily",
        "batch_seq": 0,
        **args,
    }
    body = {"task": "daily_bars_fetch", "args": args, "enqueued_at": int(until.timestamp())}
    if "recovery" in args:
        from app.marketdata.daily_bars_recovery import APPROVAL_FIELDS

        fields = ("trade_date", "user_id", "codes", "recovery", *APPROVAL_FIELDS)
        body.update(task="daily_bars_recover", args={k: args[k] for k in fields if k in args})
        if approved_at is not None:
            body["approved_at"] = approved_at
    client.zadd("jobs:delayed", {json.dumps(body, sort_keys=True): until.timestamp()})
