"""Single-symbol, same-day 1m bars through the controlled Mairui egress."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

from sqlalchemy import Connection, Engine, Table, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.bj_offline_volume import CodeReject, market_of
from app.db.base import MONEY_MAX as _MAX_VALUE
from app.db.tables.market import minute_bars, minute_opening_auctions
from app.ingest import daily_bars, daily_bars_consumer, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_lists import DailyHaltError
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.master import daily_delivery, vendor

MINUTE_BARS_TODAY_BATCH_LIMIT = 0
LIVE_CALL_BUDGETS = range(1, 6)
_SOURCE = "mairui"
_FIELDS = dict(zip("ohlcva", ("open", "high", "low", "close", "volume", "amount"), strict=True))
_LOG = logging.getLogger(__name__)


def today_path(code: str, level: int = 1) -> str:
    if type(level) is not int or level != 1:
        raise ValueError("minute-bars today supports level 1 only")
    if isinstance(code, str) and re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code):
        try:
            if market_of(code[:6]) == code[-2:]:
                return f"/hsstock/today/{code[:6]}/{level}/"
        except CodeReject:
            pass
    raise ValueError("minute-bars today requires a valid SH or SZ A-share code")


def check_today_date(day: dt.date, now: dt.datetime) -> None:
    if now.astimezone(BEIJING).date() != day:
        raise DailyHaltError("minute-bars today requires the current Beijing date")


@dataclass(frozen=True)
class MinuteBar:
    code: str
    ts: dt.datetime
    ohlcva: dict[str, Decimal | None]


@dataclass(frozen=True)
class TodayResult:
    bars: tuple[MinuteBar, ...]
    rejected: int
    written: int = 0


def _bar_end(value: object) -> dt.datetime:
    if not isinstance(value, (str, int)):
        raise ValueError("invalid bar timestamp")
    raw = str(value).strip()
    if re.fullmatch(r"[0-9]{12}", raw):
        ts = dt.datetime.strptime(raw, "%Y%m%d%H%M")
        # strptime accepts some unpadded fields, so require an exact round trip.
        if ts.strftime("%Y%m%d%H%M") != raw:
            raise ValueError("invalid compact bar timestamp")
    else:
        ts = dt.datetime.fromisoformat(raw)
    return ts.replace(tzinfo=BEIJING) if ts.tzinfo is None else ts.astimezone(BEIJING)


def _value(value: object, *, nullable: bool) -> Decimal | None:
    if nullable and value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise ValueError("invalid bar value")
    number = Decimal(str(value))
    if not number.is_finite() or not 0 <= number <= _MAX_VALUE:
        raise ValueError("invalid bar value")
    if number != number.quantize(Decimal("0.0001")):
        raise ValueError("bar value exceeds storage precision")
    if not nullable and number == 0:
        raise ValueError("invalid bar price")
    return number


def parse_today(code: str, day: dt.date, body: object) -> TodayResult:
    # Preserve the provider's 09:30 observation separately from the minute grid.
    # Raw v/a are kept for unit and opening-auction reconciliation at read time.
    today_path(code)
    if not isinstance(body, list):
        raise ValueError("minute-bars today response must be a list")
    bars: list[MinuteBar] = []
    rejected = 0
    for row in body:
        if not isinstance(row, dict):
            rejected += 1
            continue
        try:
            ts = _bar_end(row.get("t"))
            end = ts.time()
            if ts.date() != day or not (
                end == dt.time(9, 30)
                or dt.time(9, 31) <= end <= dt.time(11, 30)
                or dt.time(13, 1) <= end <= dt.time(15)
            ):
                raise ValueError("bar outside requested session")
            values = {
                column: _value(row.get(key), nullable=key in {"v", "a"})
                for key, column in _FIELDS.items()
            }
        except (ValueError, ArithmeticError):
            rejected += 1
            continue
        bars.append(MinuteBar(code, ts, values))
    return TodayResult(tuple(bars), rejected)


def _fingerprint(values: dict[str, Decimal | None], *, is_final: bool) -> str:
    content: dict[str, str | bool | None] = {"is_final": is_final}
    for key, value in values.items():
        if value is None:
            content[key] = None
        else:
            fixed = format(value, ".4f")
            content[key] = fixed.rstrip("0").rstrip(".") if value else "0"
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _minute_table(bar: MinuteBar) -> Table:
    if bar.ts.astimezone(BEIJING).time() == dt.time(9, 30):
        return minute_opening_auctions
    return minute_bars


def _minute_lock(table: Table, bar: MinuteBar, licence_id: uuid.UUID) -> str:
    timestamp = bar.ts.astimezone(dt.UTC).isoformat()
    return f"{table.fullname}|{bar.code}|{timestamp}|{_SOURCE}|{licence_id}"


def _insert_new_slots(
    conn: Connection, ordered: list[MinuteBar], licence_id: uuid.UUID, fetched_at: dt.datetime
) -> set[dt.datetime]:
    """Insert first versions together. Existing slots still use the usual revision checks."""
    if not 2 <= len(ordered) <= 241 or ordered[0].code != ordered[-1].code:
        return set()
    if len({bar.ts for bar in ordered}) != len(ordered):
        return set()
    by_table: dict[Table, list[MinuteBar]] = {}
    locks = []
    for bar in ordered:
        table = _minute_table(bar)
        locks.append(_minute_lock(table, bar, licence_id))
        by_table.setdefault(table, []).append(bar)
    conn.execute(text("""
        SELECT pg_advisory_xact_lock(hashtextextended(scope, 0))
        FROM unnest(CAST(:locks AS text[])) WITH ORDINALITY AS keys(scope, position)
        ORDER BY position
    """), {"locks": locks})
    inserted: set[dt.datetime] = set()
    for table, group in by_table.items():
        existing = set(conn.scalars(select(table.c.ts).where(
            table.c.code == group[0].code, table.c.ts.in_([bar.ts for bar in group]),
            table.c.source == _SOURCE, table.c.source_licence_id == licence_id)))
        rows = [dict(code=bar.code, ts=bar.ts, source=_SOURCE, source_licence_id=licence_id,
                     fetched_at=fetched_at, revision=0, is_final=False,
                     content_fingerprint=_fingerprint(bar.ohlcva, is_final=False), **bar.ohlcva)
                for bar in group if bar.ts not in existing]
        if rows:
            stmt = insert(table).on_conflict_do_nothing().returning(table.c.ts)
            inserted.update(conn.scalars(stmt, rows))
    return inserted


def _write_bars(
    conn: Connection, bars: Sequence[MinuteBar], *, licence_id: uuid.UUID, fetched_at: dt.datetime,
    bulk_new: bool = False,
) -> int:
    if not isinstance(licence_id, uuid.UUID):
        raise ValueError("minute-bars today requires a source licence ID")
    is_final = False  # Provider completion semantics have yet to be verified.
    # Keep lock ordering stable if responses list bars in different orders.
    ordered = sorted(bars, key=lambda bar: (bar.code, bar.ts))
    inserted = _insert_new_slots(conn, ordered, licence_id, fetched_at) if bulk_new else set()
    written = len(inserted)
    for bar in ordered:
        if bar.ts in inserted:
            continue
        table = _minute_table(bar)
        fingerprint = _fingerprint(bar.ohlcva, is_final=is_final)
        scope = _minute_lock(table, bar, licence_id)
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"), {"scope": scope}
        )
        versions = (
            select(table.c.revision, table.c.content_fingerprint)
            .where(
                table.c.code == bar.code,
                table.c.ts == bar.ts,
                table.c.source == _SOURCE,
                table.c.source_licence_id == licence_id,
            )
            .order_by(table.c.revision.desc())
        )
        for _ in range(3):
            known = conn.execute(versions).all()
            if any(row.content_fingerprint == fingerprint for row in known):
                break
            latest = known[0] if known else None
            stmt = insert(table).values(
                code=bar.code,
                ts=bar.ts,
                source=_SOURCE,
                source_licence_id=licence_id,
                fetched_at=fetched_at,
                revision=latest.revision + 1 if latest is not None else 0,
                content_fingerprint=fingerprint,
                is_final=is_final,
                **bar.ohlcva,
            )
            if conn.execute(
                stmt.on_conflict_do_nothing().returning(table.c.revision)
            ).scalar_one_or_none() is not None:
                written += 1
                if latest is not None:
                    _LOG.info(
                        "minute bar revised scope=%s old_fingerprint=%s "
                        "new_fingerprint=%s observed_at=%s",
                        scope, latest.content_fingerprint, fingerprint, fetched_at.isoformat(),
                    )
                break
        else:
            raise DailyHaltError("INTRADAY_REVISION_RETRY_EXHAUSTED")
    return written


@dataclass(frozen=True)
class TodayEgress:
    engine: Engine
    core: IngestCore | None
    lease: egress.EgressLease
    user_id: uuid.UUID
    licence_id: uuid.UUID
    clock: Callable[[], dt.datetime]


def _check_db_egress(live: TodayEgress, now: dt.datetime) -> None:
    # t659 B-1：listed 队列闩（_halted False）不属于分钟门；例行库闩保守保留。
    try:
        with live.engine.connect() as conn:
            if daily_delivery.upstream_halted(conn):
                raise egress.EgressDenied("halt_present")
            if not vendor.licence_available(conn, live.licence_id, now):
                raise egress.EgressDenied("licence_unavailable")
            if daily_bars_consumer._halted(conn, is_routine=True):
                raise egress.EgressDenied("halt_present")
    except egress.EgressDenied:
        raise
    except Exception:  # noqa: BLE001 — any failed state read denies egress
        raise DailyHaltError("minute-bars today cannot read database egress state") from None


def backfill_today(
    code: str,
    day: dt.date,
    *,
    dry_run: bool = True,
    body: object = None,
    live: TodayEgress | None = None,
    max_calls: int = MINUTE_BARS_TODAY_BATCH_LIMIT,
) -> TodayResult:
    if dry_run:
        return parse_today(code, day, [] if body is None else body)
    response = fetch_today(code, day, live=live, max_calls=max_calls)
    if live is None:
        raise DailyHaltError("minute-bars today requires controlled egress and a source licence ID")
    if response.signal is not Signal.OK:
        raise DailyHaltError(f"minute-bars today stopped: {response.signal.value}")
    if response.status != 200:
        raise DailyHaltError(f"minute-bars today unexpected HTTP status: {response.status}")
    fetched_at = live.clock()
    parsed = parse_today(code, day, response.body)
    if not parsed.bars:
        return parsed
    try:
        with live.engine.begin() as conn:
            written = _write_bars(
                conn, parsed.bars, licence_id=live.licence_id, fetched_at=fetched_at
            )
    except (DailyHaltError, SQLAlchemyError) as exc:
        received = len(parsed.bars) + parsed.rejected
        reason = str(exc) if isinstance(exc, DailyHaltError) else type(exc).__name__
        raise DailyHaltError(
            f"minute-bars today write failed: received={received} reason={reason}"
        ) from None
    return replace(parsed, written=written)


def fetch_today(
    code: str, day: dt.date, *, live: TodayEgress | None, max_calls: int,
    before_send: Callable[[], None] | None = None,
    priority: Priority = Priority.P1,
) -> egress.EgressResult:
    """Send at most once through the existing shared egress; a reservation may veto the wire."""
    if type(max_calls) is not int or max_calls not in LIVE_CALL_BUDGETS:
        raise DailyHaltError("minute-bars today requires an explicit max_calls of 1–5")
    path = today_path(code)
    if live is None or not isinstance(live.licence_id, uuid.UUID):
        raise DailyHaltError("minute-bars today requires controlled egress and a source licence ID")
    if live.core is None:
        raise egress.EgressDenied("core_unavailable")
    clock = live.clock
    stop, halt = daily_lists.STOP, daily_lists.HALT

    def check_egress() -> None:
        for gate in (stop, halt, daily_bars.ROUTINE_HALT):
            try:
                gate.stat()
            except FileNotFoundError:
                continue
            except OSError:
                # A failed read cannot establish that the gate is absent.
                pass
            raise egress.EgressDenied("halt_present")
        _check_db_egress(live, clock())
        check_today_date(day, clock())

    def at_wire() -> None:
        check_egress()
        if before_send is not None:
            before_send()

    check_today_date(day, clock())
    check_egress()
    try:
        secret = daily_lists.credential(live.engine, live.licence_id)
    except Exception:  # noqa: BLE001 — never expose vault or DB diagnostics with credential data
        raise DailyHaltError("minute-bars today credential unavailable") from None
    try:
        # This single-symbol entry has exactly one send site and no retry.
        return egress.mairui_get(
            lease=live.lease,
            core=live.core,
            engine=live.engine,
            licence_id=live.licence_id,
            user_id=live.user_id,
            path=path,
            secret=secret,
            priority=priority,
            clock=clock,
            stop=stop,
            halt=halt,
            decimal=True,
            preflight=check_egress,
            before_send=at_wire,
        )
    finally:
        secret = ""
