"""Read proven caller-owned mairui bars without scheduling or fetching."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, Row, func, select, text

from app.config import get_settings
from app.config_files import MarketRulesConfig
from app.db.base import MONEY_MAX
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.marketdata import index_bars, weekly
from app.marketdata.bars_read import BarsQuery, IndexBarsPayload, PlaceholderBarsReader
from app.marketdata.daily_finality import (
    effective_daily_bars,
    final_at,
    final_daily_bar_clause,
    is_final_daily_bar,
)
from app.marketdata.daily_snapshot import FINAL_AFTER, active_licence_id, report_bar_cutoff
from app.marketdata.owned_minute_read import read_owned_minutes
from app.reports import adjustment_gaps
from app.reports.adjustments import select_window_qfq_factors, window_qfq_coverage_start
from app.schemas.enums import GapReason

BEIJING = ZoneInfo("Asia/Shanghai")
_S2_REASONS = frozenset({
    "adjust_no_bars",
    "adjust_calendar_incomplete",
    "adjust_board_missing",
    "adjust_licence_unbound",
    "adjust_reader_refused",
    "adjust_proof_missing",
    "adjust_held",
    "adjust_not_run",
})


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _expected_day(conn: Connection, now: dt.datetime) -> dt.date | None:
    local = now.astimezone(BEIJING)
    today = conn.execute(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == local.date())
    ).scalar_one_or_none()
    if today is None:
        return None
    cutoff = local.date()
    if today and local.time() < dt.time(17):
        cutoff -= dt.timedelta(days=1)
    return conn.execute(
        select(trading_calendar.c.date)
        .where(trading_calendar.c.is_open.is_(True), trading_calendar.c.date <= cutoff)
        .order_by(trading_calendar.c.date.desc())
        .limit(1)
    ).scalar_one_or_none()


def _qfq_fallback(content: dict[str, Any], reason: str) -> dict[str, Any]:
    code = reason if reason in _S2_REASONS else "adjust_not_run"
    content["gaps"] = [
        {
            "key": "bars",
            "reason": GapReason.NO_SOURCE.value,
            "message": f"前复权不可用：{code}",
        }
    ]
    return content


def _s2_tables_present(conn: Connection) -> bool:
    return bool(
        conn.scalar(
            select(
                func.to_regclass("app.horizon_input_versions").is_not(None)
                & func.to_regclass("app.pipeline_runs").is_not(None)
                & func.to_regclass("app.watchlist_items").is_not(None)
                & func.to_regclass("app.accounts").is_not(None)
            )
        )
    )


def _has_other_owned_licence_bar(
    conn: Connection,
    owner: uuid.UUID,
    lid: uuid.UUID,
    code: str,
    upper_day: dt.date,
    now: dt.datetime,
) -> bool:
    b, lic = daily_bars.c, user_data_licences.c
    return (
        conn.scalar(
            select(b.trade_date)
            .select_from(daily_bars.join(user_data_licences, lic.id == b.source_licence_id))
            .where(
                lic.user_id == owner,
                b.code == code,
                b.adj_type == "none",
                b.source == "mairui",
                b.source_licence_id != lid,
                b.fetched_at <= now,
                b.trade_date <= upper_day,
            )
            .limit(1)
        )
        is not None
    )


def _has_other_owned_licence_factor(
    conn: Connection,
    owner: uuid.UUID,
    lid: uuid.UUID,
    code: str,
    anchor: dt.date,
    cutoff: dt.datetime,
) -> bool:
    h = horizon_input_versions.c
    return (
        conn.scalar(
            select(h.id)
            .where(
                h.user_id == owner,
                h.code == code,
                h.data_date == anchor,
                h.kind == "adjust_factor",
                h.scope == "per_licence",
                h.source == "derived",
                h.licence_id.is_not(None),
                h.licence_id != lid,
                h.available_at <= cutoff,
            )
            .limit(1)
        )
        is not None
    )


def _classify_qfq_gap(
    conn: Connection, owner: uuid.UUID, code: str, day: dt.date, now: dt.datetime,
) -> str:
    return adjustment_gaps.classify(
        conn,
        owner,
        code,
        day,
        now,
        snapshot=None,
        context=None,
        raw=None,
        factors_found=False,
        in_snapshot=False,
    )


def _factor_gap(
    conn: Connection, owner: uuid.UUID, lid: uuid.UUID, code: str, anchor: dt.date,
    now: dt.datetime, cutoff: dt.datetime,
) -> str:
    reason = _classify_qfq_gap(conn, owner, code, anchor, now)
    if reason == "adjust_not_run" and _has_other_owned_licence_factor(
        conn, owner, lid, code, anchor, cutoff
    ):
        return "adjust_licence_unbound"
    return reason


def _scale_price(value: Decimal, factor: Decimal, base: Decimal) -> str:
    if factor == base:
        return format(value, "f")
    exact = Fraction(value) * Fraction(factor) / Fraction(base)
    den = exact.denominator
    twos = 0
    while den % 2 == 0:
        den //= 2
        twos += 1
    fives = 0
    while den % 5 == 0:
        den //= 5
        fives += 1
    if den == 1:
        places = max(twos, fives)
        scaled = exact.numerator * (5 ** (places - fives)) * (2 ** (places - twos))
        sign = 1 if scaled < 0 else 0
        digits = tuple(int(c) for c in str(abs(scaled)))
        return format(Decimal((sign, digits, -places)), "f")
    return format(Decimal(exact.numerator) / Decimal(exact.denominator), "f")


def _factor_bar(row: Row[Any]) -> dict[str, Any]:
    """Carry both clocks on a replacement so S2 can recheck its decision cutoff."""
    raw = {"trade_date": row.trade_date.isoformat(), "close": format(row.close, "f"),
           "is_final": True}
    first = row._mapping["first_seen_at"]
    if first != row.fetched_at:
        raw.update(first_seen_at=first.isoformat(), final_fetched_at=row.fetched_at.isoformat())
    return raw


def _read_owned_daily_qfq(
    conn: Connection,
    owner: uuid.UUID,
    lid: uuid.UUID,
    code: str,
    query: BarsQuery,
    now: dt.datetime,
    content: dict[str, Any],
) -> dict[str, Any]:
    if code.endswith(".BJ"):
        return _qfq_fallback(content, "adjust_held")
    if not _s2_tables_present(conn):
        return _qfq_fallback(content, "adjust_not_run")
    today_bj = now.astimezone(BEIJING).date()
    upper_day = min(query.end, today_bj) if query.end is not None else today_bj
    daily_bars = effective_daily_bars(conn, now)
    base_where = (
        daily_bars.c.code == code,
        daily_bars.c.adj_type == "none",
        daily_bars.c.source == "mairui",
        daily_bars.c.source_licence_id == lid,
        daily_bars.c.fetched_at <= now,
        daily_bars.c.trade_date <= upper_day,
    )
    anchor: dt.date | None = conn.scalar(
        select(func.max(daily_bars.c.trade_date)).where(*base_where)
    )
    if anchor is None:
        if _has_other_owned_licence_bar(conn, owner, lid, code, upper_day, now):
            return _qfq_fallback(content, "adjust_licence_unbound")
        return _qfq_fallback(content, _classify_qfq_gap(conn, owner, code, upper_day, now))
    page_stmt = select(daily_bars).where(*base_where)
    if query.start is not None:
        page_stmt = page_stmt.where(daily_bars.c.trade_date >= query.start)
    if query.before is not None:
        page_stmt = page_stmt.where(
            daily_bars.c.trade_date < dt.date.fromisoformat(query.before)
        )
    rows = conn.execute(
        page_stmt.order_by(daily_bars.c.trade_date.desc()).limit(query.limit + 1)
    ).all()
    if not rows:
        return _qfq_fallback(content, _classify_qfq_gap(conn, owner, code, anchor, now))
    more = len(rows) > query.limit
    page = list(reversed(rows[: query.limit]))
    first_day = page[0].trade_date
    span_rows = conn.execute(
        select(daily_bars)
        .where(*base_where, daily_bars.c.trade_date >= first_day)
        .order_by(daily_bars.c.trade_date.asc())
    ).all()
    if not span_rows or span_rows[-1].trade_date != anchor:
        return _qfq_fallback(content, "adjust_no_bars")
    raw_bars: list[dict[str, Any]] = []
    for row in span_rows:
        if row.is_suspended is True:
            if row.trade_date == anchor:
                return _qfq_fallback(content, "adjust_no_bars")
            continue
        stamp = row.fetched_at
        if stamp.tzinfo is None:
            raise ValueError("daily bar fetched_at must include timezone")
        if stamp < dt.datetime.combine(row.trade_date, FINAL_AFTER, BEIJING):
            return _qfq_fallback(content, "adjust_no_bars")
        if any(
            row._mapping[field] is None
            for field in ("open", "high", "low", "close", "volume", "amount")
        ):
            return _qfq_fallback(content, "adjust_no_bars")
        raw_bars.append(_factor_bar(row))
    if not any(row.is_suspended is not True for row in page):
        return _qfq_fallback(content, "adjust_no_bars")
    cutoff = report_bar_cutoff(anchor, now)
    factors = select_window_qfq_factors(
        conn,
        owner,
        lid,
        code,
        raw_bars,
        first_day=first_day,
        anchor=anchor,
        cutoff=cutoff,
    )
    if factors is None:
        return _qfq_fallback(content, _factor_gap(conn, owner, lid, code, anchor, now, cutoff))
    base = factors[anchor]
    expected = _expected_day(conn, now)
    items: list[dict[str, Any]] = []
    gaps: list[dict[str, str]] = []
    returned_stamps: list[dt.datetime] = []
    for row in page:
        day_iso = row.trade_date.isoformat()
        if row.is_suspended is True:
            gaps.append(
                {
                    "key": "bars." + day_iso,
                    "reason": GapReason.SUSPENDED.value,
                    "message": "当日停牌",
                }
            )
            continue
        factor = factors[row.trade_date]
        items.append(
            {
                "t": day_iso,
                "open": _scale_price(row.open, factor, base),
                "high": _scale_price(row.high, factor, base),
                "low": _scale_price(row.low, factor, base),
                "close": _scale_price(row.close, factor, base),
                "pre_close": (
                    None
                    if row.pre_close is None
                    else _scale_price(row.pre_close, factor, base)
                ),
                "volume": format(row.volume, "f"),
                "amount": format(row.amount, "f"),
                "avg_price": None,
                "is_final": True,
            }
        )
        returned_stamps.append(row.fetched_at)
    latest = page[-1].trade_date
    content.update(
        adjust="qfq",
        pre_close=None,
        adjust_as_of=anchor.isoformat(),
        next_before=first_day.isoformat() if more else None,
        items=items,
        gaps=gaps,
        data_as_of=min(returned_stamps).astimezone(BEIJING).isoformat(),
        data_status="partial" if gaps else ("fresh" if expected == latest else "stale"),
    )
    return content


def _week_days(start: dt.date) -> tuple[dt.date, ...]:
    return tuple(start + dt.timedelta(days=i) for i in range(7))


def _valid_weekly_day(row: Row[Any]) -> bool:
    if not is_final_daily_bar(row.trade_date, row.fetched_at):
        return False
    if row.is_suspended is True:
        return True
    prices = row.open, row.high, row.low, row.close
    quantities = row.volume, row.amount
    return (
        row.is_suspended is False
        and all(v is not None and v.is_finite() and v > 0 for v in prices)
        and all(v is not None and v.is_finite() and v >= 0 for v in quantities)
        and (row.pre_close is None or row.pre_close.is_finite())
    )


def _weekly_response(
    content: dict[str, Any], page: list[dt.date], weeks: dict[dt.date, dt.date],
    rows: dict[dt.date, Row[Any]], calendar: dict[dt.date, bool], factors: dict[dt.date, Decimal],
    *, now: dt.datetime, upper: dt.date, anchor: dt.date, has_more: bool, clipped: bool,
) -> dict[str, Any]:
    base = factors[anchor]
    daily: list[weekly.DailyBar] = []
    for day, row in rows.items():
        if day not in factors:
            continue  # Validated suspension placeholders have no price or factor.
        o, h, lo, c, pc = (
            None if price is None else Decimal(_scale_price(price, factors[day], base))
            for price in (row.open, row.high, row.low, row.close, row.pre_close)
        )
        daily.append(weekly.DailyBar(day, o, h, lo, c, pc, row.volume, row.amount))

    open_days = {day for day, opened in calendar.items() if opened}
    # The DB's fixed-scale quantity columns need at most one extra digit for a week.
    # Keep enough precision for their sums without changing _scale_price's daily rule.
    with localcontext() as context:
        context.prec = max(context.prec, len(MONEY_MAX.as_tuple().digits) + 1)
        aggregates = weekly.aggregate_weekly(daily, trading_days=open_days, now=now)
    selected = [bar for bar in aggregates if bar.week_start in page]
    gaps: list[dict[str, str]] = []
    if clipped:
        gaps.append({
            "key": "bars.coverage",
            "reason": GapReason.NO_SOURCE.value,
            "message": "已发布前复权因子仅覆盖所示完整周线范围",
        })
    display_end = upper if page[-1] == max(weeks) else _week_days(page[-1])[-1]
    gaps.extend(
        {"key": f"bars.{day}", "reason": GapReason.SUSPENDED.value, "message": "当日停牌"}
        for day, row in rows.items()
        if row.is_suspended is True and page[0] <= day <= display_end
    )
    items: list[dict[str, Any]] = []
    for bar in selected:
        days = _week_days(bar.week_start)
        last_open = max((day for day in days if day in open_days), default=None)
        # The pure aggregator only knows stored trade rows and 15:00. This read also
        # requires a complete calendar and S2 evidence for the final session, even on suspension.
        final = (
            all(day in calendar for day in days)
            and last_open is not None and last_open <= upper and last_open in rows
            and final_at(last_open) <= now
        )
        items.append({
            "t": bar.t.isoformat(),
            **{
                field: None if (value := getattr(bar, field)) is None else format(value, "f")
                for field in ("open", "high", "low", "close", "pre_close", "volume", "amount")
            },
            "avg_price": None,
            "is_final": final,
        })
    stamps = [
        row.fetched_at for day, row in rows.items()
        if day in factors and weekly.week_start(day) in page
    ]
    content.update(
        adjust_as_of=anchor.isoformat(), next_before=items[0]["t"] if has_more else None,
        items=items, gaps=gaps, data_as_of=min(stamps).astimezone(BEIJING).isoformat(),
        data_status=(
            "partial" if gaps or any(not item["is_final"] for item in items)
            else "fresh" if selected[-1].t == anchor else "stale"
        ),
    )
    return content


def _read_owned_weekly_qfq(
    conn: Connection, owner: uuid.UUID, lid: uuid.UUID, code: str, query: BarsQuery,
    now: dt.datetime, content: dict[str, Any],
) -> dict[str, Any]:
    if not _s2_tables_present(conn):
        return _qfq_fallback(content, "adjust_not_run")
    today = now.astimezone(BEIJING).date()
    upper = min(query.end, today) if query.end is not None else today
    daily_bars = effective_daily_bars(conn, now)
    b, cal = daily_bars.c, trading_calendar.c
    owned = (
        b.code == code, b.adj_type == "none", b.source == "mairui", b.source_licence_id == lid,
        b.trade_date <= upper, b.fetched_at <= now,
    )
    traded = select(b.trade_date).where(
        *owned, b.is_suspended.is_(False), final_daily_bar_clause(b.trade_date, b.fetched_at),
    )
    anchor = conn.scalar(traded.order_by(b.trade_date.desc()).limit(1))
    if anchor is None:
        if _has_other_owned_licence_bar(conn, owner, lid, code, upper, now):
            return _qfq_fallback(content, "adjust_licence_unbound")
        return _qfq_fallback(content, _classify_qfq_gap(conn, owner, code, upper, now))
    cutoff = report_bar_cutoff(anchor, now)
    floor = window_qfq_coverage_start(conn, owner, lid, code, anchor, cutoff)
    if floor is None:
        return _qfq_fallback(content, _factor_gap(conn, owner, lid, code, anchor, now, cutoff))
    listed = conn.scalar(select(securities.c.list_date).where(securities.c.code == code))
    start = max(floor, listed) if listed is not None else floor
    left_week = weekly.week_start(start)
    right_week_end = _week_days(weekly.week_start(upper))[-1]
    calendar = {
        row.date: row.is_open for row in conn.execute(
            select(cal.date, cal.is_open).where(cal.date.between(left_week, right_week_end))
        )
    }
    # A midweek coverage floor may cut valid trading days out of that first candle.
    left_known = all(
        calendar.get(day) is False or (listed is not None and day < listed)
        for day in _week_days(left_week) if day < start
    )
    first_day = start if left_known else left_week + dt.timedelta(days=7)
    weeks: dict[dt.date, dt.date] = {}
    for day in conn.scalars(traded.where(b.trade_date >= first_day).order_by(b.trade_date)):
        if calendar.get(day) is True:
            weeks[weekly.week_start(day)] = day
    before = dt.date.fromisoformat(query.before) if query.before is not None else None
    eligible = [
        week for week, t in weeks.items() if (query.start is None or t >= query.start)
        and (before is None or t < before)
    ]
    page = eligible[-query.limit:]
    if not page:
        if not calendar.get(anchor):
            return _qfq_fallback(content, "adjust_calendar_incomplete")
        return _qfq_fallback(content, "adjust_no_bars")
    # Prove one predecessor, even on a range request: its close is the page's pre_close.
    earlier = [week for week in weeks if week < page[0]]
    proof_start = max(first_day, earlier[-1]) if earlier else first_day
    days = [proof_start + dt.timedelta(days=i) for i in range((upper - proof_start).days + 1)]
    if any(day not in calendar for day in days) or not calendar.get(anchor):
        return _qfq_fallback(content, "adjust_calendar_incomplete")
    due = {day for day in days if calendar[day] and final_at(day) <= now}
    rows = {
        row.trade_date: row for row in conn.execute(
            select(daily_bars).where(*owned, b.trade_date.in_(due)).order_by(b.trade_date)
        )
    }
    if rows.keys() != due or any(not _valid_weekly_day(row) for row in rows.values()):
        return _qfq_fallback(content, "adjust_no_bars")
    raw = [
        _factor_bar(row) for row in rows.values() if row.is_suspended is False
    ]
    factors = select_window_qfq_factors(
        conn, owner, lid, code, raw, first_day=proof_start, anchor=anchor, cutoff=cutoff,
    )
    if factors is None:
        return _qfq_fallback(content, _factor_gap(conn, owner, lid, code, anchor, now, cutoff))
    has_range = query.start is not None or query.end is not None
    clipped = (
        len(page) < query.limit
        and (not left_known or listed is None or listed < floor)
        and (query.start is None or query.start < first_day)
    )
    return _weekly_response(
        content, page, weeks, rows, calendar, factors, now=now, upper=upper, anchor=anchor,
        has_more=not has_range and bool(earlier), clipped=clipped,
    )


def _is_index(conn: Connection, code: str) -> bool:
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return False
    # Older deployments and the minimal owned-read schema may lack securities.type.
    has_type = conn.scalar(text(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'market' AND table_name = 'securities' AND column_name = 'type')"
    ))
    if has_type is not True:
        return False
    return conn.scalar(
        select(securities.c.type == "index").where(securities.c.code == code)
    ) is True


class OwnedDailyBarsReader(PlaceholderBarsReader):
    def __init__(self, engine: Engine, *, market_rules: MarketRulesConfig | None = None) -> None:
        super().__init__(engine)
        self.market_rules = market_rules

    def read(self, owner: uuid.UUID, code: str, query: BarsQuery) -> dict[str, Any]:
        content = super().read(owner, code, query)
        if query.freq == "w" and query.adjust == "qfq":
            now = _now()
            with self.engine.connect() as conn:
                if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
                    return content
                conn.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
                if _is_index(conn, code):
                    return content
                if code.endswith(".BJ"):
                    return _qfq_fallback(content, "adjust_held")
                lid = active_licence_id(conn, owner, now)
                if lid is None:
                    return _qfq_fallback(content, "adjust_licence_unbound")
                return _read_owned_weekly_qfq(conn, owner, lid, code, query, now, content)
        minute = query.freq == "1m"
        qfq = query.freq == "d" and query.adjust == "qfq"
        if not (minute and query.adjust == "none") and not (
            query.freq == "d" and query.adjust in {"none", "qfq"}
        ):
            return content
        now = _now()
        with self.engine.connect() as conn:
            if minute or qfq:
                conn.execution_options(isolation_level="REPEATABLE READ")
            lid = active_licence_id(conn, owner, now)
            if lid is None:
                if qfq:
                    return _qfq_fallback(content, "adjust_licence_unbound")
                content["gaps"] = [
                    {
                        "key": f"bars.{code}.1m" if minute else "bars",
                        "reason": "data_licence_unavailable",
                        "message": "本人数据证书不可用",
                    }
                ]
                return content
            if minute:
                rules = self.market_rules or get_settings().business.market_rules
                return read_owned_minutes(conn, code, lid, query, now, rules, content)
            is_index = _is_index(conn, code)
            if qfq:
                if is_index:
                    return _qfq_fallback(content, "adjust_held")
                return _read_owned_daily_qfq(conn, owner, lid, code, query, now, content)
            daily_bars = effective_daily_bars(conn, now)
            stmt = select(daily_bars).where(
                daily_bars.c.code == code,
                daily_bars.c.adj_type == "none",
                daily_bars.c.source == (index_bars.SOURCE if is_index else "mairui"),
                daily_bars.c.source_licence_id == lid,
                daily_bars.c.fetched_at <= now,
                daily_bars.c.trade_date <= now.astimezone(BEIJING).date(),
            )
            if is_index:
                index_final = (daily_bars.c.trade_date + index_bars.FINAL_AFTER).self_group()
                stmt = stmt.where(
                    daily_bars.c.fetched_at >= index_final.op("AT TIME ZONE")(BEIJING.key)
                )
            if query.start is not None:
                stmt = stmt.where(daily_bars.c.trade_date >= query.start)
            if query.end is not None:
                stmt = stmt.where(daily_bars.c.trade_date <= query.end)
            if query.before is not None:
                stmt = stmt.where(daily_bars.c.trade_date < dt.date.fromisoformat(query.before))
            rows = conn.execute(
                stmt.order_by(daily_bars.c.trade_date.desc()).limit(query.limit + 1)
            ).all()
            if not rows:
                return content
            more = len(rows) > query.limit
            page = list(reversed(rows[: query.limit]))
            content["next_before"] = page[0].trade_date.isoformat() if more else None
            expected = _expected_day(conn, now)
        items, gaps = [], []
        returned_stamps: list[dt.datetime] = []
        for row in page:
            day = row.trade_date.isoformat()
            if row.is_suspended is True:
                gaps.append(
                    {
                        "key": "bars." + day,
                        "reason": GapReason.SUSPENDED.value,
                        "message": "当日停牌",
                    }
                )
                continue
            prices = (row.open, row.high, row.low, row.close)
            complete_prices = all(
                price is not None and (not is_index or (price.is_finite() and price > 0))
                for price in prices
            )
            missing_fields = [
                field for field in ("volume", "amount") if row._mapping[field] is None
            ]
            price_only_allowed = is_index or row.code.endswith(".BJ")
            if not complete_prices or (missing_fields and not price_only_allowed):
                gaps.append(
                    {
                        "key": "bars." + day,
                        "reason": GapReason.NO_SOURCE.value,
                        "message": "日线缓存字段不完整",
                    }
                )
                continue
            for field in missing_fields:
                gaps.append({
                    "key": f"bars.{day}.{field}",
                    "reason": GapReason.NO_SOURCE.value,
                    "message": f"{field}未核",
                })
            stamp = row.fetched_at
            if stamp.tzinfo is None:
                raise ValueError("daily bar fetched_at must include timezone")
            items.append(
                {
                    "t": day,
                    **{
                        key: None if getattr(row, key) is None else format(getattr(row, key), "f")
                        for key in ("open", "high", "low", "close", "volume", "amount")
                    },
                    "pre_close": None if row.pre_close is None else format(row.pre_close, "f"),
                    "avg_price": None,
                    "is_final": is_index or stamp >= dt.datetime.combine(
                        row.trade_date, FINAL_AFTER, BEIJING,
                    ),
                }
            )
            returned_stamps.append(stamp)
        if not items:
            content["gaps"] = gaps
            return content
        latest = page[-1].trade_date
        content.update(
            items=items,
            gaps=gaps,
            data_as_of=min(returned_stamps).astimezone(BEIJING).isoformat(),
            data_status="partial" if gaps else ("fresh" if expected == latest else "stale"),
        )
        return IndexBarsPayload(content) if is_index else content
