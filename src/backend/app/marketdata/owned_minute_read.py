"""Owner-scoped 1m display projection. This reader never collects market data."""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Sequence
from decimal import Decimal
from itertools import groupby
from typing import Any

from sqlalchemy import Date, Select, Time, cast, func, or_, select
from sqlalchemy.engine import Connection, RowMapping

from app.aggregates.calendar import market_clock
from app.config_files import MarketRulesConfig
from app.db.tables.market import daily_bars, minute_bars, trading_calendar
from app.marketdata.bars_read import BarsQuery
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause
from app.schemas.enums import MarketSession

log = logging.getLogger(__name__)
OPEN = dt.time(9, 30)
SESSIONS = ((dt.time(9, 31), dt.time(11, 30)), (dt.time(13, 1), dt.time(15)))
CLOSE = SESSIONS[-1][1]
ONE_MINUTE = dt.timedelta(minutes=1)
ACTIVE = {MarketSession.MORNING, MarketSession.AFTERNOON, MarketSession.CLOSING_AUCTION}
PRICES = ("open", "high", "low", "close")
SHARES_PER_LOT = 100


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
    cols = minute_bars.c
    local = cols.ts.op("AT TIME ZONE")(BEIJING.key)
    clock = cast(local, Time)
    stmt = select(minute_bars).join(
        trading_calendar, trading_calendar.c.date == cast(local, Date),
    ).where(
        cols.code == code,
        cols.source == "mairui",
        cols.source_licence_id == licence,
        cols.fetched_at <= now,
        cols.ts <= now,
        trading_calendar.c.is_open,
    )
    if start is not None:
        stmt = stmt.where(cols.ts >= _at(start))
    if end is not None:
        stmt = stmt.where(cols.ts <= _at(end, dt.time.max))
    if before is not None:
        stmt = stmt.where(cols.ts < before)
    grid = (func.date_trunc("minute", local) == local) & or_(
        *(clock.between(first, last) for first, last in SESSIONS),
    )
    if warn_off_grid and conn.execute(stmt.where(~grid).limit(1)).first() is not None:
        log.warning("owned_minute_read_off_grid")
    # Select the highest visible revision before checking finality or completeness.
    ranked = stmt.where(grid).add_columns(
        func.row_number().over(
            partition_by=cols.ts, order_by=(cols.revision.desc(), cols.row_id.desc()),
        ).label("position"),
    ).subquery()
    return select(ranked).where(
        ranked.c.position == 1,
        ranked.c.is_final.is_not(None),
        *(ranked.c[name].is_not(None) for name in PRICES),
    )


def _previous_close(
    conn: Connection, code: str, licence: uuid.UUID, day: dt.date, now: dt.datetime,
) -> Decimal | None:
    previous = _previous_open(conn, day)
    if previous is None:
        return None
    bars = daily_bars.c
    close: Decimal | None = conn.scalar(select(bars.close).where(
        bars.code == code, bars.trade_date == previous, bars.adj_type == "none",
        bars.source == "mairui", bars.source_licence_id == licence,
        bars.fetched_at <= now, bars.is_suspended.is_not(True),
        final_daily_bar_clause(bars.trade_date, bars.fetched_at),
    ))
    return close


def _single_day_gap(
    conn: Connection,
    code: str,
    licence: uuid.UUID,
    now: dt.datetime,
    start: dt.date | None,
    end: dt.date | None,
    key: str,
    *,
    explicit: bool,
) -> dict[str, str] | None:
    if start is not None and start == end:
        opened = conn.scalar(select(trading_calendar.c.is_open).where(
            trading_calendar.c.date == start,
        ))
        if opened is False:
            return _gap(key, "非交易日，无分钟线")
        if explicit and opened and start == now.date() and now.time() < SESSIONS[0][0]:
            return _gap(key, "今日尚无首根分钟线", "not_yet_published")
        bars = daily_bars.c
        if conn.scalar(select(bars.is_suspended).where(
            bars.code == code, bars.trade_date == start, bars.adj_type == "none",
            bars.source == "mairui", bars.source_licence_id == licence, bars.fetched_at <= now,
        )) is True:
            return _gap(f"{key}.{start}", "当日停牌", "suspended")
    return None


def _minute_items(
    rows: Sequence[RowMapping], days: Sequence[dt.date], now: dt.datetime,
    before: dt.datetime | None, key: str,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    items: list[dict[str, Any]] = []
    gaps: list[dict[str, str]] = []
    by_day = {
        day: {row["ts"].astimezone(BEIJING): row for row in same_day}
        for day, same_day in groupby(rows, key=lambda row: row["ts"].astimezone(BEIJING).date())
    }
    for day in days:
        by_minute = by_day.get(day, {})
        if not by_minute:
            gaps.extend(_missing_gap(key, _at(day, first), _at(day, last))
                        for first, last in SESSIONS)
            continue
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
                        gaps.append(_missing_gap(key, missing_from, t - ONE_MINUTE))
                        missing_from = None
                    # This ingest stores source lots. The Bar response uses shares.
                    volume = row["volume"]
                    shares = None if volume is None else volume * SHARES_PER_LOT
                    amount = row["amount"]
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
                gaps.append(_missing_gap(key, missing_from, t - ONE_MINUTE))
    if len(gaps) > 20:
        day_text = gaps[19]["key"].removeprefix(key + ".")[:10]
        gaps[19:] = [_gap(f"{key}.{day_text}.overflow", "其余分钟缺口已合并")]
    return items, gaps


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
    day_gap = _single_day_gap(
        conn, code, licence, local, start, end, key,
        explicit=query.start is not None or query.end is not None,
    )
    if day_gap is not None:
        content["gaps"] = [day_gap]
        return content
    before = dt.datetime.fromisoformat(query.before) if query.before is not None else None
    visible = _visible_minutes(conn, code, licence, now, start, end, before, warn_off_grid=True)
    # Order by the projected timestamp; the ranked rows expose no Row.t aliases.
    rows = conn.execute(visible.order_by(visible.selected_columns.ts.desc()).limit(query.limit + 1))
    page = list(rows.mappings())
    if not page:
        content["gaps"] = [_gap(key, "该时段无可见分钟线")]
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
    days = [first.date()]
    if first.date() != latest.date():
        days = list(conn.scalars(select(trading_calendar.c.date).where(
            trading_calendar.c.is_open,
            trading_calendar.c.date.between(first.date(), latest.date()),
        ).order_by(trading_calendar.c.date)))
    items, gaps = _minute_items([*prefix, *page], days, local, before, key)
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
