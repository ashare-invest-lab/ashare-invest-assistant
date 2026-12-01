"""Use an observed limit row and qualified, unadjusted daily bars."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, and_, select

from app.db.tables.market import daily_bars, security_status_daily, trading_calendar
from app.marketdata.daily_finality import final_daily_bar_clause


@dataclass(frozen=True)
class LimitSession:
    trade_date: dt.date
    valid_k: bool | None
    is_limit_up_close: bool | None
    is_limit_down_close: bool | None


def read_limit_sessions(
    conn: Connection,
    code: str,
    trade_dates: Sequence[dt.date],
    *,
    licence_id: uuid.UUID,
    as_of: dt.datetime,
) -> tuple[LimitSession, ...]:
    """Read available evidence; absent bars and unqualified limits stay unknown."""
    if as_of.utcoffset() is None:
        raise ValueError("limit session cutoff requires a time zone")
    if not trade_dates:
        return ()
    values = security_status_daily.c
    calendar = trading_calendar.c
    bars = daily_bars.c
    rows = conn.execute(
        select(
            calendar.date,
            bars.is_suspended,
            bars.close,
            bars.volume,
            values.limit_up,
            values.limit_down,
        )
        .select_from(
            trading_calendar.outerjoin(
                daily_bars,
                and_(
                    bars.trade_date == calendar.date,
                    bars.code == code,
                    bars.adj_type == "none",
                    bars.source == "mairui",
                    bars.source_licence_id == licence_id,
                    bars.fetched_at <= as_of,
                    final_daily_bar_clause(bars.trade_date, bars.fetched_at),
                ),
            ).outerjoin(
                security_status_daily,
                and_(
                    values.trade_date == calendar.date,
                    values.code == code,
                    values.first_seen_at <= as_of,
                ),
            )
        )
        .where(calendar.date.in_(trade_dates), calendar.is_open)
        .order_by(calendar.date)
    )
    sessions = []
    for row in rows:
        if row.is_suspended is True:
            sessions.append(LimitSession(row.date, False, None, None))
        elif (
            row.is_suspended is not False
            or row.close is None
            or row.close <= 0
            or row.volume is None
            or row.volume <= 0
        ):
            sessions.append(LimitSession(row.date, None, None, None))
        else:
            sessions.append(
                LimitSession(
                    row.date,
                    True,
                    row.close == row.limit_up if row.limit_up is not None else None,
                    row.close == row.limit_down if row.limit_down is not None else None,
                )
            )
    return tuple(sessions)
