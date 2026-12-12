"""Freeze owner-visible closing limit facts when generating the report.

G-DAILYREPORT-108-PLAN §5/§8.2 uses feature_spec §1.2 and F11's 15-of-20
threshold. Prices and exclusions come from the overview's #759 stock-day
proof, not an independent rule table or the aggregate market counts.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Date, Time, cast, func, or_, select

from app.aggregates.market_limits import (
    BEIJING,
    ExcludedLimitDay,
    UnverifiedLimitDay,
    VerifiedLimitDay,
    verified_limit_days,
)
from app.cli.market_rule_seed import SOURCE
from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import minute_bars, quotes_snapshot, securities
from app.marketdata.daily_finality import effective_daily_bars, final_daily_bar_clause
from app.marketdata.opening_auction_read import PRICES, SESSIONS
from app.reports.index_regime import verified_report_sessions
from app.reports.prior_roster import initial_ordinary

COUNT, UP, DOWN = "f.limit_up_count_20d", "f.is_limit_up_close", "f.is_limit_down_close"


class DayStatus(Enum):
    LIMITED = "已核"
    SUSPENDED = "已确认停牌"
    ZERO_VOLUME = "零成交量且缺明确停牌凭证"
    UNLIMITED = "当日无限价"
    BAR_MISSING = "本许可截止前缺已确认的收盘日线"
    CONFLICT = "无成交日线与同日成交证据冲突"
    UNVERIFIED = "当日限价证据未核实"


@dataclass(frozen=True)
class LimitObservation:
    value: int | bool | None
    message: str
    basis: dict[str, Any]
    cutoff: dt.datetime


def _day_observation(
    day: dt.date,
    bar: dict[str, Any] | None,
    fact: VerifiedLimitDay | ExcludedLimitDay | UnverifiedLimitDay | None,
    conflict: bool,
) -> tuple[DayStatus, dict[str, Any]]:
    basis: dict[str, Any] = {"trade_date": str(day)}
    if bar is None:
        return DayStatus.BAR_MISSING, basis
    basis.update(
        bar_fetched_at=bar["fetched_at"].isoformat(),
        source=bar["source"],
        licence_id=str(bar["source_licence_id"]),
        adjustment=bar["adj_type"],
    )
    if fact is ExcludedLimitDay.NO_TRADING:
        if conflict or (bar["is_suspended"] and (bar["volume"] or 0) > 0):
            return DayStatus.CONFLICT, basis
        status = DayStatus.SUSPENDED if bar["is_suspended"] is True else DayStatus.ZERO_VOLUME
        return status, basis
    if fact is ExcludedLimitDay.NO_PRICE_LIMIT:
        return DayStatus.UNLIMITED, basis
    if isinstance(fact, UnverifiedLimitDay):
        basis["missing_reasons"] = fact.reasons
        return DayStatus.UNVERIFIED, basis
    if fact is None:
        return DayStatus.UNVERIFIED, basis
    basis.update(
        close=str(fact.close),
        pre_close=str(fact.reference),
        upper=str(fact.upper),
        lower=str(fact.lower),
        rule_effective_from=str(fact.effective_from),
        rule_registered_at=fact.rule_registered_at.isoformat(),
        board=fact.board,
        rate_pct=str(fact.rate_pct),
        listing_snapshot=fact.listing_snapshot,
        risk_snapshot=fact.risk_snapshot,
        rule_source=SOURCE,
        is_up=fact.close == fact.upper,
        is_down=fact.close == fact.lower,
    )
    return DayStatus.LIMITED, basis


def _intraday_trades(
    conn: Connection,
    codes: set[str],
    licence: UUID,
    start: dt.date,
    cutoff: dt.datetime,
) -> set[tuple[str, dt.date]]:
    """Check contradictory trading independently of the daily suspension being tested."""
    trades: set[tuple[str, dt.date]] = set()
    for table in (quotes_snapshot, minute_bars):
        c = table.c
        minute = table is minute_bars
        local = func.timezone(BEIJING.key, c.ts)
        columns = [c.is_final, *(c[name] for name in PRICES)] if minute else []
        rank = func.row_number().over(
            partition_by=(c.code, c.ts), order_by=(c.revision.desc(), c.row_id.desc())
        )
        stmt = select(
            c.code, cast(local, Date).label("day"), c.volume, rank.label("rank"), *columns
        ).where(
            c.code.in_(codes),
            c.source == "mairui",
            c.source_licence_id == licence,
            c.ts >= dt.datetime.combine(start, dt.time.min, BEIJING),
            c.ts <= cutoff,
            c.fetched_at <= cutoff,
        )
        if minute:
            clock = cast(local, Time)
            stmt = stmt.where(
                func.date_trunc("minute", local) == local,
                or_(*(clock.between(first, last) for first, last in SESSIONS)),
            )
        latest = stmt.subquery().c
        query = (
            select(latest.code, latest.day)
            .distinct()
            .where(
                latest.rank == 1,
                latest.volume > 0,
                latest.volume < float("inf"),
            )
        )
        if minute:
            query = query.where(
                latest.is_final.is_not(None), *(latest[k].is_not(None) for k in PRICES)
            )
        trades.update((code, day) for code, day in conn.execute(query))
    return trades


def read(
    conn: Connection,
    codes: list[str],
    licence: UUID | None,
    day: dt.date,
    cutoff: dt.datetime,
    *,
    roster_root: Path | None = None,
    same_day_cutoff: dt.datetime | None = None,
) -> dict[str, dict[str, LimitObservation]]:
    """Batch all report instruments. Only an evidenced exclusion may be skipped in F11."""
    if not codes or licence is None:
        return {}
    # The current licence (resolved from the owner by the builder) must already
    # have existed at the report cutoff. No ciphertext is read.
    lic = user_data_licence_status.c
    stocks = [
        dict(row)
        for row in conn.execute(
            select(securities).where(
                securities.c.code.in_(codes),
                securities.c.type == "stock",
                select(lic.id).where(lic.id == licence, lic.created_at <= cutoff).exists(),
            )
        ).mappings()
    ]
    if not stocks:
        return {}
    window = verified_report_sessions(conn, day, cutoff, 20)
    dates = window or verified_report_sessions(conn, day, cutoff, 1)
    if not dates:
        missing = LimitObservation(None, "开市日历在截止前未核实", {}, cutoff)
        return {str(s["code"]): dict.fromkeys((COUNT, UP, DOWN), missing) for s in stocks}

    codes = [str(s["code"]) for s in stocks]
    visible = effective_daily_bars(
        conn, cutoff, recovery=(day, same_day_cutoff) if same_day_cutoff else None,
    )
    b = visible.c
    bars: dict[dt.date, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in conn.execute(
        select(visible).where(
            b.code.in_(codes),
            b.trade_date.in_(dates),
            b.adj_type == "none",
            b.source == "mairui",
            b.source_licence_id == licence,
            (
                (b.trade_date == day) & (b.fetched_at <= same_day_cutoff)
                | (b.trade_date < day) & (b.fetched_at <= cutoff)
                if same_day_cutoff is not None else b.fetched_at <= cutoff
            ),
            final_daily_bar_clause(b.trade_date, b.fetched_at),
        )
    ).mappings():
        bars[row["trade_date"]][row["code"]] = dict(row)

    no_trading = {
        code
        for rows in bars.values()
        for code, row in rows.items()
        if row["is_suspended"] or row["volume"] == 0
    }
    conflicts = (
        _intraday_trades(conn, no_trading, licence, dates[-1], cutoff) if no_trading else set()
    )

    prior: dict[str, dict[str, Any]] = {}
    if roster_root is not None and bars[day]:
        pair = window or verified_report_sessions(conn, day, cutoff, 2)
        if pair:
            prior = initial_ordinary(
                conn, roster_root, stocks, set(bars[day]), day, pair[1], cutoff,
            )

    observations: dict[str, list[tuple[DayStatus, dict[str, Any]]]] = defaultdict(list)
    for d in dates:  # newest first
        facts = verified_limit_days(
            conn, stocks, bars[d], d, cutoff, licence=licence,
            explain=True, sessions=verified_report_sessions,
            prior_ordinary=frozenset(prior) if d == day else frozenset(),
        )
        for code in codes:
            fact = facts.get(code)
            status, basis = _day_observation(
                d, bars[d].get(code), fact, (code, d) in conflicts,
            )
            if d == day and code in prior and status in (
                DayStatus.LIMITED, DayStatus.UNLIMITED, DayStatus.UNVERIFIED,
            ):
                basis["prior_roster"] = prior[code]
            observations[code].append((status, basis))

    readings = {}
    for code, days in observations.items():
        state, current = days[0]
        message = "" if state is DayStatus.LIMITED else "；".join(
            current.get("missing_reasons", (state.value,))
        )
        readings[code] = {
            key: LimitObservation(current.get(flag), message, current, cutoff)
            for key, flag in ((UP, "is_up"), (DOWN, "is_down"))
        }
        counted = [proof for state, proof in days if state is DayStatus.LIMITED]
        issues = dict.fromkeys(
            reason
            for state, proof in days
            if state not in (DayStatus.LIMITED, DayStatus.SUSPENDED, DayStatus.UNLIMITED)
            for reason in proof.get("missing_reasons", (state.value,))
        )
        if not window:
            issues["最近20个开市日的日历未核实"] = None
        elif not issues and len(counted) < 15:
            issues["最近20个开市日中有效有限价K线不足15根"] = None
        count_error = "；".join(issues)
        basis = {"window": [dict(proof, status=state.value) for state, proof in days]}
        readings[code][COUNT] = LimitObservation(
            None if count_error else sum(p["is_up"] for p in counted),
            count_error,
            basis,
            cutoff,
        )
    return readings
