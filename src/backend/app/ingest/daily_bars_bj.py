"""North Exchange listing, calendar and page ledger for the standalone daily history CLI."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, case, delete, func, insert, select, update

from app.db.tables.market import (
    daily_bars,
    securities,
    security_listing_status_history,
    trading_calendar,
)
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars import BJ_STORAGE_ADJUSTMENT, BjAdjustment
from app.ingest.daily_bars_plan import segments
from app.marketdata.daily_bars_outbox import CallCap
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_finality import final_daily_bar_clause

DEFAULT_PAGE_DAYS = 250  # Unverified provider limit; count only open trading days.


class BjRefusedError(Exception):
    """A fixed reason safe for CLI output."""


def open_days(conn: Connection, start: dt.date, end: dt.date) -> tuple[dt.date, ...]:
    cal = trading_calendar.c
    rows = conn.execute(
        select(cal.date, cal.is_open).where(cal.date.between(start, end)).order_by(cal.date)
    ).all()
    if len(rows) != (end - start).days + 1:
        raise BjRefusedError("calendar_not_covered")
    return tuple(day for day, opened in rows if opened)


def listed_bj_plan(
    conn: Connection, days: Sequence[dt.date],
) -> tuple[dict[str, set[dt.date]], set[str]]:
    """Use BJ's own stock pool and require evidence on every requested open day."""
    if not days:
        return {}, set()
    s, h = securities.c, security_listing_status_history.c
    listed: dict[str, set[dt.date]] = {}
    unknown: set[str] = set()
    intervals: dict[str, list[tuple[str, dt.date, dt.date | None]]] = defaultdict(list)
    for code, state, effective, until in conn.execute(
        select(h.code, h.listing_status, h.valid_from, h.valid_until)
        .join(securities, s.code == h.code)
        .where(s.exchange == "BJ", s.type == "stock")
        .order_by(h.code, h.valid_from)
    ):
        intervals[code].append((state, effective, until))
    for code, status, first, last, basis in conn.execute(
        select(s.code, s.listing_status, s.list_date, s.delist_date, s.list_date_basis)
        .where(s.exchange == "BJ", s.type == "stock")
        .order_by(s.code)
    ):
        dates = listed.setdefault(code, set())
        # NEEQ selection date is not a BJ listing start.
        first = first if basis != "neeq_select" else None
        for day in days:
            if (first is not None and day < first) or (last is not None and day >= last):
                continue
            known = next(
                (
                    state for state, effective, until in intervals[code]
                    if effective <= day and (until is None or day < until)
                ),
                None,
            )
            if known is not None:
                if known == "listed":
                    dates.add(day)
            elif not intervals[code] and first is not None and (
                status == "listed" or (status == "delisted" and last is not None)
            ):
                dates.add(day)
            else:
                unknown.add(code)
    return {code: dates for code, dates in listed.items() if dates}, unknown


def ready_days(
    conn: Connection, codes: Sequence[str], days: Sequence[dt.date],
    licence: uuid.UUID, now: dt.datetime,
) -> dict[tuple[str, str], set[dt.date]]:
    """Count final Mairui bars visible under the same grant per adjustment type."""
    b = daily_bars.c
    ready: dict[tuple[str, str], set[dt.date]] = defaultdict(set)
    if codes and days:
        for code, adj_type, day in conn.execute(
            select(b.code, b.adj_type, b.trade_date).where(
                b.code.in_(codes), b.trade_date.between(days[0], days[-1]),
                b.source == "mairui", b.source_licence_id == licence,
                b.adj_type.in_(tuple(BJ_STORAGE_ADJUSTMENT.values())),
                b.fetched_at <= now, final_daily_bar_clause(b.trade_date, b.fetched_at),
                b.is_suspended.is_(True)
                | (
                    b.is_suspended.is_(False)
                    & (b.open.is_not(None) & b.high.is_not(None) & b.low.is_not(None))
                    & (b.close.is_not(None) & b.volume.is_not(None) & b.amount.is_not(None))
                ),
            ),
        ):
            ready[code, adj_type].add(day)
    return ready


@dataclass(frozen=True)
class Page:
    code: str
    adjust: BjAdjustment
    days: tuple[dt.date, ...]
    segment_end: dt.date

    @property
    def start(self) -> dt.date:
        return self.days[0]

    @property
    def end(self) -> dt.date:
        return self.days[-1]


@dataclass(frozen=True)
class Attempt:
    start: dt.date
    end: dt.date

    def includes(self, day: dt.date) -> bool:
        return self.start <= day <= self.end


def attempted_ranges(conn: Connection, licence: uuid.UUID) -> dict[tuple[str, str], list[Attempt]]:
    """Deduplicate across tags and restarts, including narrower re-planned windows."""
    saved = pipeline_runs.c.stats
    attempts: dict[tuple[str, str], list[Attempt]] = defaultdict(list)
    for stage, stats in conn.execute(
        select(pipeline_runs.c.status, saved).where(
            pipeline_runs.c.step == BJ_HISTORY_STEP,
            saved["licence"].astext == str(licence),
        )
    ):
        start = dt.date.fromisoformat(stats["start"])
        end = dt.date.fromisoformat(
            stats["end"] if stage == "ok" else stats["segment_end"]
        )
        if end < start:
            raise BjRefusedError("bj_attempt_ledger_invalid")
        attempts[stats["code"], stats.get("adjust", "n")].append(Attempt(start, end))
    return attempts


def plan_pages(
    code: str, adjust: BjAdjustment, days: Sequence[dt.date], missing: set[dt.date], page_days: int,
) -> Iterator[Page]:
    """A ready or ineligible open day breaks a missing segment; a holiday does not."""
    segment = []
    for day in days:
        if day in missing:
            segment.append(day)
        elif segment:
            yield from _page_segment(code, adjust, segment, page_days)
            segment = []
    if segment:
        yield from _page_segment(code, adjust, segment, page_days)


def _page_segment(
    code: str, adjust: BjAdjustment, days: list[dt.date], page_days: int,
) -> Iterator[Page]:
    offsets = {day: i for i, day in enumerate(days)}
    for start, end in segments(days, page_days):
        yield Page(code, adjust, tuple(days[offsets[start] : offsets[end] + 1]), days[-1])


def previously_attempted(conn: Connection, page: Page, licence: uuid.UUID) -> bool:
    saved = pipeline_runs.c.stats
    attempted_end = case((pipeline_runs.c.status == "ok", saved["end"].astext),
                         else_=saved["segment_end"].astext)
    overlap = select(pipeline_runs.c.id).where(
        pipeline_runs.c.step == BJ_HISTORY_STEP, saved["licence"].astext == str(licence),
        saved["code"].astext == page.code,
        func.coalesce(saved["adjust"].astext, "n") == page.adjust,
        saved["start"].astext <= page.end.isoformat(),
        attempted_end >= page.start.isoformat(),
    )
    return bool(conn.scalar(select(overlap.exists())))


def reserve(
    conn: Connection, page: Page, cap: CallCap, licence: uuid.UUID, now: dt.datetime,
    *, unit_evidence: dict[str, str] | None = None,
) -> tuple[uuid.UUID, dict[str, object]]:
    stats: dict[str, object] = {
        "call_cap": cap, "licence": str(licence), "code": page.code, "adjust": page.adjust,
        "start": page.start.isoformat(), "end": page.end.isoformat(),
        "segment_end": page.segment_end.isoformat(),
        "reserved": 1, "settled": 0, "inserted": 0, "blocked": 0,
    }
    if unit_evidence is not None:
        stats["unit_evidence"] = unit_evidence
    run_id = conn.execute(
        insert(pipeline_runs).values(
            kind="daily_batch", step=BJ_HISTORY_STEP, run_date=page.end,
            status="running", started_at=now, stats=stats,
        ).returning(pipeline_runs.c.id)
    ).scalar_one()
    return run_id, stats


def release_unsent(conn: Connection, run_id: uuid.UUID) -> None:
    """Release the caller's provisional run only after a definitive pre-wire refusal."""
    removed = conn.execute(delete(pipeline_runs).where(
        pipeline_runs.c.id == run_id,
        pipeline_runs.c.step == BJ_HISTORY_STEP,
        pipeline_runs.c.status == "running",
    )).rowcount
    if removed != 1:
        raise BjRefusedError("bj_unsent_reservation_not_released")


def finish(
    conn: Connection, run_id: uuid.UUID, stats: dict[str, object], now: dt.datetime,
    *, status: str, reason: str | None = None,
) -> None:
    conn.execute(
        update(pipeline_runs).where(pipeline_runs.c.id == run_id).values(
            status=status, finished_at=now, error=reason, stats=stats,
        )
    )
