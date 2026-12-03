"""Calculate a close limit count only from visible, sourced stock-day facts."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import Connection, RowMapping, Table, and_, or_, select

from app.cli.market_rule_seed import SOURCE, SOURCE_COMMITTED_AT
from app.config_files import MarketRuleSegment
from app.db.tables.market import (
    ex_rights_events,
    master_snapshots,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.strategy import market_rule_versions

TICK = Decimal("0.01")
BEIJING = ZoneInfo("Asia/Shanghai")
EXCHANGE_BOARDS = {"SH": {"main", "star"}, "SZ": {"main", "chinext"}}
EXCHANGE_LIST = {"SH": "sse_list", "SZ": "szse_list"}


@dataclass(frozen=True)
class CloseLimits:
    eligible: int
    verified: int
    up: int
    down: int

    def complete_counts(self) -> tuple[int, int] | None:
        return (self.up, self.down) if self.eligible and self.verified == self.eligible else None


def _limit_prices(reference: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    rate = pct / 100
    upper = (reference * (1 + rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    lower = (reference * (1 - rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    return max(upper, reference + TICK), max(TICK, min(lower, reference - TICK))


def _rule_segment(conn: Connection, day: dt.date, as_of: dt.datetime) -> MarketRuleSegment | None:
    col = market_rule_versions.c
    row = conn.execute(
        select(col.effective_from, col.rules, col.source_note, col.created_at)
        .where(col.effective_from <= day)
        .order_by(col.effective_from.desc())
        .limit(1)
    ).one_or_none()
    if (
        row is None
        or row.source_note != SOURCE
        or not SOURCE_COMMITTED_AT <= row.created_at <= as_of
    ):
        return None
    try:
        segment = MarketRuleSegment.model_validate(row.rules)
    except ValidationError:
        return None
    return segment if segment.effective_from == row.effective_from else None


def _periods(
    conn: Connection, table: Table, codes: list[str], day: dt.date, as_of: dt.datetime
) -> dict[str, RowMapping]:
    col = table.c
    snap = master_snapshots.c
    rows = conn.execute(
        select(table, snap.source.label("snapshot_source"))
        .join(master_snapshots, snap.id == col.snapshot_id)
        .where(
            col.code.in_(codes),
            col.valid_from <= day,
            col.valid_until.is_(None) | (col.valid_until > day),
            col.recorded_at <= as_of,
            snap.trade_date <= day,
            snap.fetched_at <= as_of,
            snap.parse_status == "ok",
        )
    ).mappings()
    return {row["code"]: row for row in rows}


def _recent_sessions(
    conn: Connection, day: dt.date, as_of: dt.datetime, required: int
) -> tuple[dt.date, ...]:
    if not required:
        return ()
    cal = trading_calendar.c
    visible = (
        cal.date <= day,
        cal.first_seen_at <= as_of,
        cal.fetched_at <= as_of,
        cal.source.in_(("mairui", "reference")),
    )
    opens = tuple(conn.scalars(
        select(cal.date).where(*visible, cal.is_open).order_by(cal.date.desc()).limit(required)
    ))
    if len(opens) != required or opens[0] != day:
        return ()
    days = conn.scalars(select(cal.date).where(*visible, cal.date >= opens[-1])).all()
    return opens if len(days) == (day - opens[-1]).days + 1 else ()


def _stock_has_evidence(stock: Mapping[str, object], day: dt.date, as_of: dt.datetime) -> bool:
    exchange = stock.get("exchange")
    listed_on = stock.get("list_date")
    stamp = stock.get("master_as_of")
    return (
        isinstance(exchange, str)
        and stock.get("board") in EXCHANGE_BOARDS.get(exchange, set())
        and str(stock["code"]).endswith("." + exchange)
        and isinstance(listed_on, dt.date)
        and listed_on <= day
        and stock.get("list_date_basis") == "listing"
        and stock.get("master_source") == "exchange"
        and isinstance(stamp, dt.datetime)
        and stamp.tzinfo is not None
        and stamp <= as_of
        and stamp.astimezone(BEIJING).date() <= day
    )


def _valid_price(value: object) -> Decimal | None:
    if isinstance(value, Decimal) and value.is_finite() and value > 0 and value % TICK == 0:
        return value
    return None


def _risk_flag(
    stock: Mapping[str, object], period: RowMapping | None, source: str, day: dt.date
) -> object:
    if period is not None and period["snapshot_source"] in (source, "mairui_list"):
        return period["risk_flag"]
    stamp, fields = stock.get("master_as_of"), stock.get("field_sources")
    if (
        period is None
        and isinstance(stamp, dt.datetime)
        and stamp.astimezone(BEIJING).date() == day
        and isinstance(fields, dict) and fields.get("risk_flag") in (None, "exchange")
        and stock.get("risk_flag") is None
        and stock.get("master_source") == "exchange"
    ):
        # The exchange importer skips a never-warned stock's initial NULL risk period.
        return None
    return "unverified"


def close_limit_counts(
    conn: Connection,
    stocks: list[Mapping[str, object]],
    bars: dict[str, Mapping[str, object]],
    day: dt.date,
    as_of: dt.datetime,
    *,
    licence: UUID,
) -> CloseLimits:
    """Read rule evidence for the same SH/SZ pool and final daily rows as the overview."""
    counts: Counter[str] = Counter()
    traded: dict[str, Mapping[str, object]] = {}
    for stock in stocks:
        code = str(stock["code"])
        bar = bars.get(code)
        if bar is None:
            continue
        suspended, volume = bar["is_suspended"], bar["volume"]
        if suspended is True or (suspended is False and volume == 0):
            counts["verified"] += 1
        elif (
            suspended is False and isinstance(volume, Decimal) and volume.is_finite() and volume > 0
            and _stock_has_evidence(stock, day, as_of)
        ):
            traded[code] = stock

    segment = _rule_segment(conn, day, as_of) if traded else None
    if segment is None:
        return CloseLimits(len(stocks), counts["verified"], 0, 0)

    codes = list(traded)
    listing = _periods(conn, security_listing_status_history, codes, day, as_of)
    risk = _periods(conn, security_risk_flag_history, codes, day, as_of)
    events = ex_rights_events.c
    ex_rights = set(conn.scalars(
        select(events.code).where(
            events.code.in_(codes),
            events.ex_date == day,
            events.registered_at <= as_of,
            or_(
                and_(events.source == "tdx_gbbq", events.source_licence_id.is_(None)),
                and_(
                    events.source == "mairui_jnfh",
                    events.source_licence_id == licence,
                    events.announced_on <= as_of.astimezone(BEIJING).date(),
                ),
            ),
        )
    ))
    ipo_days = segment.no_limit.registered_ipo_first_days
    recent = _recent_sessions(conn, day, as_of, ipo_days)
    pct = segment.price_limit_pct
    rates = {"main": pct.main_board, "star": pct.star, "chinext": pct.chinext}
    for code, stock in traded.items():
        state = listing.get(code)
        source = EXCHANGE_LIST[str(stock["exchange"])]
        flag = _risk_flag(stock, risk.get(code), source, day)
        listed_on = stock.get("list_date")
        if (
            state is None
            or state["snapshot_source"] != source
            or state["reason"] != "exchange_list"
            or state["listing_status"] != "listed"
            or (state["valid_from"] == day and listed_on != day)
            or flag not in (None, "st", "star_st")
            or not isinstance(listed_on, dt.date)
            or (ipo_days and not recent)
        ):
            continue
        if recent and listed_on >= recent[-1]:
            counts["verified"] += 1
            continue

        bar = bars[code]
        close, reference = _valid_price(bar["close"]), _valid_price(bar["pre_close"])
        if close is None or reference is None or code in ex_rights:
            continue
        board = str(stock["board"])
        rate = pct.main_board_st if board == "main" and flag else rates[board]
        upper, lower = _limit_prices(reference, rate)
        if not lower <= close <= upper:
            continue
        counts["verified"] += 1
        counts["up"] += int(close == upper)
        counts["down"] += int(close == lower)

    return CloseLimits(len(stocks), counts["verified"], counts["up"], counts["down"])
