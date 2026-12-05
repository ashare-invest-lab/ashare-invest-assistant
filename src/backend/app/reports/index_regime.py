"""The daily report's own point-in-time CSI 300 classification."""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from collections import deque
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Connection, func, select

from app.db.tables.market import index_daily_bar_versions, trading_calendar
from app.marketdata.index_bars import ENDPOINT, SOURCE, final_at
from app.schemas.enums import DataProvider, EpistemicType, MarketRegime
from app.signals.models import Evidence

FEATURE = "f.market_regime_idx"
BENCHMARK = "000300.SH"
WARMUP = 61
MIN_VALID = 45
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
    input_hash: str | None = None
    sessions: int = 0

    @property
    def text(self) -> str:
        if self.value is None:
            raise ValueError("missing_index_regime")
        return f"沪深300指数趋势（F50）{LABELS[self.value]}"

    def evidence(self, namespace: str) -> Evidence:
        if self.value is None or self.available_at is None or self.input_hash is None:
            raise ValueError("missing_index_regime_evidence")
        return Evidence(
            id=f"{namespace}:{FEATURE}:{self.input_hash}",
            key=FEATURE,
            value=self.value,
            unit="enum",
            provider=DataProvider.MAIRUI,
            endpoint=ENDPOINT.format(code=BENCHMARK),
            data_as_of=self.available_at,
            fetched_at=self.available_at,
            epistemic_type=EpistemicType.ESTIMATE,
        )

    def basis(self) -> dict[str, str | int | None]:
        return {
            "source": SOURCE,
            "index": BENCHMARK,
            "adjust": "none",
            "input_hash": self.input_hash,
            "valid_sessions": self.sessions,
        }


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
    eligible = (
        version.code == BENCHMARK,
        version.licence_id == licence,
        version.trade_date <= day,
        version.seen_at <= cutoff,
    )
    first = select(func.min(version.trade_date)).where(*eligible).scalar_subquery()
    ranked = (
        select(
            version.trade_date,
            version.close,
            version.seen_at,
            version.bar_hash,
            func.row_number()
            .over(
                partition_by=version.trade_date,
                order_by=version.seen_at.desc(),
            )
            .label("position"),
        )
        .where(*eligible)
        .subquery()
    )
    calendar = trading_calendar.c
    rows = conn.execute(
        select(calendar.date, calendar.is_open, ranked.c.close, ranked.c.seen_at, ranked.c.bar_hash)
        .select_from(trading_calendar)
        .outerjoin(ranked, (ranked.c.trade_date == calendar.date) & (ranked.c.position == 1))
        .where(calendar.date.between(first, day))
        .order_by(calendar.date)
    ).all()
    if not rows or rows[-1].date != day or not rows[-1].is_open:
        return IndexRegime(gap="沪深300指数趋势缺少当日可核的开市及日线证据")

    prices: deque[Decimal] = deque(maxlen=60)
    confirmed = previous = None
    consecutive = 0
    digest = hashlib.sha256()
    seen_at = calendar_day = None
    for row in rows:
        if calendar_day is not None and row.date - calendar_day != dt.timedelta(days=1):
            # A hole in the calendar cannot certify an intervening closed day.
            prices.clear()
            confirmed = previous = seen_at = None
            consecutive = 0
            digest = hashlib.sha256()
        calendar_day = row.date
        if not row.is_open:
            continue
        if row.close is None or not row.close.is_finite() or row.close <= 0:
            if row.date == day:
                return IndexRegime(gap="日报截止前缺少本人同许可的当日沪深300指数日线")
            consecutive = 0
            previous = None
            digest.update(f"{row.date}:missing\n".encode())
            continue
        consecutive += 1
        if row.date == day and (consecutive < WARMUP or confirmed is None):
            return IndexRegime(gap="沪深300指数趋势缺少连续61个开市日或可复算前态")
        prices.append(row.close)
        seen_at = row.seen_at if seen_at is None else max(seen_at, row.seen_at)
        stamp = row.seen_at.astimezone(dt.UTC).isoformat()
        digest.update(f"{row.date}:{row.bar_hash}:{stamp}\n".encode())
        if len(prices) >= MIN_VALID:
            raw = raw_regime(prices)
            # Initialize the observed series at its first valid raw reading.
            if confirmed is None or previous == raw:
                confirmed = raw
            previous = raw

    return IndexRegime(
        confirmed,
        available_at=seen_at,
        input_hash=digest.hexdigest(),
        sessions=consecutive,
    )
