"""Owner-scoped 1m display projection. This reader never collects market data."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import groupby
from typing import Any

from sqlalchemy import Date, Select, cast, func, select
from sqlalchemy.engine import Connection, RowMapping

from app.aggregates.calendar import market_clock
from app.config_files import MarketRulesConfig
from app.db.tables.market import trading_calendar
from app.marketdata.bars_read import BarsQuery
from app.marketdata.daily_finality import BEIJING, effective_daily_bars, final_daily_bar_clause
from app.marketdata.minute_units import UNIT_PENDING, share_factor
from app.marketdata.opening_auction_read import (
    GRID_SIZE,
    OPENING_AUCTION_PENDING,
    opening_adjustments,
    owned_suspensions,
    visible_minutes,
)
from app.schemas.enums import MarketSession

OPEN = dt.time(9, 30)
SESSIONS = ((dt.time(9, 31), dt.time(11, 30)), (dt.time(13, 1), dt.time(15)))
CLOSE = SESSIONS[-1][1]
ONE_MINUTE = dt.timedelta(minutes=1)
ACTIVE = {MarketSession.MORNING, MarketSession.AFTERNOON, MarketSession.CLOSING_AUCTION}
PRICES = ("open", "high", "low", "close")


def _at(day: dt.date, time: dt.time = dt.time()) -> dt.datetime:
    return dt.datetime.combine(day, time, BEIJING)


def _previous_open(conn: Connection, before: dt.date) -> dt.date | None:
    day: dt.date | None = conn.scalar(select(func.max(trading_calendar.c.date)).where(
        trading_calendar.c.is_open, trading_calendar.c.date < before,
    ))
    return day


def _gap(key: str, message: str, reason: str = "no_source") -> dict[str, str]:
    return {"key": key, "reason": reason, "message": message}


def _day_bounds(query: BarsQuery, conn: Connection, now: dt.datetime) -> tuple[
    dt.date | None, dt.date | None,
]:
    if query.start is not None or query.end is not None or query.before is not None:
        return query.start, query.end
    cutoff = now.date() + dt.timedelta(days=int(now.time() >= OPEN))
    day = _previous_open(conn, cutoff)
    return day, day


def _visible_minutes(
    conn: Connection,
    code: str,
    licence: uuid.UUID,
    now: dt.datetime,
    start: dt.date | None,
    end: dt.date | None,
    before: dt.datetime | None,
    *,
    warn_off_grid: bool = False,
) -> Select[Any]:
    visible = visible_minutes(
        conn, code, licence, now, start, end, before, warn_off_grid=warn_off_grid,
    )
    cols = visible.selected_columns
    return visible.where(
        cols.low > 0, cols.high < Decimal("Infinity"),
        cols.open.between(cols.low, cols.high), cols.close.between(cols.low, cols.high),
    )


def _measure(value: Decimal | None) -> Decimal | None:
    return value if value is not None and value.is_finite() and value >= 0 else None


def _day_share_factors(
    conn: Connection, code: str, licence: uuid.UUID, now: dt.datetime,
    page_days: set[dt.date],
) -> tuple[dict[dt.date, int | None], dict[dt.date, tuple[Decimal, Decimal] | None]]:
    # 同一证书和来源按整日可见修订判定，翻页游标仅用于展示查询。
    visible = _visible_minutes(conn, code, licence, now, min(page_days), max(page_days), None)
    bars = visible.subquery().c
    day = cast(bars.ts.op("AT TIME ZONE")(BEIJING.key), Date)
    measures = select(day, bars.low, bars.high, bars.volume, bars.amount)
    rows = conn.execute(measures.where(day.in_(page_days)).order_by(day))
    factors = {}
    totals = {}
    for trade_day, same_day in groupby(rows, key=lambda row: row[0]):
        values = [(lo, hi, _measure(v), _measure(a)) for _, lo, hi, v, a in same_day]
        factor = factors[trade_day] = share_factor(values)
        if factor is not None and len(values) == GRID_SIZE:
            totals[trade_day] = (
                sum(v * factor for _, _, v, _ in values if v is not None),
                sum(a for _, _, _, a in values if a is not None),
            )
    opening = opening_adjustments(
        conn, code, licence, now, min(page_days), max(page_days), factors, ignore_zero_opening=True,
    )
    for trade_day in opening.keys() - totals.keys():
        opening[trade_day] = None
    # Compare only all 240 regular minutes to this owner's visible final raw daily bar.
    if totals:
        d = effective_daily_bars(conn, now).c
        daily = select(d.trade_date, d.volume, d.amount).where(
            d.code == code, d.trade_date.in_(totals), d.adj_type == "none", d.source == "mairui",
            d.source_licence_id == licence, d.is_suspended.is_(False), d.fetched_at <= now,
            final_daily_bar_clause(d.trade_date, d.fetched_at),
        )
        for trade_day, day_volume, day_amount in conn.execute(daily):
            volume, amount = totals[trade_day]
            extra = opening.get(trade_day) or (0, 0)
            if ((_measure(day_volume) is not None and day_volume != volume + extra[0])
                or (_measure(day_amount) is not None and day_amount != amount + extra[1])):
                factors[trade_day] = None
    return factors, opening


def _previous_close(
    conn: Connection, code: str, licence: uuid.UUID, day: dt.date, now: dt.datetime,
) -> Decimal | None:
    previous = _previous_open(conn, day)
    if previous is None:
        return None
    bars = effective_daily_bars(conn, now).c
    close: Decimal | None = conn.scalar(select(bars.close).where(
        bars.code == code, bars.trade_date == previous, bars.adj_type == "none",
        bars.source == "mairui", bars.source_licence_id == licence,
        bars.fetched_at <= now, bars.is_suspended.is_(False),
        bars.close > 0, bars.close < Decimal("Infinity"),
        final_daily_bar_clause(bars.trade_date, bars.fetched_at),
    ))
    return close


def _opening_gap(
    conn: Connection,
    query: BarsQuery,
    now: dt.datetime,
    start: dt.date | None,
    end: dt.date | None,
    before: dt.datetime | None,
    key: str,
) -> dict[str, str] | None:
    today = now.date()
    upper_day = before.date() if before is not None else query.end
    explicit_today = query.start == today or (
        query.start is None and upper_day == today
    )
    opening_pending = explicit_today and now.time() < SESSIONS[0][0]
    single_day = start is not None and start == end
    day = start if single_day else (today if opening_pending else None)
    if day is None:
        return None
    opened = conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day))
    if single_day and opened is False:
        return _gap(key, "非交易日，无分钟线")
    if opened and opening_pending:
        return _gap(key, "今日尚无首根分钟线", "not_yet_published")
    return None


def _suspended_days(
    conn: Connection, code: str, licence: uuid.UUID, now: dt.datetime,
    start: dt.date | None, end: dt.date | None, before: dt.datetime | None,
) -> list[dt.date]:
    last_day = min(end or now.date(), now.date())
    suspended = owned_suspensions(conn, code, licence, now)
    trade_date = suspended.selected_columns.trade_date
    stmt = suspended.join(
        trading_calendar, trading_calendar.c.date == trade_date,
    ).where(trading_calendar.c.is_open, trade_date <= last_day)
    if before is not None:
        # An exclusive cursor at or before 09:31 admits no minutes of its own day.
        cursor_day = before.date()
        stmt = stmt.where(trade_date < cursor_day if before.time() <= SESSIONS[0][0]
                          else trade_date <= cursor_day)
    if start is not None:
        stmt = stmt.where(trade_date >= start)
    return list(conn.scalars(stmt.order_by(trade_date)))


def _minute_items(
    rows: Sequence[RowMapping], days: Sequence[dt.date], factors: Mapping[dt.date, int | None],
    opening: Mapping[dt.date, tuple[Decimal, Decimal] | None], now: dt.datetime,
    before: dt.datetime | None, key: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[dict[str, str]]]:
    items: list[dict[str, Any]] = []
    unit_gaps: list[dict[str, str]] = []
    missing_gaps: list[dict[str, str]] = []
    by_day = {
        day: {row["ts"].astimezone(BEIJING): row for row in same_day}
        for day, same_day in groupby(rows, key=lambda row: row["ts"].astimezone(BEIJING).date())
    }
    for day in days:
        by_minute = by_day.get(day, {})
        if not by_minute:
            # A wholly absent completed day has two sessions. Never count a future
            # minute, or cross a cursor within its trading session.
            for first, last in SESSIONS:
                begin, finish = _at(day, first), min(_at(day, last), now)
                if before is not None:
                    finish = min(finish, before - dt.timedelta(microseconds=1))
                if begin <= finish:
                    finish = finish.replace(second=0, microsecond=0)
                    missing_gaps.append(_missing_gap(key, begin, finish))
            continue
        adjustment = opening.get(day)
        opening_unknown = day in opening and adjustment is None
        if opening_unknown:
            unit_gaps.append(_gap(f"{key}.{day}.auction", OPENING_AUCTION_PENDING))
        factor = factors.get(day)
        if factor is None:
            unit_gaps.append(_gap(f"{key}.{day.isoformat()}.unit", UNIT_PENDING))
        gap_end = _at(day, CLOSE) if day < now.date() or now.time() >= CLOSE else max(by_minute)
        total_shares = total_amount = Decimal(0)
        complete_prefix = True
        for first, last in SESSIONS:
            missing_from = None
            t = _at(day, first)
            limit = min(_at(day, last), gap_end)
            while t <= limit and (before is None or t < before):
                row = by_minute.get(t)
                if row is None:
                    complete_prefix = False
                    if missing_from is None:
                        missing_from = t
                else:
                    if missing_from is not None:
                        missing_gaps.append(_missing_gap(key, missing_from, t - ONE_MINUTE))
                        missing_from = None
                    volume = _measure(row["volume"])
                    amount = _measure(row["amount"])
                    shares = None if volume is None or factor is None else volume * factor
                    if volume == 0 and amount == 0:
                        shares = volume
                    if t.time() == SESSIONS[0][0]:
                        if opening_unknown:
                            shares = amount = None
                        elif adjustment is not None and shares is not None and amount is not None:
                            shares += adjustment[0]
                            amount += adjustment[1]
                    avg = None
                    if shares is None or amount is None:
                        complete_prefix = False
                    if complete_prefix and shares is not None and amount is not None:
                        total_shares += shares
                        total_amount += amount
                        if total_shares > 0:
                            avg = format(round(total_amount / total_shares, 4), "f")
                    items.append({
                        "t": t.isoformat(),
                        **{name: format(row[name], "f") for name in PRICES},
                        "volume": None if shares is None else format(shares, "f"),
                        "amount": None if amount is None else format(amount, "f"),
                        "pre_close": None,
                        "avg_price": avg,
                        "is_final": row["is_final"],
                    })
                t += ONE_MINUTE
            if missing_from is not None:
                missing_gaps.append(_missing_gap(key, missing_from, t - ONE_MINUTE))
    return items, unit_gaps, missing_gaps


def _minute_gaps(
    key: str, suspended: Sequence[dt.date], missing: Sequence[dict[str, str]] = (),
    *, unit_gaps: Sequence[dict[str, str]] = (),
) -> list[dict[str, str]]:
    suspension_gaps = [_gap(f"{key}.{day}", "当日停牌", "suspended") for day in suspended]
    other_gaps = [*suspension_gaps, *missing]
    suspension_count = len(suspension_gaps)
    # 为每个待核日保留提示，合并其余缺口。
    if other_gaps and len(other_gaps) + len(unit_gaps) > 20:
        cutoff = max(0, 19 - len(unit_gaps))
        day_text = other_gaps[cutoff]["key"].removeprefix(key + ".")[:10]
        other_gaps[cutoff:] = [_gap(f"{key}.{day_text}.overflow", "其余分钟缺口已合并")]
        suspension_count = min(suspension_count, cutoff)
    return [*other_gaps[:suspension_count], *unit_gaps, *other_gaps[suspension_count:]]


def _missing_gap(key: str, first: dt.datetime, last: dt.datetime) -> dict[str, str]:
    count = (last - first) // ONE_MINUTE + 1
    return _gap(f"{key}.{first:%Y-%m-%dT%H:%M}/{last:%H:%M}", f"缺 {count} 分钟")


def read_owned_minutes(
    conn: Connection, code: str, licence: uuid.UUID, query: BarsQuery,
    now: dt.datetime, rules: MarketRulesConfig, content: dict[str, Any],
) -> dict[str, Any]:
    local = now.astimezone(BEIJING)
    key = f"bars.{code}.1m"
    start, end = _day_bounds(query, conn, local)
    if start is None and end is None and query.before is None:
        content["gaps"] = [_gap(key, "交易日历无可见开市日")]
        return content
    before = (
        dt.datetime.fromisoformat(query.before).astimezone(BEIJING)
        if query.before is not None else None
    )
    day_gap = _opening_gap(conn, query, local, start, end, before, key)
    if day_gap is not None:
        content["gaps"] = [day_gap]
        return content
    visible = _visible_minutes(conn, code, licence, now, start, end, before, warn_off_grid=True)
    # Order by the projected timestamp; the ranked rows expose no Row.t aliases.
    rows = conn.execute(visible.order_by(visible.selected_columns.ts.desc()).limit(query.limit + 1))
    page = list(rows.mappings())
    if not page:
        suspended = _suspended_days(conn, code, licence, local, start, end, before)
        content["gaps"] = _minute_gaps(key, suspended) or [_gap(key, "该时段无可见的本人分钟行情")]
        return content
    more = len(page) > query.limit
    page = page[:query.limit]
    page.reverse()
    first = page[0]["ts"].astimezone(BEIJING)
    latest = page[-1]["ts"].astimezone(BEIJING)
    prefix = []
    if first.time() > SESSIONS[0][0]:
        earlier = _visible_minutes(conn, code, licence, now, first.date(), first.date(), first)
        prefix = list(conn.execute(earlier.order_by(earlier.selected_columns.ts)).mappings())
    gap_start = first.date() if more or start is None else start
    gap_end = min(end, local.date()) if end else latest.date()
    days = list(conn.scalars(select(trading_calendar.c.date).where(
        trading_calendar.c.is_open, trading_calendar.c.date.between(gap_start, gap_end),
    ).order_by(trading_calendar.c.date)))
    suspended = _suspended_days(conn, code, licence, local, gap_start, end, before)
    suspended_set = set(suspended)
    open_days = [day for day in days if day not in suspended_set]
    page_days = {row["ts"].astimezone(BEIJING).date() for row in page}
    factors, opening = _day_share_factors(conn, code, licence, now, page_days)
    items, unit_gaps, missing = _minute_items(
        [*prefix, *page], open_days, factors, opening, local, before, key,
    )
    gaps = _minute_gaps(key, suspended, missing, unit_gaps=unit_gaps)
    pre_close = _previous_close(conn, code, licence, first.date(), now)
    if pre_close is None:
        gaps.append(_gap(f"{key}.pre_close", "本人证书无上一开市日终值"))
    stale = (
        latest.date() == local.date()
        and now - latest > dt.timedelta(seconds=180)
        and market_clock(conn, now, rules).session in ACTIVE
    )
    content.update(
        items=items[len(prefix):],
        pre_close=None if pre_close is None else format(pre_close, "f"),
        next_before=first.isoformat() if more else None,
        data_as_of=latest.isoformat(),
        data_status="partial" if gaps else ("stale" if stale else "fresh"),
        gaps=gaps,
    )
    return content
