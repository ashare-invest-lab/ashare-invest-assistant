"""Single-symbol, same-day 1m bars through the controlled Mairui egress."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from decimal import Decimal

from sqlalchemy import Connection, Engine, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.bj_offline_volume import CodeReject, market_of
from app.db.tables.market import minute_bars
from app.ingest import daily_bars, daily_bars_consumer, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_plan import BEIJING
from app.ingest.daily_lists import DailyHaltError
from app.ingest.minute_bars_audit import MinuteRequest, minute_request
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.master import daily_delivery, vendor

MINUTE_BARS_TODAY_BATCH_LIMIT = 0
LIVE_CALL_BUDGETS = range(1, 6)
_SOURCE = "mairui"
_FIELDS = dict(zip("ohlcva", ("open", "high", "low", "close", "volume", "amount"), strict=True))
_MAX_VALUE = Decimal("9999999999999999.9999")  # minute_bars uses numeric(20,4).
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
    # T-B195 U8：v/a 单位、首根时刻、竞价量归属及原始 t 格式仍未验证。
    # 沿用当前时间解析和时段过滤，保留 v/a 原值，不换算、不补零。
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
                dt.time(9, 31) <= end <= dt.time(11, 30)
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


def _write_bars(
    conn: Connection, bars: Sequence[MinuteBar], *, licence_id: uuid.UUID, fetched_at: dt.datetime
) -> int:
    if not isinstance(licence_id, uuid.UUID):
        raise ValueError("minute-bars today requires a source licence ID")
    written = 0
    is_final = False  # Provider completion semantics have yet to be verified.
    # Keep lock ordering stable if responses list bars in different orders.
    for bar in sorted(bars, key=lambda bar: (bar.code, bar.ts)):
        fingerprint = _fingerprint(bar.ohlcva, is_final=is_final)
        timestamp = bar.ts.astimezone(dt.UTC).isoformat()
        scope = f"market.minute_bars|{bar.code}|{timestamp}|{_SOURCE}|{licence_id}"
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"), {"scope": scope}
        )
        versions = (
            select(minute_bars.c.revision, minute_bars.c.content_fingerprint)
            .where(
                minute_bars.c.code == bar.code,
                minute_bars.c.ts == bar.ts,
                minute_bars.c.source == _SOURCE,
                minute_bars.c.source_licence_id == licence_id,
            )
            .order_by(minute_bars.c.revision.desc())
        )
        for _ in range(3):
            known = conn.execute(versions).all()
            if any(row.content_fingerprint == fingerprint for row in known):
                break
            latest = known[0] if known else None
            stmt = insert(minute_bars).values(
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
                stmt.on_conflict_do_nothing().returning(minute_bars.c.revision)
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
    audit: MinuteRequest | None = None,
) -> TodayResult:
    if dry_run:
        return parse_today(code, day, [] if body is None else body)
    with nullcontext(audit) if audit is not None else minute_request(code) as request:
        return _backfill_live(code, day, live=live, max_calls=max_calls, audit=request)


def _backfill_live(
    code: str, day: dt.date, *, live: TodayEgress | None, max_calls: int, audit: MinuteRequest
) -> TodayResult:
    if type(max_calls) is not int or max_calls not in LIVE_CALL_BUDGETS:
        raise DailyHaltError("minute-bars today requires an explicit max_calls of 1–5")
    path = today_path(code)
    if live is None or not isinstance(live.licence_id, uuid.UUID):
        raise DailyHaltError("minute-bars today requires controlled egress and a source licence ID")
    if live.lease.nonce:
        audit.fields["lease_ref"] = hashlib.sha256(live.lease.nonce.encode()).hexdigest()[:24]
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

    check_today_date(day, clock())
    check_egress()
    try:
        secret = daily_lists.credential(live.engine, live.licence_id)
    except Exception:  # noqa: BLE001 — never expose vault or DB diagnostics with credential data
        raise DailyHaltError("minute-bars today credential unavailable") from None
    audit.save("egress_entered", delivery="unconfirmed")
    try:
        # This single-symbol entry has exactly one send site and no retry.
        response = egress.mairui_get(
            lease=live.lease,
            core=live.core,
            engine=live.engine,
            licence_id=live.licence_id,
            user_id=live.user_id,
            path=path,
            secret=secret,
            priority=Priority.P1,
            clock=clock,
            stop=stop,
            halt=halt,
            decimal=True,
            preflight=check_egress,
            before_send=check_egress,
            on_raw_response=lambda status, raw: audit.retain(status, raw, secret),
        )
        audit.received(response)
    finally:
        secret = ""
    if response.signal is not Signal.OK:
        raise DailyHaltError(f"minute-bars today stopped: {response.signal.value}")
    if response.status != 200:
        raise DailyHaltError(f"minute-bars today unexpected HTTP status: {response.status}")
    fetched_at = clock()
    parsed = parse_today(code, day, response.body)
    audit.fields.update(accepted=len(parsed.bars), rejected=parsed.rejected)
    if not parsed.bars:
        audit.save("completed")
        return parsed
    audit.save("database_write_pending", written=None)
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
    audit.save("completed", written=written)
    return replace(parsed, written=written)
