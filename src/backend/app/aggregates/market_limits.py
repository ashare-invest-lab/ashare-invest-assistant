"""收盘涨跌停按证券板块、有效期风险标记和上市日历映射版本规则，近 45 日核对 IPO 开市日数。

这些逐行映射未经线上库核实，重新上市、退市整理期首日和恢复上市缺少证据字段，
遇到退市整理标记或北交所证券时返回空值。
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import cast
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import Connection, select

from app.config_files import MarketRuleSegment
from app.db.tables.market import daily_bars, security_risk_flag_history, trading_calendar
from app.db.tables.strategy import market_rule_versions
from app.schemas.enums import Board, SecurityRiskFlag

TICK = Decimal("0.01")
IPO_LOOKBACK = dt.timedelta(days=45)
BEIJING = ZoneInfo("Asia/Shanghai")
FINAL_AFTER = dt.time(17, 10)


@dataclass(frozen=True)
class _Stock:
    code: str
    board: Board
    list_date: dt.date
    risk_flag: object


def _mapping(row: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], row._mapping)  # type: ignore[attr-defined]


def _limit_prices(pre_close: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    rate = Decimal(str(pct)) / 100
    up = (pre_close * (1 + rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    down = (pre_close * (1 - rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    return max(up, pre_close + TICK), max(TICK, min(down, pre_close - TICK))


def _pool_stocks(stocks: Mapping[str, object], day: dt.date) -> list[_Stock] | None:
    pool = []
    for code, row in stocks.items():
        stock = _mapping(row)
        board, list_date = stock.get("board"), stock.get("list_date")
        risk_flag = stock.get("risk_flag")
        if (
            code.endswith(".BJ")
            or stock.get("exchange") not in ("SH", "SZ")
            or board not in (Board.MAIN, Board.CHINEXT, Board.STAR)
            or risk_flag == SecurityRiskFlag.DELISTING
        ):
            return None
        if not isinstance(list_date, dt.date) or list_date > day:
            return None
        pool.append(_Stock(code, Board(cast(str, board)), list_date, risk_flag))
    return pool


def _visible_bars(
    conn: Connection,
    codes: Mapping[str, object],
    day: dt.date,
    licence: uuid.UUID,
    as_of: dt.datetime,
) -> dict[str, Mapping[str, object]]:
    b = daily_bars.c
    rows = conn.execute(
        select(b.code, b.is_suspended, b.volume, b.close, b.pre_close)
        .where(
            b.code.in_(list(codes)),
            b.trade_date == day,
            b.adj_type == "none",
            b.source == "mairui",
            b.source_licence_id == licence,
            b.fetched_at <= as_of,
            b.fetched_at >= dt.datetime.combine(day, FINAL_AFTER, BEIJING),
        )
        .order_by(b.code, b.fetched_at.desc())
    )
    chosen: dict[str, Mapping[str, object]] = {}
    for row in rows:
        chosen.setdefault(row.code, _mapping(row))
    return chosen


def _trading_prices(
    pool: list[_Stock], bars: Mapping[str, Mapping[str, object]], day: dt.date
) -> dict[str, tuple[Decimal, Decimal] | None] | None:
    prices: dict[str, tuple[Decimal, Decimal] | None] = {}
    for stock in pool:
        bar = bars.get(stock.code)
        if bar is None:
            return None
        suspended, volume = bar.get("is_suspended"), bar.get("volume")
        if (
            not isinstance(suspended, bool)
            or not isinstance(volume, (Decimal, int))
            or isinstance(volume, bool)
            or not Decimal(volume).is_finite()
            or volume < 0
        ):
            return None
        if suspended or volume == 0:
            continue
        close, pre_close = bar.get("close"), bar.get("pre_close")
        if (
            not isinstance(close, Decimal)
            or not close.is_finite()
            or close <= 0
            or close % TICK != 0
            or not isinstance(pre_close, Decimal)
            or not pre_close.is_finite()
            or pre_close <= 0
        ):
            if day - stock.list_date >= IPO_LOOKBACK:
                return None
            # 近 45 日内上市的股票须先查开市日，才能判定是否需要比较价。
            prices[stock.code] = None
        else:
            prices[stock.code] = (close, pre_close)
    return prices


def _rule_segment(conn: Connection, day: dt.date, as_of: dt.datetime) -> MarketRuleSegment | None:
    versions = market_rule_versions.c
    version = conn.execute(
        select(versions.rules, versions.source_note)
        .where(versions.effective_from <= day, versions.created_at <= as_of)
        .order_by(versions.effective_from.desc())
        .limit(1)
    ).one_or_none()
    if version is None or not (version.source_note or "").strip():
        return None
    try:
        return MarketRuleSegment.model_validate(version.rules)
    except ValidationError:
        return None


def _main_board_st(conn: Connection, pool: list[_Stock], day: dt.date) -> set[str] | None:
    main = {stock.code: stock.risk_flag for stock in pool if stock.board == Board.MAIN}
    if not main:
        return set()
    history = security_risk_flag_history.c
    covers_day = (history.valid_from <= day) & (
        history.valid_until.is_(None) | (history.valid_until > day)
    )
    seen: set[str] = set()
    covered: dict[str, str | None] = {}
    for code, flag, covers in conn.execute(
        select(history.code, history.risk_flag, covers_day).where(history.code.in_(main))
    ):
        seen.add(code)
        if covers:
            covered[code] = flag

    st: set[str] = set()
    for code, current_flag in main.items():
        if code not in covered and (code in seen or current_flag is not None):
            return None
        flag = covered.get(code)
        if flag in (SecurityRiskFlag.ST, SecurityRiskFlag.STAR_ST):
            st.add(code)
        elif flag is not None:
            return None
    return st


def _ipo_open_days(conn: Connection, pool: list[_Stock], day: dt.date) -> dict[dt.date, int] | None:
    first = min((s.list_date for s in pool if day - s.list_date < IPO_LOOKBACK), default=None)
    if first is None:
        return {}
    calendar = trading_calendar.c
    days = conn.execute(
        select(calendar.date, calendar.is_open)
        .where(calendar.date.between(first, day))
        .order_by(calendar.date.desc())
    ).all()
    if len(days) != (day - first).days + 1 or not days[0].is_open:
        return None
    open_days = 0
    counts = {}
    for date, is_open in days:
        open_days += int(is_open)
        counts[date] = open_days
    return counts


def close_limit_counts(
    conn: Connection,
    *,
    stocks: Mapping[str, object],
    observed_day: dt.date,
    licence: uuid.UUID,
    as_of: dt.datetime,
) -> tuple[int, int] | None:
    """Return close limit counts only with evidence for the entire observed-day pool."""
    day = observed_day
    pool = _pool_stocks(stocks, day)
    if not pool:
        return None
    bars = _visible_bars(conn, stocks, day, licence, as_of)
    prices = _trading_prices(pool, bars, day)
    if prices is None:
        return None
    segment = _rule_segment(conn, day, as_of)
    if segment is None:
        return None
    st = _main_board_st(conn, pool, day)
    if st is None:
        return None
    open_days = _ipo_open_days(conn, pool, day)
    if open_days is None:
        return None

    pct = segment.price_limit_pct
    limits = {Board.MAIN: pct.main_board, Board.CHINEXT: pct.chinext, Board.STAR: pct.star}
    ipo_days = segment.no_limit.registered_ipo_first_days
    up = down = 0
    for stock in pool:
        if stock.code not in prices or open_days.get(stock.list_date, ipo_days + 1) <= ipo_days:
            continue
        price_pair = prices[stock.code]
        if price_pair is None:
            return None
        close, pre_close = price_pair
        upper, lower = _limit_prices(
            pre_close, pct.main_board_st if stock.code in st else limits[stock.board]
        )
        up += int(close >= upper)
        down += int(close <= lower)
    return up, down
