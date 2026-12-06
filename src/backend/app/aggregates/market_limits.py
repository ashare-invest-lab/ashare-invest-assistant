"""Calculate a close limit count only from visible, sourced stock-day facts."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import Enum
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


class ExcludedLimitDay(Enum):
    NO_TRADING = "no_trading"
    NO_PRICE_LIMIT = "no_price_limit"


@dataclass(frozen=True)
class UnverifiedLimitDay:
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedLimitDay:
    close: Decimal
    reference: Decimal
    upper: Decimal
    lower: Decimal
    effective_from: dt.date
    listing_snapshot: int
    risk_snapshot: int | None
    rule_registered_at: dt.datetime
    board: str
    rate_pct: Decimal


def _limit_prices(reference: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    rate = pct / 100
    upper = (reference * (1 + rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    lower = (reference * (1 - rate)).quantize(TICK, rounding=ROUND_HALF_UP)
    return max(upper, reference + TICK), max(TICK, min(lower, reference - TICK))


def _rule_segment(
    conn: Connection, day: dt.date, as_of: dt.datetime,
) -> tuple[MarketRuleSegment, dt.datetime] | str:
    col = market_rule_versions.c
    row = conn.execute(
        select(col.effective_from, col.rules, col.source_note, col.created_at)
        .where(col.effective_from <= day)
        .order_by(col.effective_from.desc())
        .limit(1)
    ).one_or_none()
    if row is None:
        return "未登记适用于该交易日的限价规则版本"
    if row.created_at > as_of:
        return "适用的限价规则版本登记晚于日报截止"
    if row.source_note != SOURCE or row.created_at < SOURCE_COMMITTED_AT:
        return "已登记规则版本的来源未核实"
    try:
        segment = MarketRuleSegment.model_validate(row.rules)
    except ValidationError:
        return "已登记规则版本的内容未通过校验"
    if segment.effective_from != row.effective_from:
        return "已登记规则版本的生效日不一致"
    return segment, row.created_at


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


def verified_sessions(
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


def _master_issues(
    stock: Mapping[str, object], day: dt.date, as_of: dt.datetime,
) -> tuple[str, ...]:
    stamp = stock.get("master_as_of")
    if not isinstance(stamp, dt.datetime) or stamp.tzinfo is None:
        return ("证券主档缺少可核的观察时点",)
    if stamp > as_of:
        return ("证券主档的观察时点晚于日报截止",)
    if stamp.astimezone(BEIJING).date() > day:
        return ("证券主档的观察日期晚于被核交易日",)
    if stock.get("master_source") != "exchange":
        return ("证券主档缺少交易所来源依据",)
    issues: tuple[str, ...] = ()
    exchange, listed_on = stock.get("exchange"), stock.get("list_date")
    if not isinstance(exchange, str) or not str(stock["code"]).endswith("." + exchange):
        issues += ("证券主档的交易所与证券标识未核实",)
    elif stock.get("board") not in EXCHANGE_BOARDS.get(exchange, set()):
        issues += ("证券主档的交易板别缺少适用限价依据",)
    if (
        not isinstance(listed_on, dt.date) or listed_on > day
        or stock.get("list_date_basis") != "listing"
    ):
        issues += ("证券主档缺少当日适用的上市日期依据",)
    return issues


def _valid_price(value: object) -> Decimal | None:
    if isinstance(value, Decimal) and value.is_finite() and value > 0 and value % TICK == 0:
        return value
    return None


def _risk_flag(
    stock: Mapping[str, object], period: RowMapping | None, source: str | None, day: dt.date,
    as_of: dt.datetime, *, prior_ordinary: bool = False,
) -> object:
    if period is not None and period["snapshot_source"] in (source, "mairui_list"):
        return period["risk_flag"]
    stamp, fields = stock.get("master_as_of"), stock.get("field_sources")
    if (
        period is None
        and isinstance(stamp, dt.datetime)
        and stamp.tzinfo is not None and stamp <= as_of
        and (stamp.astimezone(BEIJING).date() == day or prior_ordinary)
        and isinstance(fields, dict) and fields.get("risk_flag") in (None, "exchange")
        and stock.get("risk_flag") is None
        and stock.get("master_source") == "exchange"
    ):
        # The exchange importer skips a never-warned stock's initial NULL risk period.
        return None
    return "unverified"


def _eligibility_issues(
    rule: tuple[MarketRuleSegment, dt.datetime] | str,
    master: tuple[str, ...],
    state: RowMapping | None,
    source: str | None,
    day: dt.date,
    listed_on: object,
    flag: object,
    missing_ipo_calendar: bool,
) -> Iterator[str]:
    if isinstance(rule, str):
        yield rule
    yield from master
    if state is None or state["snapshot_source"] != source or state["reason"] != "exchange_list":
        yield "截止前未核实当日上市状态期间"
    elif state["listing_status"] != "listed":
        yield "当日上市状态期间未确认为在市"
    elif not master and state["valid_from"] == day and listed_on != day:
        yield "当日上市状态期间的起点缺少首次或重新上市依据"
    if flag == "unverified":
        yield "截止前未核实当日适用的风险警示状态"
    elif flag not in (None, "st", "star_st"):
        yield "当日风险警示状态已确认，缺适用的限价处理依据"
    if missing_ipo_calendar:
        yield "判断新股免限所需的开市日历未核实"


def verified_limit_days(
    conn: Connection,
    stocks: Sequence[Mapping[str, object]],
    bars: Mapping[str, Mapping[str, object]],
    day: dt.date,
    as_of: dt.datetime,
    *,
    licence: UUID,
    explain: bool = False,
    prior_ordinary: frozenset[str] = frozenset(),
    sessions: Callable[
        [Connection, dt.date, dt.datetime, int], tuple[dt.date, ...]
    ] = verified_sessions,
) -> dict[str, VerifiedLimitDay | ExcludedLimitDay | UnverifiedLimitDay]:
    """Classify each supplied final bar, retaining independent failures for the report."""
    facts: dict[str, VerifiedLimitDay | ExcludedLimitDay | UnverifiedLimitDay] = {}
    traded: dict[str, Mapping[str, object]] = {}
    master_gaps: dict[str, tuple[str, ...]] = {}
    for stock in stocks:
        code = str(stock["code"])
        bar = bars.get(code)
        if bar is None:
            continue
        suspended, volume = bar["is_suspended"], bar["volume"]
        if suspended is True or (suspended is False and volume == 0):
            facts[code] = ExcludedLimitDay.NO_TRADING
        elif (
            suspended is False and isinstance(volume, Decimal) and volume.is_finite() and volume > 0
        ):
            gaps = _master_issues(stock, day, as_of)
            if gaps:
                if not explain:
                    continue
                master_gaps[code] = gaps
            traded[code] = stock
        elif explain:
            facts[code] = UnverifiedLimitDay(("停牌标记或成交量不足以确认有效日线",))

    if not traded:
        return facts
    rule = _rule_segment(conn, day, as_of)
    if isinstance(rule, str) and not explain:
        return facts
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
    ipo_days = rule[0].no_limit.registered_ipo_first_days if not isinstance(rule, str) else 0
    recent = sessions(conn, day, as_of, ipo_days) if ipo_days else ()
    for code, stock in traded.items():
        # The history's source is validated against the instrument identity even
        # if its current master cannot establish the board at this cutoff.
        source = EXCHANGE_LIST.get(code.rpartition(".")[2])
        state = listing.get(code)
        listed_on = stock.get("list_date")
        flag = _risk_flag(
            stock, risk.get(code), source, day, as_of, prior_ordinary=code in prior_ordinary,
        )
        blockers = _eligibility_issues(
            rule, master_gaps.get(code, ()), state, source, day, listed_on, flag,
            bool(ipo_days and not recent),
        )
        issues = list(blockers) if explain else None
        if issues is None and next(blockers, None) is not None:
            continue
        if not issues and recent and isinstance(listed_on, dt.date) and listed_on >= recent[-1]:
            facts[code] = ExcludedLimitDay.NO_PRICE_LIMIT
            continue

        bar = bars[code]
        close, reference = _valid_price(bar["close"]), _valid_price(bar["pre_close"])
        if issues is not None:
            if close is None:
                issues.append("正式日线缺少有效的逐分收盘价")
            if reference is None:
                issues.append("正式日线缺少有效的逐分前收")
            if code in ex_rights:
                issues.append("当日有权息事件，限价参考价未核实")
            if issues:
                facts[code] = UnverifiedLimitDay(tuple(issues))
                continue
        if (
            isinstance(rule, str) or state is None or close is None or reference is None
            or code in ex_rights
        ):
            continue

        segment, registered_at = rule
        pct = segment.price_limit_pct
        rates = {"main": pct.main_board, "star": pct.star, "chinext": pct.chinext}
        board = str(stock["board"])
        rate = pct.main_board_st if board == "main" and flag else rates[board]
        upper, lower = _limit_prices(reference, rate)
        if not lower <= close <= upper:
            if explain:
                facts[code] = UnverifiedLimitDay(("正式收盘价超出已核适用限价范围",))
            continue
        risk_period = risk.get(code)
        facts[code] = VerifiedLimitDay(
            close, reference, upper, lower, segment.effective_from, state["snapshot_id"],
            risk_period["snapshot_id"] if risk_period is not None else None,
            registered_at, board, rate,
        )
    return facts


def close_limit_counts(
    conn: Connection,
    stocks: list[Mapping[str, object]],
    bars: dict[str, Mapping[str, object]],
    day: dt.date,
    as_of: dt.datetime,
    *,
    licence: UUID,
) -> CloseLimits:
    facts = verified_limit_days(conn, stocks, bars, day, as_of, licence=licence)
    limited = [fact for fact in facts.values() if isinstance(fact, VerifiedLimitDay)]
    return CloseLimits(
        len(stocks), len(facts),
        sum(f.close == f.upper for f in limited),
        sum(f.close == f.lower for f in limited),
    )
