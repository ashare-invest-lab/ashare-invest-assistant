"""Read-only F24/F25 market regime derivation (8080-3C3D-G1, display-only, unverified params).

Parameter provenance (plan-g1-ai4.md v2):
- Thresholds 0.5 / 0.4 and 2-day confirmation are display-only examples (参数未验证｜仅供展示).
- Engineering coverage guard: SH & SZ each require 100 * valid >= 95 * universe
  (工程覆盖保护门槛（95%，参数未验证）).
- F24 window: latest 20 open trading days with >= 15 valid days (feature_spec.md §F24).
- Historical daily bars are read through a single wrapper ``final_history_bar_clause``
  delegating to ``daily_finality.final_daily_bar_clause`` (decoupled from N11a).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import ColumnElement, Connection, select

from app.config import get_settings
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause
from app.marketdata.index_bars import SOURCE as INDEX_SOURCE
from app.reports import index_regime
from app.schemas.enums import MarketRegime

ALGO_VERSION = "g1-market-regime-v1"
DISPLAY_NOTICE = "参数未验证｜仅供展示"
COVERAGE_NOTICE = "工程覆盖保护门槛（95%，参数未验证）"
UP_THRESHOLD = Decimal("0.5")
DOWN_THRESHOLD = Decimal("0.4")
COVERAGE_PCT = 95
BREADTH_WINDOW = 20
BREADTH_MIN_VALID = 15
INDEX_MA20_WINDOW = 20
INDEX_MA60_WINDOW = 60
INDEX_MA60_MIN_VALID = 45
Q4 = Decimal("0.0001")
_SNAPSHOT_CLOSE_TIME = dt.time(15, 5)
_MARKET_CLOSE_TIME = dt.time(15, 0)


@dataclass(frozen=True)
class BreadthDay:
    trade_date: dt.date
    sh_valid: int
    sh_total: int
    sz_valid: int
    sz_total: int
    advancing: int
    value: Decimal | None
    source: str
    available_at: dt.datetime | None
    issue: str | None = None


@dataclass(frozen=True)
class MarketRegimeResult:
    regime: MarketRegime | None
    position_range: tuple[Decimal, Decimal] | None
    available_at: dt.datetime | None
    gap_message: str | None
    summary_meta: dict[str, Any]


def final_history_bar_clause(
    trade_date_col: ColumnElement[dt.date], fetched_at_col: ColumnElement[dt.datetime],
) -> ColumnElement[bool]:
    """Single wrapper for historical final daily bars; N11b switches this hook."""
    return final_daily_bar_clause(trade_date_col, fetched_at_col)


def _quantize4(value: Decimal) -> Decimal:
    return value.quantize(Q4, rounding=ROUND_HALF_UP)


def _classify_raw(
    close: Decimal, ma20: Decimal, ma60: Decimal, breadth_sma20: Decimal,
) -> MarketRegime:
    if close > ma60 and ma20 > ma60 and breadth_sma20 > UP_THRESHOLD:
        return MarketRegime.UPTREND
    if close < ma60 and ma20 < ma60 and breadth_sma20 < DOWN_THRESHOLD:
        return MarketRegime.DOWNTREND
    return MarketRegime.RANGE


def confirm_regime_series(
    raw_series: Sequence[MarketRegime | None],
) -> MarketRegime | None:
    """Confirm regime via 2 consecutive identical states; single-day flip holds prior state.

    Missing evidence (``None``) breaks confirmation and clears prior state.
    """
    confirmed: MarketRegime | None = None
    prev_raw: MarketRegime | None = None
    for raw in raw_series:
        if raw is None:
            confirmed = None
            prev_raw = None
            continue
        if prev_raw is not None and raw == prev_raw:
            confirmed = raw
        prev_raw = raw
    return confirmed


def _regime_range(regime: MarketRegime | None) -> tuple[Decimal, Decimal] | None:
    if regime is None:
        return None
    ranges = get_settings().business.risk_controls.rc3_total_exposure.regime_ranges
    band = getattr(ranges, regime.value, None)
    if band is None:
        return None
    return (Decimal(str(band[0])), Decimal(str(band[1])))


def _listed_sh_sz_universe(conn: Connection, day: dt.date) -> tuple[set[str], set[str]]:
    s = securities.c
    rows = conn.execute(
        select(s.code, s.exchange).where(
            s.type == "stock",
            s.exchange.in_(("SH", "SZ")),
            s.listing_status == "listed",
            (s.list_date.is_(None) | (s.list_date <= day)),
        )
    ).all()
    sh = {r.code for r in rows if r.exchange == "SH"}
    sz = {r.code for r in rows if r.exchange == "SZ"}
    return sh, sz


def _coverage_ok(valid: int, total: int) -> bool:
    return total > 0 and 100 * valid >= COVERAGE_PCT * total


def _breadth_from_history(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    cutoff: dt.datetime,
    sh_pool: set[str],
    sz_pool: set[str],
) -> BreadthDay:
    b = daily_bars.c
    rows = conn.execute(
        select(b.code, b.close, b.pre_close, b.volume, b.is_suspended, b.fetched_at)
        .where(
            b.trade_date == day,
            b.adj_type == "none",
            b.source == "mairui",
            b.source_licence_id == licence,
            b.fetched_at <= cutoff,
            final_history_bar_clause(b.trade_date, b.fetched_at),
        )
    ).all()
    seen: set[str] = set()
    sh_valid = sz_valid = advancing = 0
    latest_at: dt.datetime | None = None
    for r in rows:
        if r.code in seen:
            continue
        in_sh = r.code in sh_pool
        in_sz = r.code in sz_pool
        if not (in_sh or in_sz):
            continue
        seen.add(r.code)
        if r.is_suspended is not False:
            continue
        if r.volume is None or r.volume <= 0:
            continue
        if r.close is None or r.pre_close is None or r.close <= 0 or r.pre_close <= 0:
            continue
        if not (r.close.is_finite() and r.pre_close.is_finite()):
            continue
        if in_sh:
            sh_valid += 1
        else:
            sz_valid += 1
        if r.close > r.pre_close:
            advancing += 1
        if latest_at is None or r.fetched_at > latest_at:
            latest_at = r.fetched_at
    if not (_coverage_ok(sh_valid, len(sh_pool)) and _coverage_ok(sz_valid, len(sz_pool))):
        return BreadthDay(
            day, sh_valid, len(sh_pool), sz_valid, len(sz_pool), advancing, None,
            "daily_bars", latest_at, "coverage_below_95pct",
        )
    total_valid = sh_valid + sz_valid
    val = _quantize4(Decimal(advancing) / Decimal(total_valid))
    return BreadthDay(
        day, sh_valid, len(sh_pool), sz_valid, len(sz_pool), advancing, val,
        "daily_bars", latest_at, None,
    )


def _breadth_from_snapshot(
    conn: Connection,
    licence: uuid.UUID,
    day: dt.date,
    prev_open: dt.date | None,
    cutoff: dt.datetime,
    sh_pool: set[str],
    sz_pool: set[str],
) -> BreadthDay:
    log = ingest_request_log.c
    close_start = dt.datetime.combine(day, _SNAPSHOT_CLOSE_TIME, BEIJING)
    close_mark = dt.datetime.combine(day, _MARKET_CLOSE_TIME, BEIJING)
    batch_row = conn.execute(
        select(log.id, log.finished_at)
        .where(
            log.licence_id == licence,
            log.endpoint_key.in_(("mairui.ssjy_all", "/hsrl/ssjy/all")),
            log.status == "done",
            log.http_status == 200,
            log.requested_at >= close_start,
            log.finished_at <= cutoff,
        )
        .order_by(log.requested_at.asc(), log.id.asc())
        .limit(1)
    ).one_or_none()
    if batch_row is None:
        return BreadthDay(
            day, 0, len(sh_pool), 0, len(sz_pool), 0, None,
            "quotes_snapshot", None, "snapshot_batch_missing",
        )
    q = quotes_snapshot.c
    snaps = conn.execute(
        select(q.code, q.price, q.pct_change, q.volume, q.ts, q.fetched_at)
        .where(
            q.source_licence_id == licence,
            q.fetched_at >= close_start,
            q.fetched_at <= cutoff,
            q.ts >= close_mark,
            q.ts <= q.fetched_at,
        )
    ).all()
    prev_closes: set[str] = set()
    if prev_open is not None:
        b = daily_bars.c
        prev_closes = set(
            conn.scalars(
                select(b.code).where(
                    b.trade_date == prev_open,
                    b.adj_type == "none",
                    b.source == "mairui",
                    b.source_licence_id == licence,
                    b.fetched_at <= cutoff,
                    b.close.is_not(None),
                    b.close > 0,
                    final_history_bar_clause(b.trade_date, b.fetched_at),
                )
            )
        )
    seen: set[str] = set()
    sh_valid = sz_valid = advancing = 0
    latest_at: dt.datetime | None = batch_row.finished_at
    for r in snaps:
        if r.code in seen:
            continue
        in_sh = r.code in sh_pool
        in_sz = r.code in sz_pool
        if not (in_sh or in_sz):
            continue
        seen.add(r.code)
        if r.code not in prev_closes:
            continue
        if r.volume is None or r.volume <= 0:
            continue
        if r.price is None or r.price <= 0 or r.pct_change is None:
            continue
        if not (r.price.is_finite() and r.pct_change.is_finite()):
            continue
        if in_sh:
            sh_valid += 1
        else:
            sz_valid += 1
        if r.pct_change > 0:
            advancing += 1
        if latest_at is None or r.fetched_at > latest_at:
            latest_at = r.fetched_at
    if not (_coverage_ok(sh_valid, len(sh_pool)) and _coverage_ok(sz_valid, len(sz_pool))):
        return BreadthDay(
            day, sh_valid, len(sh_pool), sz_valid, len(sz_pool), advancing, None,
            "quotes_snapshot", latest_at, "coverage_below_95pct",
        )
    val = _quantize4(Decimal(advancing) / Decimal(sh_valid + sz_valid))
    return BreadthDay(
        day, sh_valid, len(sh_pool), sz_valid, len(sz_pool), advancing, val,
        "quotes_snapshot", latest_at, None,
    )


def evaluate_from_series(
    days: Sequence[dt.date],
    index_closes: Mapping[dt.date, Decimal],
    breadth_days: Mapping[dt.date, BreadthDay],
    *,
    target_day: dt.date,
    available_at: dt.datetime | None = None,
) -> MarketRegimeResult:
    """Pure deterministic F24/F25 evaluator over ordered open trading days ending at target_day."""
    base_meta: dict[str, Any] = {
        "algo_version": ALGO_VERSION,
        "display_notice": DISPLAY_NOTICE,
        "coverage_notice": COVERAGE_NOTICE,
        "thresholds": {"up": str(UP_THRESHOLD), "down": str(DOWN_THRESHOLD), "unverified": True},
        "coverage_pct": COVERAGE_PCT,
        "target_day": target_day.isoformat(),
    }
    if not days or days[-1] != target_day or len(days) < BREADTH_WINDOW + 1:
        msg = (
            f"开市日序列不足（{len(days)}/{BREADTH_WINDOW + 1}）；"
            f"{DISPLAY_NOTICE}；{COVERAGE_NOTICE}"
        )
        return MarketRegimeResult(
            None, None, available_at, msg, {**base_meta, "issue": "calendar_short"}
        )

    d_breadth = breadth_days.get(target_day)
    if d_breadth is None or d_breadth.value is None:
        issue = d_breadth.issue if d_breadth else "breadth_missing"
        msg = f"{target_day} 当日宽度未通过（{issue}）；{DISPLAY_NOTICE}；{COVERAGE_NOTICE}"
        return MarketRegimeResult(None, None, available_at, msg, {**base_meta, "issue": issue})

    # Evaluate candidate days (last 2+ open days for 2-day confirmation).
    raw_states: list[MarketRegime | None] = []
    last_issue: str | None = None
    last_ma60_count = 0
    last_breadth_count = 0
    for idx in range(BREADTH_WINDOW - 1, len(days)):
        cand = days[idx]
        idx_close = index_closes.get(cand)
        win20 = days[idx - INDEX_MA20_WINDOW + 1 : idx + 1]
        win60 = days[max(0, idx - INDEX_MA60_WINDOW + 1) : idx + 1]
        closes20 = [index_closes[d] for d in win20 if d in index_closes]
        closes60 = [index_closes[d] for d in win60 if d in index_closes]
        bvals: list[Decimal] = [
            v
            for d in win20
            if d in breadth_days and (v := breadth_days[d].value) is not None
        ]
        last_ma60_count = len(closes60)
        last_breadth_count = len(bvals)
        if (
            idx_close is None
            or len(closes20) < INDEX_MA20_WINDOW
            or len(closes60) < INDEX_MA60_MIN_VALID
        ):
            raw_states.append(None)
            last_issue = f"index_warmup_short:{len(closes60)}/{INDEX_MA60_MIN_VALID}"
            continue
        if len(bvals) < BREADTH_MIN_VALID:
            raw_states.append(None)
            last_issue = f"breadth_window_short:{len(bvals)}/{BREADTH_MIN_VALID}"
            continue
        ma20 = sum(closes20, Decimal(0)) / Decimal(len(closes20))
        ma60 = sum(closes60, Decimal(0)) / Decimal(len(closes60))
        sma20 = sum(bvals, Decimal(0)) / Decimal(len(bvals))
        raw_states.append(_classify_raw(idx_close, ma20, ma60, sma20))

    confirmed = confirm_regime_series(raw_states)
    meta = {
        **base_meta,
        "index_ma60_valid": last_ma60_count,
        "breadth_window_valid": last_breadth_count,
        "target_coverage": {
            "sh": f"{d_breadth.sh_valid}/{d_breadth.sh_total}",
            "sz": f"{d_breadth.sz_valid}/{d_breadth.sz_total}",
            "source": d_breadth.source,
        },
        "confirmed": confirmed.value if confirmed else None,
    }
    if confirmed is None:
        reason = last_issue or "two_day_confirmation_pending"
        msg = f"大盘环境未确认（{reason}）；{DISPLAY_NOTICE}；{COVERAGE_NOTICE}"
        return MarketRegimeResult(None, None, available_at, msg, {**meta, "issue": reason})
    return MarketRegimeResult(confirmed, _regime_range(confirmed), available_at, None, meta)


def read(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID | None,
    day: dt.date,
    cutoff: dt.datetime,
) -> MarketRegimeResult:
    """Single read-only producer for F24/F25 market regime (never writes DB or triggers egress)."""
    _ = owner
    if licence is None:
        msg = f"缺少有效数据证照；{DISPLAY_NOTICE}；{COVERAGE_NOTICE}"
        return MarketRegimeResult(
            None, None, None, msg, {"algo_version": ALGO_VERSION, "issue": "no_licence"}
        )

    c = trading_calendar.c
    open_days = list(
        reversed(
            list(
                conn.scalars(
                    select(c.date)
                    .where(c.is_open.is_(True), c.date <= day)
                    .order_by(c.date.desc())
                    .limit(INDEX_MA60_WINDOW + 1)
                )
            )
        )
    )
    if not open_days or open_days[-1] != day:
        msg = f"交易日历未覆盖 {day}；{DISPLAY_NOTICE}；{COVERAGE_NOTICE}"
        return MarketRegimeResult(
            None, None, None, msg, {"algo_version": ALGO_VERSION, "issue": "calendar_uncovered"}
        )

    # Reuse index_regime benchmark index close reader (same licence, 15:30 final, <= cutoff).
    idx_res = index_regime.read(conn, licence, day, cutoff)
    b = daily_bars.c
    idx_rows = conn.execute(
        select(b.trade_date, b.close, b.fetched_at)
        .where(
            b.code == index_regime.BENCHMARK,
            b.adj_type == "none",
            b.source == INDEX_SOURCE,
            b.source_licence_id == licence,
            b.trade_date.in_(open_days),
            b.fetched_at <= cutoff,
            b.close.is_not(None),
            b.close > 0,
        )
    ).all()
    index_closes: dict[dt.date, Decimal] = {}
    latest_at = idx_res.available_at
    for r in idx_rows:
        if r.close.is_finite():
            index_closes[r.trade_date] = r.close
            if latest_at is None or r.fetched_at > latest_at:
                latest_at = r.fetched_at

    # Compute breadth over the latest 21 open trading days (20-day window + prior confirmation day).
    breadth_window_days = open_days[-(BREADTH_WINDOW + 1) :]
    breadth_map: dict[dt.date, BreadthDay] = {}
    for pos, d in enumerate(breadth_window_days):
        sh_pool, sz_pool = _listed_sh_sz_universe(conn, d)
        if d == day:
            prev_open = breadth_window_days[pos - 1] if pos > 0 else None
            bd = _breadth_from_snapshot(conn, licence, d, prev_open, cutoff, sh_pool, sz_pool)
        else:
            bd = _breadth_from_history(conn, licence, d, cutoff, sh_pool, sz_pool)
        breadth_map[d] = bd
        if bd.available_at is not None and (latest_at is None or bd.available_at > latest_at):
            latest_at = bd.available_at

    return evaluate_from_series(
        open_days, index_closes, breadth_map, target_day=day, available_at=latest_at
    )
