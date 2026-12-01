"""Owner-scoped unadjusted closing-limit features for the report snapshot."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy import Connection, Date, Row, RowMapping, Table, cast, func, select

from app.config_files import MarketRuleSegment, PriceLimitPct
from app.db.tables.market import (
    ex_rights_events,
    master_snapshots,
    quotes_snapshot,
    securities,
    security_listing_status_history,
    security_risk_flag_history,
    trading_calendar,
)
from app.db.tables.strategy import market_rule_versions
from app.features.horizon_adjust_factors import report_event_heads
from app.marketdata.daily_finality import FINAL_AFTER
from app.replay.baseline import manifest_hash

CENT = Decimal("0.01")
BEIJING = ZoneInfo("Asia/Shanghai")
WINDOW = 20
MIN_VALID = 15
UP = "f.is_limit_up_close"
DOWN = "f.is_limit_down_close"
COUNT = "f.limit_up_count_20d"


def limit_prices(pc: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    rate = pct / 100
    upper = (pc * (1 + rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    lower = (pc * (1 - rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    return max(upper, pc + CENT), max(CENT, min(lower, pc - CENT))


def board_rate(board: str, flag: str | None, pct: PriceLimitPct) -> Decimal:
    return {
        "main": pct.main_board_st if flag in {"st", "star_st"} else pct.main_board,
        "chinext": pct.chinext,
        "star": pct.star,
        "bse": pct.bse,
    }[board]


def _periods(
    conn: Connection, table: Table, codes: list[str], cutoff: dt.datetime
) -> dict[str, list[RowMapping]]:
    c, s = table.c, master_snapshots.c
    rows = conn.execute(
        select(table, s.sha256)
        .join(master_snapshots, c.snapshot_id == s.id)
        .where(
            c.code.in_(codes),
            c.recorded_at <= cutoff,
            s.fetched_at <= cutoff,
            s.parse_status == "ok",
        )
        .order_by(c.code, c.valid_from)
    ).mappings()
    grouped: dict[str, list[RowMapping]] = defaultdict(list)
    for row in rows:
        grouped[row["code"]].append(row)
    return grouped


def _effective(rows: list[RowMapping], day: dt.date) -> RowMapping | None:
    return next(
        (
            r
            for r in rows
            if r["valid_from"] <= day and (r["valid_until"] is None or day < r["valid_until"])
        ),
        None,
    )


def _calendar(conn: Connection, day: dt.date) -> list[dt.date]:
    c = trading_calendar.c
    # Five IPO sessions plus the preceding session for event-reference checks.
    tail = list(
        conn.scalars(
            select(c.date).where(c.date <= day, c.is_open).order_by(c.date.desc()).limit(WINDOW + 6)
        )
    )
    if not tail or tail[0] != day:
        return []
    rows = conn.execute(
        select(c.date, c.is_open).where(c.date.between(tail[-1], day)).order_by(c.date.desc())
    )
    result = []
    cursor = day
    for date, opened in rows:
        if date != cursor:
            break
        if opened:
            result.append(date)
        cursor -= dt.timedelta(days=1)
    return list(reversed(result))


def _reference_issue(
    code: str,
    day: dt.date,
    pc: Decimal,
    previous: Row[Any] | None,
    events: list[RowMapping],
    heads: list[RowMapping],
    basis: dict[str, Any],
) -> str | None:
    # registered_at on the raw table is not a visibility receipt. Use a visible,
    # owner-scoped version and compare any visible raw material to its terms.
    if (
        len(heads) != 1
        or previous is None
        or not previous.close
        or previous.is_suspended is not False
    ):
        return "ex_rights_reference_unverified"
    (head,) = heads
    p = head.payload
    if (
        head.branches != 1
        or head.source != "tdx_gbbq"
        or head.scope == "synthetic"
        or not isinstance(p, dict)
        or p.get("code", code) != code
        or p.get("ex_date") != day.isoformat()
        or not isinstance(p.get("persisted_receipt"), str)
        or not p["persisted_receipt"].strip()
        or not isinstance(p.get("snapshot_sha256"), str)
        or re.fullmatch("[a-f0-9]{64}", p["snapshot_sha256"]) is None
        or p["snapshot_sha256"] != head.source_key
    ):
        return "ex_rights_reference_unverified"
    keys = ("cash_per_share", "bonus_ratio", "rights_ratio", "rights_price")
    try:
        terms = tuple(Decimal(str(p.get(k))) for k in keys)
    except InvalidOperation:
        return "ex_rights_reference_unverified"
    if not all(x.is_finite() for x in terms) or any(
        e["snapshot_sha256"] != head.source_key or tuple(e[k] for k in keys) != terms
        for e in events
    ):
        return "ex_rights_reference_unverified"
    basis["event_version"] = str(head.id)
    cash, bonus, rights, price = terms
    if min(cash, bonus) < 0 or rights or price:
        return "ex_rights_reference_unverified"
    expected = ((previous.close - cash) / (1 + bonus)).quantize(CENT, rounding=ROUND_HALF_UP)
    basis["event_reference"] = str(expected)
    if expected != pc:
        return "ex_rights_reference_conflict"
    return None


def _slot(
    day: dt.date,
    sessions: list[dt.date],
    stock: RowMapping | None,
    row: Row[Any] | None,
    listing: list[RowMapping],
    risk: list[RowMapping],
    rule: MarketRuleSegment | None,
    traded: bool,
    events: list[RowMapping],
    heads: list[RowMapping],
    previous: Row[Any] | None,
    basis: dict[str, Any],
) -> tuple[bool | None, bool | None, str | None]:
    def gap(reason: str) -> tuple[None, None, str]:
        return None, None, reason

    if stock is None or stock["list_date"] is None or stock["list_date_basis"] != "listing":
        return gap("listing_unverified")
    first, board = stock["list_date"], stock["board"]
    basis["master"] = [str(first), board, stock["master_as_of"].isoformat()]
    if (board == "bse") != (stock["exchange"] == "BJ"):
        return gap("board_unverified")
    if day < first:
        return gap("before_listing")
    if row is None:
        return gap("daily_bar_missing")
    basis["daily_bar"] = [
        str(row.close),
        str(row.pre_close),
        str(row.volume),
        row.is_suspended,
        row.fetched_at.isoformat(),
    ]
    if row.is_suspended is True:
        return gap("suspension_conflict" if traded or (row.volume or 0) > 0 else "suspended")
    if (
        row.is_suspended is not False
        or row.volume is None
        or row.volume <= 0
        or any(p is None for p in (row.open, row.high, row.low, row.close))
    ):
        return gap("invalid_daily_bar")
    if rule is None or board not in {"main", "chinext", "star", "bse"}:
        return gap("limit_rule_unverified")
    current, flag = _effective(listing, day), _effective(risk, day)
    if current is None:
        return gap("listing_status_unverified")
    basis["listing_snapshot"] = current["sha256"]
    listed = current["listing_status"]
    if listed == "delisting_period":
        if rule.no_limit.delisting_period_first_day and current["valid_from"] == day:
            return gap("no_limit")
        return gap("delisting_rule_unverified")
    if listed != "listed":
        return gap("listing_status_unverified")
    prior_days = [s for s in sessions if first <= s <= day]
    ipo_days = (
        rule.no_limit.bse_ipo_first_days
        if board == "bse"
        else rule.no_limit.registered_ipo_first_days
    )
    if len(prior_days) <= ipo_days:
        if first not in prior_days:
            return gap("ipo_calendar_unverified")
        return gap("no_limit")
    if day == current["valid_from"] and day != first:
        predecessor = next((r for r in listing if r["valid_until"] == day), None)
        if predecessor is None or predecessor["listing_status"] == "missing_from_list":
            return gap("listing_transition_unverified")
        if predecessor["listing_status"] == "delisted":
            return gap("no_limit")
    if flag is None and board == "main":
        return gap("risk_history_missing")
    risk_flag = flag["risk_flag"] if flag else None
    if flag:
        basis["risk_snapshot"] = flag["sha256"]
    if risk_flag == "delisting":
        return gap("delisting_rule_unverified")
    rate = board_rate(board, risk_flag, rule.price_limit_pct)
    pc, close = row.pre_close, row.close
    if not pc or not pc.is_finite() or pc <= 0 or not close or not close.is_finite() or close <= 0:
        return gap("price_missing")
    if close % CENT or pc % CENT:
        return gap("invalid_price_precision")
    if events or heads:
        issue = _reference_issue(stock["code"], day, pc, previous, events, heads, basis)
        if issue:
            return gap(issue)
    upper, lower = limit_prices(pc, rate)
    basis.update(reference=str(pc), rate=str(rate), upper=str(upper), lower=str(lower))
    return close == upper, close == lower, None


def report_close_limits(
    conn: Connection,
    codes: list[str],
    grouped: dict[str, list[Any]],
    day: dt.date,
    owner: UUID,
    licence: UUID,
    cutoff: dt.datetime,
) -> dict[str, list[dict[str, Any]]]:
    """Build undated receipts. The snapshot writer stamps and reuses their first computation."""
    sessions = _calendar(conn, day)
    if not sessions or not codes:
        return {}
    s = securities.c
    stocks = {
        r["code"]: r
        for r in conn.execute(
            select(securities).where(
                s.code.in_(codes),
                s.type == "stock",
                s.master_as_of <= cutoff,
                s.updated_at <= cutoff,
            )
        ).mappings()
    }
    listing = _periods(conn, security_listing_status_history, codes, cutoff)
    risk = _periods(conn, security_risk_flag_history, codes, cutoff)
    v = market_rule_versions.c
    versions = []
    for r in conn.execute(
        select(v.id, v.rules, v.source_note, v.effective_from)
        .where(v.effective_from <= day, v.created_at <= cutoff)
        .order_by(v.effective_from.desc())
    ):
        rule: MarketRuleSegment | None
        try:
            rule = MarketRuleSegment.model_validate(r.rules)
            if not (r.source_note or "").strip() or rule.effective_from != r.effective_from:
                rule = None
        except ValidationError:
            rule = None
        versions.append((r.effective_from, str(r.id), rule))
    e = ex_rights_events.c
    events: dict[tuple[str, dt.date], list[RowMapping]] = defaultdict(list)
    for event in conn.execute(
        select(ex_rights_events).where(
            e.code.in_(codes),
            e.ex_date.between(sessions[0], day),
            e.registered_at <= cutoff,
        )
    ).mappings():
        events[event["code"], event["ex_date"]].append(event)
    q = quotes_snapshot.c
    suspended = {
        code
        for code in codes
        if any(r.is_suspended for r in grouped[code] if r.trade_date >= sessions[0])
    }
    traded = set()
    if suspended:
        quotes = conn.execute(
            select(q.code, cast(func.timezone("Asia/Shanghai", q.ts), Date))
            .distinct()
            .where(
                q.code.in_(suspended),
                q.source == "mairui",
                q.source_licence_id == licence,
                q.ts >= dt.datetime.combine(sessions[0], dt.time(), BEIJING),
                q.ts <= cutoff,
                q.fetched_at <= cutoff,
                q.volume > 0,
            )
        )
        traded = {(code, date) for code, date in quotes}
    results: dict[str, list[dict[str, Any]]] = {}
    for code in codes:
        bars = {
            r.trade_date: r
            for r in grouped[code]
            if r.source == "mairui"
            and r.source_licence_id == licence
            and r.fetched_at <= cutoff
            and r.fetched_at >= dt.datetime.combine(r.trade_date, FINAL_AFTER, BEIJING)
        }
        if day not in bars:
            continue
        heads: dict[dt.date, list[RowMapping]] = defaultdict(list)
        for head in report_event_heads(conn, owner, licence, code, sessions[0], day, cutoff):
            heads[head.data_date].append(head)
        evidence, valid_count, ups, window_gap = [], 0, 0, None
        for i in range(max(0, len(sessions) - WINDOW), len(sessions)):
            date = sessions[i]
            _, version, selected = next((x for x in versions if x[0] <= date), (date, None, None))
            basis: dict[str, Any] = {"date": date.isoformat(), "rule_id": version}
            up, down, issue = _slot(
                date,
                sessions,
                stocks.get(code),
                bars.get(date),
                listing[code],
                risk[code],
                selected,
                (code, date) in traded,
                events[code, date],
                heads[date],
                bars.get(sessions[i - 1]) if i else None,
                basis,
            )
            if issue:
                basis["null_reason"] = issue
                if issue not in {"before_listing", "no_limit", "suspended"}:
                    window_gap = issue
            else:
                valid_count += 1
                ups += int(up is True)
            evidence.append(basis)
        count_basis: dict[str, Any] = {
            "from": evidence[0]["date"],
            "to": day.isoformat(),
            "valid_days": valid_count,
            "up_days": ups,
            "inputs_sha256": manifest_hash({"sessions": evidence}),
        }
        if window_gap or len(evidence) < WINDOW or valid_count < MIN_VALID:
            count_basis["null_reason"] = window_gap or "insufficient_window_coverage"
        results[code] = [
            {"feature_key": key, "date": day.isoformat(), "value": val, "unit": unit, "basis": ev}
            for key, val, unit, ev in (
                (UP, up, "bool", evidence[-1]),
                (DOWN, down, "bool", evidence[-1]),
                (COUNT, None if "null_reason" in count_basis else ups, "count", count_basis),
            )
        ]
    return results
