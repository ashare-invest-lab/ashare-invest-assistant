"""M1 trading-calendar ingest through the controlled Mairui egress (no scheduler hook).

Design:
- path is exactly ``/tcalendar/list/{年份}/`` with a four-digit year;
- all HTTP goes through :mod:`app.ingest.egress`; callers inject a fake transport in
  tests (the egress module contract);
- a response is the list of open days for the requested year.  We write every
  calendar day for that year, with ``is_open`` true only for returned days, matching
  the existing ``trading_calendar`` semantics used by ``market_clock``;
- a 404 (or an empty list) means the year is not published yet: it is recorded as
  ``unpublished``, not raised as an error;
- repeated collection keeps ``first_seen_at`` and only refreshes ``fetched_at``;
  a changed ``is_open`` starts a new first_seen_at and is kept as a new version by
  the raw response in ``market.raw_payloads`` (the table itself keeps the current
  value because readers require one row per date).

This module does not register a beat/worker task, does not expose ``--apply`` and
never clears HALT/upstream_halted.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sqlalchemy import Connection, Engine, case, func
from sqlalchemy.dialects.postgresql import insert

from app.db.tables.market import raw_payloads, trading_calendar
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.egress import EgressLease
from app.ingest.state import Priority
from app.ingest.upstream import Signal

SOURCE = "mairui"
PATH_TEMPLATE = "/tcalendar/list/{year}/"
_ENDPOINT = "/tcalendar/list/{年份}/"
_DEFAULT_PRIORITY = Priority.P2
_DEFER_CODES = frozenset(
    {
        "higher_priority_pending",
        "shared_pause",
        "shared_rate_limited",
        "shared_limiter_unavailable",
    }
)
_BEIJING = dt.timezone(dt.timedelta(hours=8))
_YEAR_RE = re.compile(r"[0-9]{4}")
_DAY_RE = re.compile(r"[0-9]{8}")


class CalendarIngestError(RuntimeError):
    """An upstream response that is not a usable calendar year."""


class CalendarPayloadError(ValueError):
    """A 200 response whose body is not a list of YYYYMMDD open days."""


@dataclass(frozen=True)
class YearResult:
    year: int
    status: Literal["written", "unpublished", "deferred"]
    open_days: int
    written_days: int
    retry_at: dt.datetime | None = None
    remaining_years: tuple[int, ...] = ()


def year_path(year: int) -> str:
    """Return the Mairui path for a four-digit year; reject anything else."""
    if type(year) is not int or not _YEAR_RE.fullmatch(str(year)):
        raise ValueError("trading-calendar year must have exactly four digits")
    return PATH_TEMPLATE.format(year=year)


def parse_open_days(body: object, *, year: int) -> list[dt.date]:
    """Parse the documented JSON array of YYYYMMDD open days.

    The endpoint returns trading days only.  Unknown shapes raise
    :class:`CalendarPayloadError`; dates outside ``year`` are rejected so a wrong
    response can never rewrite another year.
    """
    if not isinstance(body, list):
        raise CalendarPayloadError("trading-calendar body must be a JSON array")
    days: set[dt.date] = set()
    for item in body:
        text = str(item).strip()
        if not _DAY_RE.fullmatch(text):
            raise CalendarPayloadError("trading-calendar day must be YYYYMMDD")
        try:
            day = dt.date(int(text[:4]), int(text[4:6]), int(text[6:8]))
        except ValueError as exc:
            raise CalendarPayloadError("trading-calendar day is not a real date") from exc
        if day.year != year:
            raise CalendarPayloadError("trading-calendar day outside requested year")
        days.add(day)
    return sorted(days)


def year_rows(year: int, open_days: Iterable[dt.date]) -> list[tuple[dt.date, bool]]:
    """Materialise every day of ``year``; only returned days are open."""
    start = dt.date(year, 1, 1)
    end = dt.date(year, 12, 31)
    opens = set(open_days)
    count = (end - start).days + 1
    return [
        (start + dt.timedelta(days=offset), start + dt.timedelta(days=offset) in opens)
        for offset in range(count)
    ]


def _body_json(body: object) -> str:
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def store_raw_payload(
    conn: Connection,
    *,
    year: int,
    status: int,
    body: object,
    now: dt.datetime,
) -> None:
    """Keep the upstream response in ``market.raw_payloads`` (never in Git)."""
    body_text = _body_json(body)
    conn.execute(
        insert(raw_payloads).values(
            endpoint=_ENDPOINT,
            params_hash=hashlib.sha256(str(year).encode("ascii")).hexdigest(),
            fetched_at=now,
            status=str(status),
            body=body,
            body_hash=hashlib.sha256(body_text.encode("utf-8")).hexdigest(),
        )
    )


def write_year(
    conn: Connection,
    *,
    year: int,
    open_days: Sequence[dt.date],
    now: dt.datetime,
) -> int:
    """Upsert one year and preserve first_seen_at until a value actually changes.

    New rows get ``first_seen_at=fetched_at=now``.  Existing rows with the same
    ``is_open`` keep ``first_seen_at`` (filling it only if it was NULL) and only
    refresh ``fetched_at``.  A differing value starts a new first_seen_at; the old
    response remains in raw_payloads, which is the version trail.
    """
    rows = [
        {
            "date": day,
            "is_open": is_open,
            "source": SOURCE,
            "first_seen_at": now,
            "fetched_at": now,
        }
        for day, is_open in year_rows(year, open_days)
    ]
    if not rows:
        return 0
    stmt = insert(trading_calendar).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[trading_calendar.c.date],
        set_={
            "is_open": stmt.excluded.is_open,
            "source": stmt.excluded.source,
            "first_seen_at": case(
                (
                    trading_calendar.c.is_open.is_distinct_from(stmt.excluded.is_open),
                    stmt.excluded.first_seen_at,
                ),
                else_=func.coalesce(trading_calendar.c.first_seen_at, stmt.excluded.first_seen_at),
            ),
            "fetched_at": stmt.excluded.fetched_at,
        },
    )
    conn.execute(stmt)
    return len(rows)


def _call(
    engine: Engine,
    *,
    year: int,
    lease: EgressLease | None,
    core: IngestCore | None,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    secret: str,
    clock: Callable[[], dt.datetime],
    sender: Callable[..., tuple[int, object]] | None,
    stop: Path,
    halt: Path,
) -> egress.EgressResult:
    if sender is None:
        return egress.mairui_get(
            lease=lease,
            core=core,
            engine=engine,
            licence_id=licence_id,
            user_id=user_id,
            path=year_path(year),
            secret=secret,
            priority=_DEFAULT_PRIORITY,
            clock=clock,
            stop=stop,
            halt=halt,
        )
    # Reuse the A1S-registered daily_lists seam: transport injection must not
    # appear as a direct mairui_get(transport=...) call in a new app module.
    return daily_lists.daily_bars_seam(
        egress.mairui_get,
        lease=lease,
        core=core,
        engine=engine,
        licence_id=licence_id,
        user_id=user_id,
        path=year_path(year),
        secret=secret,
        priority=_DEFAULT_PRIORITY,
        clock=clock,
        stop=stop,
        halt=halt,
        sender=sender,
    )


def collect_year(
    engine: Engine,
    year: int,
    *,
    lease: EgressLease | None,
    core: IngestCore | None,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    secret: str,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    sender: Callable[..., tuple[int, object]] | None = None,
    stop: Path = daily_lists.STOP,
    halt: Path = daily_lists.HALT,
) -> YearResult:
    """Fetch and store one year. A 404/empty response is ``unpublished``.

    A shared-limiter/P2 yield means the page was not sent: it must not create a
    raw row, count as a failure, write HALT, or enter 103/429 handling.  The
    caller may retry at ``retry_at`` when it is set; otherwise this is a normal
    deferred finish (mirrors daily_bars_consumer.py:641-648).
    """
    try:
        result = _call(
            engine,
            year=year,
            lease=lease,
            core=core,
            licence_id=licence_id,
            user_id=user_id,
            secret=secret,
            clock=clock,
            sender=sender,
            stop=stop,
            halt=halt,
        )
    except egress.EgressDenied as exc:
        if exc.code in _DEFER_CODES:
            return YearResult(year, "deferred", 0, 0, retry_at=exc.until)
        raise
    now = clock()
    if result.status == 404:
        if result.signal is not Signal.CLIENT_ERROR:
            raise CalendarIngestError(
                f"trading-calendar year {year} 404 carries {result.signal.value}"
            )
        # A plain 404 is "not published yet".  The upstream body is not trusted
        # here (it can echo credentials), so persist only a fixed safe receipt.
        with engine.begin() as conn:
            store_raw_payload(
                conn,
                year=year,
                status=result.status,
                body={"status": 404, "unpublished": True},
                now=now,
            )
        return YearResult(year=year, status="unpublished", open_days=0, written_days=0)
    if result.status != 200 or result.signal is not Signal.OK:
        raise CalendarIngestError(
            f"trading-calendar year {year} failed: http {result.status} / {result.signal.value}"
        )
    open_days = parse_open_days(result.body, year=year)
    if not open_days:
        with engine.begin() as conn:
            store_raw_payload(conn, year=year, status=result.status, body=result.body, now=now)
        return YearResult(year=year, status="unpublished", open_days=0, written_days=0)
    with engine.begin() as conn:
        store_raw_payload(conn, year=year, status=result.status, body=result.body, now=now)
        written = write_year(conn, year=year, open_days=open_days, now=now)
    return YearResult(year=year, status="written", open_days=len(open_days), written_days=written)


def collect_years(
    engine: Engine,
    years: Sequence[int],
    *,
    lease: EgressLease | None,
    core: IngestCore | None,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    secret: str,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    sender: Callable[..., tuple[int, object]] | None = None,
    stop: Path = daily_lists.STOP,
    halt: Path = daily_lists.HALT,
) -> list[YearResult]:
    """Collect an explicit year list (history backfill or rolling current/next)."""
    if not years:
        raise ValueError("at least one trading-calendar year is required")
    unique = sorted({int(year) for year in years})
    for year in unique:
        year_path(year)
    results: list[YearResult] = []
    for index, year in enumerate(unique):
        result = collect_year(
            engine,
            year,
            lease=lease,
            core=core,
            licence_id=licence_id,
            user_id=user_id,
            secret=secret,
            clock=clock,
            sender=sender,
            stop=stop,
            halt=halt,
        )
        results.append(result)
        if result.status == "deferred":
            results[-1] = replace(result, remaining_years=tuple(unique[index + 1 :]))
            break
    return results


def rolling_years(now: dt.datetime) -> list[int]:
    """The daily pair from the plan: current Beijing year and next year."""
    current = now.astimezone(_BEIJING).year
    return [current, current + 1]


def task(
    engine: Engine,
    years: Sequence[int],
    *,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    core: IngestCore | None,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    sender: Callable[..., tuple[int, object]] | None = None,
    stop: Path = daily_lists.STOP,
    halt: Path = daily_lists.HALT,
    secret_loader: Callable[[Engine, uuid.UUID], str] = daily_lists.credential,
) -> list[YearResult]:
    """Scheduler-callable entry point; intentionally NOT registered in beat/worker.

    The caller supplies the licence/user and an IngestCore; the function only takes
    the shared single-egress lease and the normal shared limiter.  Real HTTP only
    happens when ``sender`` is omitted, so tests always inject a fake transport.
    """
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise CalendarIngestError("single_egress_not_held")
        secret = secret_loader(engine, licence_id)
        try:
            return collect_years(
                engine,
                years,
                lease=lease,
                core=core,
                licence_id=licence_id,
                user_id=user_id,
                secret=secret,
                clock=clock,
                sender=sender,
                stop=stop,
                halt=halt,
            )
        finally:
            secret = ""
