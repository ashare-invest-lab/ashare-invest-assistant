"""Compute session flags from qualified, unadjusted daily bars and reviewed rules."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Connection, and_, select

from app.db.tables.market import daily_bars, trading_calendar
from app.marketdata.daily_finality import final_daily_bar_clause


@dataclass(frozen=True)
class LimitSession:
    trade_date: dt.date
    valid_k: bool | None
    is_limit_up_close: bool | None
    is_limit_down_close: bool | None


def pc_limits(
    pre_close: Decimal | None,
    ratio: Decimal | None,
    *,
    cross_check: Decimal | None = None,
) -> tuple[Decimal | None, Decimal | None]:
    """F35/F36 arithmetic after the caller resolves the applicable daily rule.

    Supply a fraction, or None when the rule is missing, uncertain or has no
    limits. A verified jnfh reference can veto pc but cannot supply it.
    """
    if (pre_close is None or not pre_close.is_finite() or pre_close <= 0
            or ratio is None or not ratio.is_finite() or not 0 < ratio < 1):
        return None, None
    cent = Decimal("0.01")
    reference = pre_close.quantize(cent, rounding=ROUND_HALF_UP)
    if reference <= 0:
        return None, None
    if cross_check is not None and (
        not cross_check.is_finite() or cross_check <= 0
        or cross_check.quantize(cent, rounding=ROUND_HALF_UP) != reference
    ):
        return None, None
    up = (pre_close * (1 + ratio)).quantize(cent, rounding=ROUND_HALF_UP)
    down = (pre_close * (1 - ratio)).quantize(cent, rounding=ROUND_HALF_UP)
    return max(reference + cent, up), max(cent, min(reference - cent, down))


def read_limit_sessions(
    conn: Connection,
    code: str,
    trade_dates: Sequence[dt.date],
    *,
    licence_id: uuid.UUID,
    as_of: dt.datetime,
    daily_ratios: Mapping[dt.date, Decimal | None],
    reference_checks: Mapping[dt.date, Decimal] | None = None,
) -> tuple[LimitSession, ...]:
    """Use final owned bars; missing rules or pc leave the close flags unknown."""
    if as_of.utcoffset() is None:
        raise ValueError("limit session cutoff requires a time zone")
    if not trade_dates:
        return ()
    calendar = trading_calendar.c
    bars = daily_bars.c
    rows = conn.execute(
        select(
            calendar.date,
            bars.is_suspended,
            bars.close,
            bars.volume,
            bars.pre_close,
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
            upper, lower = pc_limits(
                row.pre_close, daily_ratios.get(row.date),
                cross_check=reference_checks.get(row.date) if reference_checks else None,
            )
            sessions.append(LimitSession(
                row.date,
                True,
                row.close == upper if upper is not None else None,
                row.close == lower if lower is not None else None,
            ))
    return tuple(sessions)
