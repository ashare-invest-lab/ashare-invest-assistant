"""Point-in-time index closes and the F50 index-only market regime."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, select

from app.db.tables.market import index_daily_bar_versions, trading_calendar
from app.schemas.enums import MarketRegime

SOURCE = "mairui_index"
DATASET = "index_daily_bars"
ENDPOINT = "/hsindex/history/{code}/d/"
ENDPOINT_KEY = "index_bars.history"
BENCHMARK = "000300.SH"
FEATURE = "f.market_regime_idx"
BEIJING = ZoneInfo("Asia/Shanghai")
FINAL_AFTER = dt.time(15, 30)
MIN_WARMUP = 46
FULL_WARMUP = 61


def final_at(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, FINAL_AFTER, BEIJING)


@dataclass(frozen=True)
class IndexClose:
    day: dt.date
    close: Decimal
    seen_at: dt.datetime
    receipt: uuid.UUID | None = None


@dataclass(frozen=True)
class IndexRegime:
    value: MarketRegime | None = None
    reason: str | None = None
    available_at: dt.datetime | None = None
    sessions: int = 0
    input_hash: str | None = None

    def as_scalar(self, day: dt.date) -> dict[str, Any]:
        return {
            "feature_key": FEATURE,
            "date": day.isoformat(),
            "available_at": (self.available_at or final_at(day)).isoformat(),
            "unit": "enum",
            "value": self.value,
            "basis": {
                "source": SOURCE,
                "index": BENCHMARK,
                "input_hash": self.input_hash,
                "valid_sessions": self.sessions,
                "full_warmup": self.sessions >= FULL_WARMUP,
                "null_reason": self.reason,
            },
        }


def market_regime(sessions: Sequence[dt.date], rows: Sequence[IndexClose]) -> IndexRegime:
    """Walk ordered open sessions with two-day confirmation and an unfilled current close."""
    by_day = {row.day: row for row in rows}
    prices: deque[Decimal] = deque(maxlen=60)
    state = previous = None
    valid = 0
    digest = hashlib.sha256()
    available_at = None
    for day in sessions:
        row = by_day.get(day)
        if row is None:
            previous = None
            digest.update(f"{day}:missing\n".encode())
            continue
        timestamp = row.seen_at.astimezone(dt.UTC).isoformat()
        digest.update(f"{day}:{row.close}:{timestamp}:{row.receipt}\n".encode())
        available_at = max(available_at, row.seen_at) if available_at else row.seen_at
        valid += 1
        prices.append(row.close)
        if len(prices) < 45:
            continue
        recent = sum(list(prices)[-20:], Decimal(0))
        total = sum(prices, Decimal(0))
        scaled_close = row.close * len(prices)
        if scaled_close > total and recent * len(prices) > total * 20:
            raw = MarketRegime.UPTREND
        elif scaled_close < total and recent * len(prices) < total * 20:
            raw = MarketRegime.DOWNTREND
        else:
            raw = MarketRegime.RANGE
        if state is None or previous == raw:
            state = raw
        previous = raw
    if not sessions or sessions[-1] not in by_day:
        reason = "missing_current_index_bar"
    elif valid < MIN_WARMUP:
        reason = "index_warmup_insufficient"
    else:
        reason = None
    return IndexRegime(
        value=state if reason is None else None,
        reason=reason,
        available_at=available_at if sessions and sessions[-1] in by_day else None,
        sessions=valid,
        input_hash=digest.hexdigest() if rows else None,
    )


def read_regime(
    conn: Connection,
    licence_id: uuid.UUID | None,
    day: dt.date,
    cutoff: dt.datetime,
    *,
    code: str = BENCHMARK,
) -> IndexRegime:
    if cutoff.tzinfo is None:
        raise ValueError("index_cutoff_must_be_aware")
    if cutoff < final_at(day):
        return IndexRegime(reason="index_not_final_at_cutoff")
    if licence_id is None:
        return IndexRegime(reason="index_licence_unavailable")

    versions = index_daily_bar_versions.c
    calendar = trading_calendar.c
    visible = conn.execute(
        select(versions.trade_date, versions.close, versions.seen_at, versions.raw_payload_id)
        .join(trading_calendar, versions.trade_date == calendar.date)
        .where(
            versions.code == code,
            versions.licence_id == licence_id,
            versions.trade_date <= day,
            versions.seen_at <= cutoff,
            calendar.is_open.is_(True),
        )
        .distinct(versions.trade_date)
        .order_by(versions.trade_date, versions.seen_at.desc())
    ).all()
    if not visible:
        return IndexRegime(reason="missing_current_index_bar")
    sessions = list(conn.execute(
        select(calendar.date).where(
            calendar.date.between(visible[0].trade_date, day),
            calendar.is_open.is_(True),
        ).order_by(calendar.date)
    ).scalars())
    if not sessions or sessions[-1] != day:
        return IndexRegime(reason="missing_current_index_bar")
    return market_regime(
        sessions,
        [IndexClose(v.trade_date, v.close, v.seen_at, v.raw_payload_id) for v in visible],
    )
