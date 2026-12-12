"""The daily report's own point-in-time CSI 300 classification."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Row, Select, func, select

from app.config import get_settings
from app.db.tables.market import index_daily_bar_versions, raw_payloads, trading_calendar
from app.marketdata.index_bars import ENDPOINT, SOURCE, final_at
from app.reference_files import CalendarReference, load_reference_file
from app.schemas.enums import DataProvider, EpistemicType, MarketRegime
from app.signals.models import Evidence

FEATURE = "f.market_regime_idx"
BENCHMARK = "000300.SH"
FULL_WARMUP = 61
MIN_VALID = 45
# This is the semantic digest of the audited exchange reference in e916d0b.
REFERENCE_REGISTERED_AT = {
    "8462ce39e17b6bb399f480b35be192f17f8d828537857a37207a6e2ee8e52479": dt.datetime.fromisoformat(
        "2026-11-07T14:41:27-07:00"
    ),
}
LABELS = {
    MarketRegime.UPTREND: "上行",
    MarketRegime.RANGE: "震荡",
    MarketRegime.DOWNTREND: "下行",
}


@dataclass(frozen=True)
class IndexRegime:
    value: MarketRegime | None = None
    gap: str | None = None
    available_at: dt.datetime | None = None
    received_at: dt.datetime | None = None
    input_hash: str | None = None
    sessions: int = 0

    @property
    def text(self) -> str:
        if self.value is None:
            raise ValueError("missing_index_regime")
        return f"沪深300指数趋势（F50）{LABELS[self.value]}"

    def evidence(self, namespace: str) -> Evidence:
        if (
            self.value is None or self.available_at is None or self.received_at is None
            or self.input_hash is None
        ):
            raise ValueError("missing_index_regime_evidence")
        return Evidence(
            id=f"{namespace}:{FEATURE}:{self.input_hash}",
            key=FEATURE,
            value=self.value,
            unit="enum",
            provider=DataProvider.MAIRUI,
            endpoint=ENDPOINT.format(code=BENCHMARK),
            data_as_of=self.available_at,
            fetched_at=self.received_at,
            epistemic_type=EpistemicType.ESTIMATE,
        )

    def basis(self) -> dict[str, str | bool | int | None]:
        return {
            "source": SOURCE,
            "index": BENCHMARK,
            "adjust": "none",
            "input_hash": self.input_hash,
            "valid_sessions": self.sessions,
            "full_warmup": self.sessions >= FULL_WARMUP,
        }


@dataclass(frozen=True)
class BenchmarkPoint:
    trade_date: dt.date
    close: Decimal
    seen_at: dt.datetime
    projected_at: dt.datetime
    bar_hash: str


@dataclass(frozen=True)
class BenchmarkSeries:
    day_verified_open: bool
    open_days: tuple[dt.date, ...]
    calendar_available_at: dt.datetime | None
    closes: dict[dt.date, BenchmarkPoint]
    calendar_stamps: dict[dt.date, dt.datetime]


class IncompleteProjectionError(Exception):
    """A result row lacks a requested evidence column."""


def projection_rows(
    conn: Connection, statement: Select[Any], *, require_complete: bool = False,
) -> Sequence[Row[Any]]:
    """Never treat an omitted column as SQL NULL or a partial pool as complete."""
    rows = conn.execute(statement).all()
    columns = statement.selected_columns.keys()
    for row in rows:
        if any(not hasattr(row, key) for key in columns):
            if require_complete:
                raise IncompleteProjectionError
            return ()
    return rows


def read_benchmark_series(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    cutoff: dt.datetime,
    *,
    max_calendar_days: int | None = None,
) -> BenchmarkSeries:
    """Read continuous verified open days ending at ``day`` and same-licence CSI 300 closes.

    Reuses the exact calendar provenance and ``index_daily_bar_versions``/``raw_payloads``
    visibility semantics of F50 without exposing F50's regime classification.
    """
    calendar = trading_calendar.c
    cal_rows = projection_rows(
        conn,
        select(
            calendar.date,
            calendar.is_open,
            calendar.source,
            calendar.first_seen_at,
            calendar.fetched_at,
        )
        .where(calendar.date <= day)
        .order_by(calendar.date.desc())
        .limit(max_calendar_days)
    )
    if not cal_rows or cal_rows[0].date != day or not cal_rows[0].is_open:
        return BenchmarkSeries(False, (), None, {}, {})

    audit = (
        _audited_calendar(get_settings().config_dir)
        if any(row.source is None for row in cal_rows)
        else None
    )
    stamps: dict[dt.date, dt.datetime] = {}
    open_desc: list[dt.date] = []
    max_cal_at: dt.datetime | None = None
    prev_date: dt.date | None = None
    for row in cal_rows:
        cal_at = _calendar_available(
            day=row.date,
            is_open=row.is_open,
            source=row.source,
            first_seen_at=row.first_seen_at,
            fetched_at=row.fetched_at,
            cutoff=cutoff,
            audit=audit,
        )
        if cal_at is None:
            if row.date == day:
                return BenchmarkSeries(False, (), None, {}, {})
            break
        if prev_date is not None and prev_date - row.date != dt.timedelta(days=1):
            break
        prev_date = row.date
        max_cal_at = cal_at if max_cal_at is None else max(max_cal_at, cal_at)
        if row.is_open:
            stamps[row.date] = max_cal_at
            open_desc.append(row.date)

    open_days = tuple(reversed(open_desc))
    open_set = set(open_days)
    version = index_daily_bar_versions.c
    projected_at = raw_payloads.c.index_projected_at
    index_receipts = index_daily_bar_versions.join(
        raw_payloads, version.raw_payload_id == raw_payloads.c.id,
    )
    ranked = (
        select(
            version.trade_date,
            version.close,
            version.seen_at,
            version.bar_hash,
            projected_at,
            func.row_number()
            .over(
                partition_by=version.trade_date,
                order_by=version.seen_at.desc(),
            )
            .label("position"),
        )
        .select_from(index_receipts)
        .where(
            version.code == BENCHMARK,
            version.licence_id == licence,
            version.trade_date >= open_days[0],
            version.trade_date <= day,
            version.seen_at <= cutoff,
            projected_at <= cutoff,
        )
        .subquery()
    )
    bar_rows = projection_rows(
        conn,
        select(
            ranked.c.trade_date,
            ranked.c.close,
            ranked.c.seen_at,
            ranked.c.bar_hash,
            ranked.c.index_projected_at,
        )
        .where(ranked.c.position == 1)
        .order_by(ranked.c.trade_date)
    )
    closes: dict[dt.date, BenchmarkPoint] = {}
    for row in bar_rows:
        if row.trade_date not in open_set:
            continue
        if row.seen_at < final_at(row.trade_date):
            continue
        if row.close is None or not row.close.is_finite() or row.close <= 0:
            continue
        closes[row.trade_date] = BenchmarkPoint(
            trade_date=row.trade_date,
            close=row.close,
            seen_at=row.seen_at,
            projected_at=row.index_projected_at,
            bar_hash=row.bar_hash,
        )
    return BenchmarkSeries(True, open_days, max_cal_at, closes, stamps)


@dataclass(frozen=True)
class AuditedCalendar:
    first: dt.date
    last: dt.date
    opens: frozenset[str]
    registered_at: dt.datetime


@cache
def _audited_calendar(config_dir: Path) -> AuditedCalendar | None:
    try:
        reference = load_reference_file(config_dir, "trading_calendar.json")
    except (OSError, ValueError):
        return None
    if not isinstance(reference, CalendarReference):
        return None
    payload = json.dumps(
        reference.model_dump(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    registered = REFERENCE_REGISTERED_AT.get(hashlib.sha256(payload.encode()).hexdigest())
    if registered is None:
        return None
    return AuditedCalendar(
        dt.date.fromisoformat(reference.coverage_start),
        dt.date.fromisoformat(reference.coverage_end),
        frozenset(reference.open_days),
        registered,
    )


def _calendar_available(
    *,
    day: dt.date,
    is_open: bool,
    source: str | None,
    first_seen_at: dt.datetime | None,
    fetched_at: dt.datetime | None,
    cutoff: dt.datetime,
    audit: AuditedCalendar | None,
) -> dt.datetime | None:
    # Same-value refreshes only change fetched_at; a correction resets first_seen_at.
    if (
        source in ("mairui", "reference")
        and first_seen_at is not None
        and fetched_at is not None
        and first_seen_at <= min(fetched_at, cutoff)
    ):
        return first_seen_at
    if (
        source is None
        and first_seen_at is None
        and fetched_at is None
        and audit is not None
        and audit.registered_at <= cutoff
        and audit.first <= day <= audit.last
        and is_open == (day.isoformat() in audit.opens)
    ):
        return audit.registered_at
    return None


def verified_report_sessions(
    conn: Connection, day: dt.date, cutoff: dt.datetime, required: int,
) -> tuple[dt.date, ...]:
    """Newest-first open dates with continuous report-visible calendar evidence."""
    if not required:
        return ()
    cal = trading_calendar.c
    earliest = (
        select(cal.date).where(cal.date <= day, cal.is_open)
        .order_by(cal.date.desc()).offset(required - 1).limit(1).scalar_subquery()
    )
    rows = projection_rows(
        conn,
        select(cal.date, cal.is_open, cal.source, cal.first_seen_at, cal.fetched_at)
        .where(cal.date.between(earliest, day)).order_by(cal.date.desc())
    )
    if not rows or rows[0].date != day or not rows[0].is_open:
        return ()
    if len(rows) != (day - rows[-1].date).days + 1:
        return ()
    audit = None
    if any(row.source is None for row in rows):
        audit = _audited_calendar(get_settings().config_dir)
    for row in rows:
        if _calendar_available(
            day=row.date, is_open=row.is_open, source=row.source,
            first_seen_at=row.first_seen_at, fetched_at=row.fetched_at,
            cutoff=cutoff, audit=audit,
        ) is None:
            return ()
    return tuple(row.date for row in rows if row.is_open)


def raw_regime(prices: deque[Decimal]) -> MarketRegime:
    # F50's audited comparisons use the existing MA20/MA60 sample rule.
    closes = list(prices)
    total = sum(closes)
    scaled_close = closes[-1] * len(closes)
    scaled_ma20 = sum(closes[-20:]) * len(closes)
    if scaled_close > total and scaled_ma20 > total * 20:
        return MarketRegime.UPTREND
    if scaled_close < total and scaled_ma20 < total * 20:
        return MarketRegime.DOWNTREND
    return MarketRegime.RANGE


def read(
    conn: Connection,
    licence: uuid.UUID | None,
    day: dt.date,
    cutoff: dt.datetime,
) -> IndexRegime:
    if cutoff < final_at(day):
        return IndexRegime(gap="沪深300指数尚未到当日正式收盘时点")
    if licence is None:
        return IndexRegime(gap="沪深300指数趋势缺少本人可用的数据许可")

    version = index_daily_bar_versions.c
    projected_at = raw_payloads.c.index_projected_at
    index_receipts = index_daily_bar_versions.join(
        raw_payloads, version.raw_payload_id == raw_payloads.c.id,
    )
    eligible = (
        version.code == BENCHMARK,
        version.licence_id == licence,
        version.trade_date <= day,
        version.seen_at <= cutoff,
        projected_at <= cutoff,
    )
    first = (
        select(func.min(version.trade_date)).select_from(index_receipts)
        .where(*eligible).scalar_subquery()
    )
    ranked = (
        select(
            version.trade_date,
            version.close,
            version.seen_at,
            version.bar_hash,
            projected_at,
            func.row_number()
            .over(
                partition_by=version.trade_date,
                order_by=version.seen_at.desc(),
            )
            .label("position"),
        )
        .select_from(index_receipts)
        .where(*eligible)
        .subquery()
    )
    calendar = trading_calendar.c
    rows = projection_rows(
        conn,
        select(
            calendar.date,
            calendar.is_open,
            calendar.source,
            calendar.first_seen_at,
            calendar.fetched_at,
            ranked.c.close,
            ranked.c.seen_at,
            ranked.c.bar_hash,
            ranked.c.index_projected_at,
        )
        .select_from(trading_calendar)
        .outerjoin(ranked, (ranked.c.trade_date == calendar.date) & (ranked.c.position == 1))
        .where(calendar.date.between(first, day))
        .order_by(calendar.date)
    )
    if not rows or rows[-1].date != day or not rows[-1].is_open:
        return IndexRegime(gap="沪深300指数趋势缺少当日可核的开市及日线证据")

    audit = None
    if any(row.source is None for row in rows):
        audit = _audited_calendar(get_settings().config_dir)
    prices: deque[Decimal] = deque(maxlen=60)
    confirmed = previous = None
    sessions = 0
    digest = hashlib.sha256()
    available_at = received_at = calendar_day = None
    for row in rows:
        calendar_at = _calendar_available(
            day=row.date,
            is_open=row.is_open,
            source=row.source,
            first_seen_at=row.first_seen_at,
            fetched_at=row.fetched_at,
            cutoff=cutoff,
            audit=audit,
        )
        if calendar_at is None:
            if row.date == day:
                return IndexRegime(gap="日报截止前未能核实沪深300当日开市")
            continue
        if calendar_day is not None and row.date - calendar_day != dt.timedelta(days=1):
            # Unproved calendar dates delimit the reconstructible state, not a closed session.
            prices.clear()
            confirmed = previous = available_at = received_at = None
            sessions = 0
            digest = hashlib.sha256()
        calendar_day = row.date
        available_at = calendar_at if available_at is None else max(available_at, calendar_at)
        stamp = calendar_at.astimezone(dt.UTC).isoformat()
        digest.update(f"calendar:{row.date}:{row.is_open}:{stamp}\n".encode())
        if not row.is_open:
            continue
        if row.close is None or not row.close.is_finite() or row.close <= 0:
            if row.date == day:
                return IndexRegime(gap="日报截止前缺少本人同许可的当日沪深300指数日线")
            previous = None
            digest.update(f"index:{row.date}:missing\n".encode())
            continue
        if row.date == day and confirmed is None:
            return IndexRegime(gap="沪深300指数趋势缺少45根预热日线或可复算前态")
        sessions += 1
        prices.append(row.close)
        available_at = max(available_at, row.index_projected_at)
        received_at = row.seen_at if received_at is None else max(received_at, row.seen_at)
        stamp = row.seen_at.astimezone(dt.UTC).isoformat()
        projected_stamp = row.index_projected_at.astimezone(dt.UTC).isoformat()
        digest.update(f"index:{row.date}:{row.bar_hash}:{stamp}:{projected_stamp}\n".encode())
        if len(prices) >= MIN_VALID:
            raw = raw_regime(prices)
            # Initialize the observed series at its first valid raw reading.
            if confirmed is None or previous == raw:
                confirmed = raw
            previous = raw

    return IndexRegime(
        confirmed,
        available_at=available_at,
        received_at=received_at,
        input_hash=digest.hexdigest(),
        sessions=sessions,
    )
