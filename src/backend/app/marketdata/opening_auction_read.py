"""Read owner-scoped opening evidence for existing minute consumers."""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from sqlalchemy import Date, Select, Time, cast, func, or_, select
from sqlalchemy.engine import Connection

from app.db.tables.market import minute_bars, minute_opening_auctions, trading_calendar
from app.marketdata.daily_finality import BEIJING, effective_daily_bars, final_daily_bar_clause
from app.marketdata.minute_units import share_factor

log = logging.getLogger(__name__)
SESSIONS = ((dt.time(9, 31), dt.time(11, 30)), (dt.time(13, 1), dt.time(15)))
PRICES = ("open", "high", "low", "close")
GRID_SIZE = 240
OPENING_AUCTION_PENDING = "开盘竞价量额归属待核"


def _at(day: dt.date, time: dt.time = dt.time()) -> dt.datetime:
    return dt.datetime.combine(day, time, BEIJING)


def owned_suspensions(
    conn: Connection, code: str, licence: uuid.UUID, now: dt.datetime,
) -> Select[tuple[dt.date]]:
    bars = effective_daily_bars(conn, now).c
    return select(bars.trade_date).where(
        bars.code == code, bars.adj_type == "none", bars.source == "mairui",
        bars.source_licence_id == licence, bars.fetched_at <= now, bars.is_suspended.is_(True),
    )


def visible_minutes(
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
    suspended = owned_suspensions(conn, code, licence, now)
    stmt = select(minute_bars).join(
        trading_calendar, trading_calendar.c.date == cast(local, Date),
    ).where(
        cols.code == code,
        cols.source == "mairui",
        cols.source_licence_id == licence,
        cols.fetched_at <= now,
        cols.ts <= now,
        trading_calendar.c.is_open,
        ~suspended.where(
            suspended.selected_columns.trade_date == trading_calendar.c.date,
        ).exists(),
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


def opening_adjustments(
    conn: Connection, code: str, licence: uuid.UUID, now: dt.datetime,
    start: dt.date, end: dt.date, factors: Mapping[dt.date, int | None],
    *, zero_regular_only: bool = False, ignore_zero_opening: bool = False,
) -> dict[dt.date, tuple[Decimal, Decimal] | None]:
    """Use visible minute and daily totals to prove whether the 09:30 row is separate."""
    cols = minute_opening_auctions.c
    ranked = select(
        minute_opening_auctions,
        func.row_number().over(
            partition_by=cols.ts, order_by=cols.revision.desc(),
        ).label("position"),
    ).where(
        cols.code == code, cols.source == "mairui", cols.source_licence_id == licence,
        cols.ts >= _at(start), cols.ts <= _at(end, dt.time.max),
        cols.ts <= now, cols.fetched_at <= now,
    ).subquery()
    rows = conn.execute(select(ranked).where(ranked.c.position == 1)).mappings()
    openings = {
        row["ts"].astimezone(BEIJING).date(): row for row in rows
        if not (zero_regular_only or ignore_zero_opening)
        or (row["volume"], row["amount"]) != (0, 0)
    }
    if not openings:
        return {}

    # All 240 regular rows must have quantity and turnover. Daily values only corroborate.
    minutes = visible_minutes(conn, code, licence, now, start, end, None).subquery().c
    trade_day = cast(minutes.ts.op("AT TIME ZONE")(BEIJING.key), Date)
    regular = select(
        trade_day, func.sum(minutes.volume), func.sum(minutes.amount),
    ).where(
        trade_day.in_(openings), minutes.volume >= 0, minutes.amount >= 0,
        minutes.fetched_at >= minutes.ts,
    ).group_by(trade_day).having(func.count() == GRID_SIZE)
    if zero_regular_only:
        regular = regular.having(func.sum(minutes.volume) == 0, func.sum(minutes.amount) == 0)
    totals = {day: (volume, amount) for day, volume, amount in conn.execute(regular)}

    bars = effective_daily_bars(conn, now).c
    daily = conn.execute(select(bars.trade_date, bars.volume, bars.amount).where(
        bars.code == code, bars.trade_date.in_(openings), bars.adj_type == "none",
        bars.source == "mairui", bars.source_licence_id == licence, bars.fetched_at <= now,
        bars.is_suspended.is_(False), final_daily_bar_clause(bars.trade_date, bars.fetched_at),
    ))
    confirmed = {day: (volume, amount) for day, volume, amount in daily}
    adjustments: dict[dt.date, tuple[Decimal, Decimal] | None] = {}
    for day, opening in openings.items():
        adjustments[day] = None
        factor = factors.get(day)
        raw, amount = opening["volume"], opening["amount"]
        if (
            day not in totals or day not in confirmed or factor is None
            or raw is None or amount is None or opening["fetched_at"] < opening["ts"]
        ):
            continue
        if not raw.is_finite() or not amount.is_finite():
            continue
        if raw > 0 and not all(opening[k].is_finite() for k in ("low", "high")):
            continue
        if raw < 0 or amount < 0 or (raw == 0) != (amount == 0):
            continue
        regular_volume, regular_amount = totals[day]
        auction_factor = (
            share_factor([(opening["low"], opening["high"], raw, amount)]) if raw > 0 else factor
        )
        # A grid with zero volume and turnover does not establish the source unit.
        if auction_factor is None or (
            (regular_volume, regular_amount) != (0, 0) and auction_factor != factor
        ):
            continue
        regular_shares = regular_volume * factor
        auction_shares = raw * auction_factor
        if confirmed[day] == (regular_shares, regular_amount):
            # The visible grid already accounts for the daily total.
            adjustments.pop(day)
        elif confirmed[day] == (regular_shares + auction_shares, regular_amount + amount):
            adjustments[day] = (auction_shares, amount)
    return adjustments


def zero_grid_opening_auction_hint(
    conn: Connection, code: str, day: dt.date, now: dt.datetime, *, licence: uuid.UUID,
) -> str | None:
    # A zero grid is unchanged by either unit factor. An incomplete grid can only prompt review.
    adjustments = opening_adjustments(
        conn, code, licence, now, day, day, {day: 1}, zero_regular_only=True,
    )
    if day not in adjustments:
        return None
    return OPENING_AUCTION_PENDING if adjustments[day] is None else "开盘竞价有成交，做 T 指标待核"
