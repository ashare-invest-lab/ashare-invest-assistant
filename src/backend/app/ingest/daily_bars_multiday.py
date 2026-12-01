"""Fixed-list history requests. A durable intent covers one stock's contiguous gap."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING

from redis.exceptions import RedisError
from sqlalchemy import Connection, func, select, text

from app.db.tables.daily_bars import outbox
from app.db.tables.market import (
    daily_bars,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars_plan import BEIJING, DailyBarsPlanError, backfill_start_blocked
from app.marketdata.daily_finality import FINAL_AFTER

if TYPE_CHECKING:
    from app.marketdata.daily_bars_outbox import GrantReader


# Request-window assumption; the provider does not publish a per-response row limit.
DEFAULT_PAGE_DAYS = 250
MAX_CALLS_PER_TAG = 500


@dataclass(frozen=True)
class MultidayBatch:
    tag: str
    max_calls: int
    page_days: int = DEFAULT_PAGE_DAYS
    daily_max_calls: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.tag, str) or not re.fullmatch(r"[A-Z0-9_-]{1,32}", self.tag):
            raise DailyBarsPlanError("daily_bars_multiday_tag_invalid")
        if type(self.max_calls) is not int or not 1 <= self.max_calls <= MAX_CALLS_PER_TAG:
            raise DailyBarsPlanError("daily_bars_multiday_cap_invalid")
        if self.daily_max_calls is not None and (
            type(self.daily_max_calls) is not int or self.daily_max_calls < 1
        ):
            raise DailyBarsPlanError("daily_bars_multiday_daily_cap_invalid")
        if type(self.page_days) is not int or self.page_days < 1:
            raise DailyBarsPlanError("daily_bars_history_page_size_unverified")


def held(conn: Connection, now: dt.datetime, halt: Path, paused: Callable[[], bool] | None) -> bool:
    from app.ingest import daily_bars, daily_lists, runtime
    from app.ingest.daily_bars_routine import ITEMS, routine
    from app.ingest.state import Priority

    try:
        if (
            paused is None
            or paused()
            or daily_lists.HALT.exists()
            or halt.with_name(daily_bars.ROUTINE_HALT.name).exists()
        ):
            return True
    except (OSError, RedisError):
        return True
    core = runtime.get_ingest_core()
    if (
        core is None
        or core.engine is not conn.engine
        or core.scheduler.has_pending_before(Priority.P2)
    ):
        return True
    candidates = ITEMS.where(
        outbox.c.trade_date == now.astimezone(BEIJING).date(),
        outbox.c.kind == daily_bars.KIND,
        outbox.c.batch_kind == "daily",
        outbox.c.status.in_(("pending", "running")),
    )
    return any(routine(conn, item) for item in conn.execute(candidates).mappings())


def session_digest(days: Sequence[dt.date]) -> str:
    return hashlib.sha256(",".join(d.isoformat() for d in days).encode()).hexdigest()


def remaining_calls(
    conn: Connection,
    batch: MultidayBatch,
    now: dt.datetime,
    current: uuid.UUID | None = None,
) -> tuple[int, str]:
    """Across all dates charge this tag, across all tags charge the Beijing day's backfills.

    At the wire the caller holds the shared exclusive lease. A different run's uncertain
    charge cannot be safely reconciled here. Never refund it or send its page again.
    """
    start = dt.datetime.combine(now.astimezone(BEIJING).date(), dt.time(), BEIJING)
    stats = pipeline_runs.c.stats
    today = (outbox.c.created_at >= start) & (outbox.c.created_at < start + dt.timedelta(days=1))
    same_tag = stats["call_cap"]["tag"].astext == batch.tag
    rows = conn.execute(
        select(
            outbox.c.id,
            outbox.c.attempted_at,
            stats["reserved"],
            stats["settled"],
            stats["call_cap"]["max_calls"],
            stats["multiday_daily_limit"],
            today,
            same_tag,
        )
        .join_from(outbox, pipeline_runs)
        .where(outbox.c.batch_kind == "backfill", today | same_tag)
    )
    tag_used = day_used = 0
    day_ceiling = batch.daily_max_calls
    for ident, attempted, reserved, settled, tag_limit, day_limit, in_day, tagged in rows:
        if in_day and day_limit is not None:
            if (
                type(day_limit) is not int
                or day_limit < 1
                or (day_ceiling is not None and day_limit != day_ceiling)
            ):
                return 0, "daily_bars_budget_mismatch"
            day_ceiling = day_limit
        if tagged and (type(tag_limit) is not int or tag_limit != batch.max_calls):
            return 0, "daily_bars_budget_mismatch"
        if reserved is None and attempted is None and settled is None:
            continue
        if (
            type(reserved) is not int
            or reserved < 0
            or (settled is not None and (type(settled) is not int or not 0 <= settled <= reserved))
            or (attempted and not reserved)
            or (ident != current and reserved and settled != reserved)
        ):
            return 0, "daily_bars_unverified_attempt"
        if in_day:
            day_used += reserved
        if tagged:
            tag_used += reserved
    tag_left = batch.max_calls - tag_used
    if day_ceiling is not None and day_ceiling - day_used < tag_left:
        return max(0, day_ceiling - day_used), "daily_bars_daily_cap_reached"
    return max(0, tag_left), "daily_bars_call_cap_reached"


def missing_runs(days: Sequence[dt.date], missing: set[dt.date]) -> Iterator[tuple[dt.date, ...]]:
    for needed, run in groupby(days, key=missing.__contains__):
        if needed:
            yield tuple(run)


def open_days(conn: Connection, start: dt.date, end: dt.date) -> tuple[dt.date, ...]:
    c = trading_calendar.c
    rows = conn.execute(
        select(c.date, c.is_open).where(c.date.between(start, end)).order_by(c.date)
    ).all()
    if end < start or len(rows) != (end - start).days + 1:
        raise DailyBarsPlanError("calendar_not_covered")
    return tuple(day for day, opened in rows if opened)


def missing_days(conn: Connection, code: str, first: dt.date, last: dt.date) -> set[dt.date]:
    """The listed pool is evaluated on each session. Preserve even early or foreign rows."""
    c, s, h, b = trading_calendar.c, securities.c, security_listing_status_history.c, daily_bars.c
    existing = select(b.code).where(b.code == code, b.trade_date == c.date, b.adj_type == "none")
    dates = (
        select(c.date)
        .select_from(
            trading_calendar.join(securities, s.code == code).outerjoin(
                security_listing_status_history,
                (h.code == s.code)
                & (h.valid_from <= c.date)
                & (h.valid_until.is_(None) | (h.valid_until > c.date)),
            )
        )
        .where(
            c.date.between(first, last),
            c.is_open.is_(True),
            s.type == "stock",
            s.list_date.is_not(None) | h.code.is_not(None),
            s.exchange == code[-2:],
            s.list_date.is_(None) | (s.list_date <= c.date),
            s.delist_date.is_(None) | (s.delist_date > c.date),
            func.coalesce(h.listing_status, s.listing_status) == "listed",
            ~existing.exists(),
        )
    )
    return set(conn.scalars(dates))


@dataclass(frozen=True)
class Schedule:
    missing: int
    pages: int
    enqueued: int
    available_calls: int
    limit_issue: str | None


def schedule(
    conn: Connection,
    *,
    owner: uuid.UUID,
    codes: Sequence[str],
    start: dt.date,
    end: dt.date,
    batch: MultidayBatch,
    now: dt.datetime,
    apply: bool,
    grant_reader: GrantReader | None = None,
) -> Schedule:
    from app.ingest import daily_bars as fetcher
    from app.marketdata.daily_bars_outbox import enqueue

    if now.utcoffset() is None:
        raise ValueError("multiday clock must include timezone")
    local = now.astimezone(BEIJING)
    if end > local.date() or (end == local.date() and local.time() < FINAL_AFTER):
        raise DailyBarsPlanError("daily_bars_not_final")
    if apply and backfill_start_blocked(now):
        raise DailyBarsPlanError("daily_bars_batch_expired")
    ordered = sorted(set(codes))
    if not ordered:
        raise DailyBarsPlanError("daily_bars_multiday_empty_list")
    for code in ordered:
        if code.endswith(".BJ"):
            raise DailyBarsPlanError("daily_bars_multiday_sh_sz_only")
        fetcher.history_path(code)
    days = open_days(conn, start, end)
    if apply:
        # Serialize approval identity on first use as well as subsequent submissions.
        # The consumer separately rechecks both ledgers while holding the wire lease.
        for scope in (f"day:{local.date()}", f"tag:{batch.tag}"):
            conn.execute(
                text(
                    "SELECT pg_advisory_xact_lock(hashtext('daily_bars_multiday'),"
                    " hashtext(:scope))"
                ),
                {"scope": scope},
            )
    available, reason = remaining_calls(conn, batch, now)
    room = available
    cells = pages = enqueued = 0
    for code in ordered:
        for run in missing_runs(days, missing_days(conn, code, start, end)):
            cells += len(run)
            run_pages = (len(run) + batch.page_days - 1) // batch.page_days
            pages += run_pages
            if apply and room > 0:
                enqueued += enqueue(
                    conn,
                    trade_date=run[-1],
                    user_id=owner,
                    window_trading_days=len(run),
                    batch_kind="backfill",
                    codes=[code],
                    multiday=batch,
                    multiday_days=run,
                    grant_reader=grant_reader,
                    now=now,
                )
                room -= run_pages
    return Schedule(cells, pages, enqueued, available, reason if cells and not available else None)
