"""收盘涨跌停按证券板块、有效期风险标记和上市日历映射版本规则，近 45 日核对 IPO 开市日数。

这些逐行映射未经线上库核实，重新上市、退市整理期首日和恢复上市缺少证据字段，
遇到退市整理标记或北交所证券时返回空值。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import cast

from pydantic import ValidationError
from sqlalchemy import Connection, select

from app.config_files import MarketRuleSegment
from app.db.tables.market import security_risk_flag_history, trading_calendar
from app.db.tables.strategy import market_rule_versions
from app.schemas.enums import Board, SecurityRiskFlag

TICK = Decimal("0.01")
IPO_LOOKBACK = dt.timedelta(days=45)


@dataclass(frozen=True)
class _Bar:
    code: str
    board: Board
    list_date: dt.date
    risk_flag: object
    close: Decimal
    pre_close: Decimal


def _mapping(row: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], row._mapping)  # type: ignore[attr-defined]


def _limit_prices(pre_close: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    rate = Decimal(str(pct)) / 100
    up = (pre_close * (1 + rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    down = (pre_close * (1 - rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    return max(up, pre_close + TICK), max(TICK, min(down, pre_close - TICK))


def _countable_bars(
    rows: list[object], stocks: Mapping[str, object], day: dt.date
) -> list[_Bar] | None:
    bars = []
    for row in rows:
        bar = _mapping(row)
        if bar.get("trade_date") != day:
            return None
        suspended, volume = bar.get("is_suspended"), bar.get("volume")
        if not isinstance(suspended, bool) or not isinstance(volume, (Decimal, int)):
            return None
        if not Decimal(volume).is_finite() or volume < 0:
            return None
        if suspended or volume == 0:
            continue
        code = bar.get("code")
        if not isinstance(code, str) or code.endswith(".BJ") or code not in stocks:
            return None
        stock = _mapping(stocks[code])
        board, list_date = stock.get("board"), stock.get("list_date")
        if board not in (Board.MAIN, Board.CHINEXT, Board.STAR) or stock.get("exchange") == "BJ":
            return None
        if not isinstance(list_date, dt.date) or list_date > day:
            return None
        close, pre_close = bar.get("close"), bar.get("pre_close")
        if (
            not isinstance(close, Decimal)
            or not close.is_finite()
            or close % TICK != 0
            or not isinstance(pre_close, Decimal)
            or not pre_close.is_finite()
            or pre_close <= 0
        ):
            return None
        bars.append(
            _Bar(code, Board(cast(str, board)), list_date, stock.get("risk_flag"), close, pre_close)
        )
    return bars


def _rule_segment(conn: Connection, day: dt.date, as_of: dt.datetime) -> MarketRuleSegment | None:
    versions = market_rule_versions.c
    rules = conn.execute(
        select(versions.rules)
        .where(versions.effective_from <= day, versions.created_at <= as_of)
        .order_by(versions.effective_from.desc())
        .limit(1)
    ).scalar_one_or_none()
    if rules is None:
        return None
    try:
        return MarketRuleSegment.model_validate(rules)
    except ValidationError:
        return None


def _main_board_st(conn: Connection, bars: list[_Bar], day: dt.date) -> set[str] | None:
    main = {bar.code: bar.risk_flag for bar in bars if bar.board == Board.MAIN}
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


def _ipo_open_days(conn: Connection, bars: list[_Bar], day: dt.date) -> dict[dt.date, int] | None:
    first = min((bar.list_date for bar in bars if day - bar.list_date < IPO_LOOKBACK), default=None)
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
    rows: list[object],
    stocks: Mapping[str, object],
    as_of: dt.datetime,
) -> tuple[int, int] | None:
    """Return close limit counts when every countable bar has sufficient evidence."""
    day = _mapping(rows[0]).get("trade_date") if rows else None
    if not isinstance(day, dt.date):
        return None
    bars = _countable_bars(rows, stocks, day)
    if not bars:
        return None
    segment = _rule_segment(conn, day, as_of)
    if segment is None:
        return None
    st = _main_board_st(conn, bars, day)
    if st is None:
        return None
    if any(bar.board != Board.MAIN and bar.risk_flag == SecurityRiskFlag.DELISTING for bar in bars):
        return None
    open_days = _ipo_open_days(conn, bars, day)
    if open_days is None:
        return None

    pct = segment.price_limit_pct
    limits = {Board.MAIN: pct.main_board, Board.CHINEXT: pct.chinext, Board.STAR: pct.star}
    ipo_days = segment.no_limit.registered_ipo_first_days
    up = down = 0
    for bar in bars:
        if bar.list_date in open_days and open_days[bar.list_date] <= ipo_days:
            continue
        upper, lower = _limit_prices(
            bar.pre_close, pct.main_board_st if bar.code in st else limits[bar.board]
        )
        up += int(bar.close >= upper)
        down += int(bar.close <= lower)
    return up, down
