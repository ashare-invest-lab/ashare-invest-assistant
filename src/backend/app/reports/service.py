"""Owned, immutable partial daily reports. Never invent missing evaluation outputs."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, func, insert, or_, select, text, update

from app.aggregates import market_overview, pnl_day
from app.aggregates.service import select_account
from app.api.v1.portfolio import _account, _ledger_as_of, previous_open_day
from app.common.errors import AppError, ErrorCode
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import daily_report_items, daily_reports, pipeline_runs, suggestions
from app.db.tables.research import watchlist_items
from app.db.tables.signals import non_executable_reasons, plan_drafts
from app.db.tables.strategy import strategy_instances
from app.marketdata.daily_finality import final_daily_bar_clause
from app.reports import close_limits, index_regime, market_regime
from app.reports.comparison import apply as apply_comparison
from app.reports.models import Account, ArchivedReport
from app.schemas.enums import GapReason
from app.suggestions.service import summary

COMPLETE = ("ready", "partial")
DAILY_BAR_ISSUE_PREFIXES = ("daily_bars_missing:", "daily_bars_after_asof:")
DAILY_BAR_GAP_PREFIXES = tuple("pipeline." + prefix for prefix in DAILY_BAR_ISSUE_PREFIXES)
LEGACY_STRATEGY_GAP_MESSAGE = "策略装配缺口；未填造置信度、止损或正式卡批准。"
_DAILY_BAR_GAP_PREFIX_MESSAGES: tuple[tuple[str, str], ...] = (
    ("daily_bars_missing:", "截止前缺少当日已确认收盘日线。"),
    ("daily_bars_after_asof:", "当日收盘日线晚于截止时间到达，未纳入本期分析。"),
    ("daily_bars_not_final:", "截止前当日日线尚未确认为收盘终值，未纳入本期分析。"),
)
_DAILY_BAR_NOT_READY_ISSUE = "daily_bars_not_ready"
_DAILY_BAR_NOT_READY_MESSAGE = "截止前本人当日收盘日线尚未就绪。"


def pipeline_gap_message(issue: str) -> str:
    """Return daily-bar copy for daily-bar issues and keep strategy copy for others."""
    for prefix, message in _DAILY_BAR_GAP_PREFIX_MESSAGES:
        if issue.startswith(prefix):
            return message
    if issue == _DAILY_BAR_NOT_READY_ISSUE:
        return _DAILY_BAR_NOT_READY_MESSAGE
    return LEGACY_STRATEGY_GAP_MESSAGE


def canonical(value: Any) -> str:  # noqa: ANN401
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def covered(conn: Connection, date: dt.date) -> bool:
    opened = conn.execute(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == date)
    ).scalar_one_or_none()
    if opened is None:
        raise AppError(ErrorCode.MAINTENANCE, details={"issue": "CALENDAR_NOT_COVERED"})
    return bool(opened)


def latest(conn: Connection, user_id: uuid.UUID, date: dt.date) -> Any:  # noqa: ANN401
    return conn.execute(
        select(daily_reports)
        .where(
            daily_reports.c.user_id == user_id,
            daily_reports.c.trade_date == date,
            daily_reports.c.status.in_(COMPLETE),
        )
        .order_by(daily_reports.c.revision.desc())
        .limit(1)
    ).first()


def _gap(key: str, message: str) -> dict[str, str]:
    return {"key": key, "reason": "no_source", "message": message}


def _market_gaps(
    conn: Connection,
    user_id: uuid.UUID,
    now: dt.datetime,
    *,
    regime_gap: str | None = None,
) -> list[dict[str, str]]:
    from app.marketdata.daily_snapshot import active_licence_id

    snapshot_gap = "独立市场快照未接入（T-A209 §3.2）"
    if active_licence_id(conn, user_id, now) is None:
        breadth = "市场宽度：本人数据证书不可用"
    else:
        breadth = f"市场宽度：{snapshot_gap}，全市场日K按 daily-bars-source §9.6 不进日报，不计算"
    result = [_gap("market.breadth", breadth)]
    if regime_gap is not None:
        result.append(_gap("market.regime", regime_gap))
    result.append(_gap("market.turnover_total", f"成交额合计：{snapshot_gap}"))
    return result


def _fill_close(
    conn: Connection,
    user_id: uuid.UUID,
    date: dt.date,
    now: dt.datetime,
    stocks: list[dict[str, Any]],
    *, post_close_bar_recovery: bool = False,
) -> list[dt.datetime]:
    # daily_snapshot imports covered from this module.
    from app.marketdata.daily_snapshot import (
        BEIJING,
        FINAL_AFTER,
        active_licence_id,
        same_day_bar_cutoff,
    )

    current_stocks = [stock for stock in stocks if stock.get("change_from_previous") != "removed"]
    if not current_stocks:
        return []
    licence_id = active_licence_id(conn, user_id, now)
    if licence_id is None:
        return []

    codes = sorted({stock["security_code"] for stock in current_stocks})
    bar_columns = daily_bars.c
    rows = conn.execute(
        select(
            bar_columns.code,
            bar_columns.close,
            bar_columns.pre_close,
            bar_columns.amount,
            bar_columns.trade_date,
        )
        .where(
            bar_columns.code.in_(codes),
            bar_columns.adj_type == "none",
            bar_columns.trade_date == date,
            bar_columns.source == "mairui",
            bar_columns.source_licence_id == licence_id,
            bar_columns.fetched_at <= same_day_bar_cutoff(
                date, now, post_close_bar_recovery=post_close_bar_recovery,
            ),
            bar_columns.fetched_at >= dt.datetime.combine(date, FINAL_AFTER, BEIJING),
            bar_columns.is_suspended.is_(False),
            bar_columns.close > 0,
        )
        .order_by(bar_columns.fetched_at.asc())
    )
    # Rows arrive oldest first, so a later fetch replaces any duplicate code.
    bars = {row.code: row for row in rows}
    for stock in current_stocks:
        bar = bars.get(stock["security_code"])
        if bar is None:
            continue
        close: Decimal = bar.close
        pre_close: Decimal | None = bar.pre_close
        stock["close"] = format(close, "f")
        stock["change_pct"] = (
            market_overview._change_pct_text((close - pre_close) / pre_close * 100)
            if pre_close is not None and pre_close > 0
            else None
        )
        stock["amount"] = format(bar.amount, "f") if bar.amount is not None else None
        stock["close_trade_date"] = bar.trade_date.isoformat()
        if stock["data_status"] == "unavailable":
            stock["data_status"] = "partial"
    # Like account valuation, attribute these prices to the trading day's
    # Beijing close and include that timestamp only once it is visible.
    close_at = dt.datetime.combine(date, dt.time(15), BEIJING)
    return [close_at] if bars and close_at <= now else []


def build(
    conn: Connection, user_id: uuid.UUID, date: dt.date, now: dt.datetime, *,
    roster_root: Path | None = None,
    post_close_bar_recovery: bool = False,
) -> uuid.UUID:
    # Same owner lock as candidates/suggestions: no torn report vs concurrent archive.
    conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:owner,74))"), {"owner": str(user_id)}
    )
    identifier = select_account(conn, user_id, None)
    account = _account(conn, identifier, date) if identifier else None
    account_ledger_at = _ledger_as_of(conn, [identifier]) if identifier else None
    if account is not None and (
        (account.price_at is not None and account.price_at > now)
        or (account_ledger_at is not None and account_ledger_at > now)
    ):
        # Current projections cannot reconstruct an older account view. Refuse
        # the whole account instead of leaking future quantities/cash into stocks.
        account = None
    positions = account.positions if account else {}
    watches = set(
        conn.execute(
            select(watchlist_items.c.security_code).where(
                watchlist_items.c.user_id == user_id, watchlist_items.c.removed_at.is_(None)
            )
        ).scalars()
    )

    def ordering(code: str) -> tuple[int, bool, Decimal, str]:
        position = positions.get(code)
        price = position.price if position else None
        return (
            0 if position else 1,
            price is None if position else False,
            -(position.qty * price) if position is not None and price is not None else Decimal(0),
            code,
        )

    codes = sorted(set(positions) | watches, key=ordering)
    master = {
        row.code: row
        for row in conn.execute(select(securities).where(securities.c.code.in_(codes)))
    }
    from app.marketdata.daily_snapshot import (
        active_licence_id,
        report_bar_cutoff,
        same_day_bar_cutoff,
        visible_final_bar_times,
    )

    cutoff = report_bar_cutoff(date, now)
    bar_cutoff = same_day_bar_cutoff(date, now, post_close_bar_recovery=post_close_bar_recovery)
    gaps: list[dict[str, str]] = []
    # Both shared and per-user runs record their results under stats.users.
    owner_result = pipeline_runs.c.stats["users"][str(user_id)]
    own_analysis = conn.execute(
        select(owner_result)
        .where(
            pipeline_runs.c.kind == "daily_batch",
            pipeline_runs.c.run_date == date,
            pipeline_runs.c.step == "tb76.daily_analysis",
            pipeline_runs.c.status.in_(["partial", "ok"]),
            pipeline_runs.c.finished_at <= now,
            func.jsonb_typeof(owner_result) == "object",
        )
        .order_by(pipeline_runs.c.finished_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if own_analysis is None:
        gaps.append(_gap("pipeline.analysis", "盘后策略装配尚无本人完成记录。"))
    else:
        issues = own_analysis.get("issues", [])
        if post_close_bar_recovery:
            repaired = visible_final_bar_times(
                conn, user_id, date,
                {
                    issue.partition(":")[2] for issue in issues
                    if issue.startswith(DAILY_BAR_ISSUE_PREFIXES)
                },
                now, post_close_bar_recovery=True,
            )
            cleared = {prefix + code for code in repaired for prefix in DAILY_BAR_ISSUE_PREFIXES}
            issues = [issue for issue in issues if issue not in cleared]
        gaps.extend(
            _gap("pipeline." + issue, pipeline_gap_message(issue))
            for issue in issues
        )
    report_account = None
    used_times: list[dt.datetime] = []
    if identifier is not None and account and (positions or account.cash is not None):
        # Same daily-close > broker-reference > cost valuation as /portfolio,
        # bounded by the immutable report's actual knowledge time.
        licence_id = active_licence_id(conn, user_id, now) if positions else None
        values: list[Decimal] = []
        pnl_positions: list[tuple[Decimal, dt.datetime | None]] = []
        account_times: list[dt.datetime] = []
        from app.reports.report_pnl_evidence import cash_endpoint, inputs_visible, intraday_receipt

        computable = True
        used_cost_estimate = False
        price: Decimal | None
        price_at: dt.datetime | None
        bars = daily_bars.c
        visible_bar = bars.fetched_at <= now
        if post_close_bar_recovery:
            visible_bar = (
                ((bars.trade_date == date) & (bars.fetched_at <= bar_cutoff))
                | ((bars.trade_date < date) & (bars.fetched_at <= cutoff))
            )
        for code, position in positions.items():
            bar = (
                conn.execute(
                    select(
                        daily_bars.c.trade_date,
                        daily_bars.c.close,
                        daily_bars.c.is_suspended,
                        daily_bars.c.open,
                        daily_bars.c.high,
                        daily_bars.c.low,
                        daily_bars.c.fetched_at,
                    )
                    .where(
                        daily_bars.c.code == code,
                        daily_bars.c.adj_type == "none",
                        daily_bars.c.trade_date <= date,
                        visible_bar,
                        final_daily_bar_clause(daily_bars.c.trade_date, daily_bars.c.fetched_at),
                        daily_bars.c.source == "mairui",
                        daily_bars.c.source_licence_id == licence_id,
                        daily_bars.c.close > 0,
                    )
                    .order_by(daily_bars.c.trade_date.desc(), daily_bars.c.fetched_at.desc())
                    .limit(1)
                ).first()
                if code in master and licence_id is not None
                else None
            )
            close_at = (
                dt.datetime.combine(bar.trade_date, dt.time(15), dt.timezone(dt.timedelta(hours=8)))
                if bar
                else None
            )
            is_final_close = False
            if bar and close_at is not None and close_at <= now:
                price, price_at = Decimal(bar.close), close_at
                is_final_close = (
                    bar.trade_date == date
                    and bar.is_suspended is False
                    and all(v is not None for v in (bar.open, bar.high, bar.low))
                    and Decimal(bar.close).is_finite()
                    and bar.fetched_at <= bar_cutoff
                )
            else:
                price, price_at = position.price, position.price_at
            if price_at is not None and price_at > now:
                price = None
            if price is not None and code in master:
                position_value = position.qty * price
                values.append(position_value)
                if is_final_close:
                    pnl_positions.append((position_value, price_at))
                if price_at is not None:
                    account_times.append(price_at)
            elif position.cost_known:
                used_cost_estimate = True
                values.append(position.cost_total)
                gaps.append(
                    _gap("account." + code + ".price", "缺现价，按已知成本估值（非实时市值）。")
                )
            else:
                computable = False
        ledger_at = account_ledger_at
        if ledger_at is not None and ledger_at > now:
            computable = False
        if account.price_at is not None and account.price_at > now:
            computable = False
        cash_at, mixed = (
            cash_endpoint(conn, user_id, identifier, date, now)
            if account.cash is not None
            else (None, False)
        )
        cash = account.cash
        if mixed and computable and len(pnl_positions) == len(positions):
            receipt = intraday_receipt(
                conn,
                user_id,
                identifier,
                date,
                now,
                positions,
                licence_id if positions else active_licence_id(conn, user_id, now),
                bar_cutoff,
            )
            if receipt is not None:
                cash, cash_at = receipt
                mixed = False
        if mixed:
            gaps.append(_gap("account.pnl_day", "快照与后续已知持仓或现金记录时序不一致。"))
        elif computable and (account.cash is None or cash_at is None):
            report_account = dict.fromkeys(Account.model_fields)
            msg = (
                "缺少当前现金余额。"
                if account.cash is None
                else "成交、持仓与现金余额的业务时点无法核对。"
            )
            gaps.extend(
                {"key": k, "reason": "user_input_missing", "message": msg}
                for k in ("account", "account.pnl_day")
            )
        elif computable and cash is not None and cash_at is not None:
            value = sum(values, Decimal(0))
            total = value + cash
            report_account = {
                "total_assets": format(
                    total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
                ),
                "cash": format(cash.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"),
                "position_pct": format(value / total * 100, "f") if total != 0 else None,
                "pnl_day": None,
                "position_vs_regime": None,
            }
            account_times.append(cash_at)
            if used_cost_estimate:
                estimate_at = account.price_at or ledger_at
                if estimate_at is not None:
                    account_times.append(estimate_at)
            if not account_times and ledger_at is not None:
                account_times.append(ledger_at)
            report_account["data_as_of"] = min(account_times).isoformat() if account_times else None
            used_times.extend(account_times)
            if len(pnl_positions) != len(positions):
                gaps.append(_gap("account.pnl_day", "部分持仓缺少当日收盘价，日盈亏不计算。"))
            else:
                day_pnl, day_gap = pnl_day.account_pnl_day(
                    conn,
                    user_id,
                    identifier,
                    date,
                    now,
                    cash,
                    pnl_positions,
                    previous_open_day,
                )
                if day_pnl is not None:
                    base = previous_open_day(conn, date)
                    if not inputs_visible(
                        conn,
                        user_id,
                        identifier,
                        base,
                        date,
                        now,
                        cutoff,
                        cash_at,
                    ):
                        gaps.append(
                            _gap(
                                "account.pnl_day", "归档时点缺少本人已确认且可核的估值或流水依据。"
                            )
                        )
                        day_pnl = None
                if day_pnl is not None:
                    rounded = day_pnl.quantize(Decimal("0.01"))
                    report_account["pnl_day"] = format(
                        abs(rounded) if rounded == 0 else rounded, "f"
                    )
                if day_gap is not None:
                    gaps.append(
                        {
                            "key": day_gap.key,
                            "reason": day_gap.reason.value,
                            "message": day_gap.message,
                        }
                    )
    if report_account is None:
        gaps.append(_gap("account", "无账户/持仓现金数据，或估值整体不可计算。"))
    from app.aggregates.reconciliation import read as read_reconciliation

    recon = read_reconciliation(conn, identifier, now)
    reconciliation = {k: recon[k] for k in ["status", "as_of", "diff_count", "important_count"]}
    rows = (
        conn.execute(
            select(suggestions)
            .where(
                suggestions.c.user_id == user_id,
                suggestions.c.security_code.in_(codes),
                suggestions.c.status == "active",
                suggestions.c.created_at <= now,
                or_(suggestions.c.valid_until > now, suggestions.c.valid_until.is_(None)),
            )
            .order_by(suggestions.c.created_at.desc(), suggestions.c.id.desc())
        ).all()
        if identifier
        else []
    )
    own: dict[str, Any] = {}
    for row in rows:
        strategies = row.strategies or []
        # Existing archives freeze expiry per conclusion, not always on the row.
        # Missing expiry is not permission to invent a freshness TTL.
        if not strategies or any(
            s.get("valid_until") is None or dt.datetime.fromisoformat(s["valid_until"]) <= now
            for s in strategies
        ):
            continue
        ids = {uuid.UUID(s["instance_id"]) for s in strategies if s.get("instance_id")}
        attributed = (
            set(
                conn.execute(
                    select(strategy_instances.c.id).where(
                        strategy_instances.c.id.in_(ids),
                        strategy_instances.c.user_id == user_id,
                        strategy_instances.c.account_id == identifier,
                    )
                ).scalars()
            )
            if ids
            else set()
        )
        if ids and ids == attributed:
            own.setdefault(row.security_code, row)
    report_evidence = [
        dict(e, id=row.security_code + ":" + e["id"])
        for row in own.values()
        for e in (row.evidence or [])
    ]

    def text_items(row: Any, key: str, limit: int | None = None) -> list[dict[str, Any]]:  # noqa: ANN401
        found: dict[str, dict[str, Any]] = {}
        for strategy in (row.strategies or []) if row else []:
            for item in strategy.get(key, []):
                fingerprint = canonical({"text": item["text"], "expr": item.get("expr")})
                renamed = [
                    row.security_code + ":" + identifier for identifier in item["evidence_ids"]
                ]
                if fingerprint in found:
                    found[fingerprint]["evidence_ids"] = list(
                        dict.fromkeys(found[fingerprint]["evidence_ids"] + renamed)
                    )
                else:
                    found[fingerprint] = {**item, "evidence_ids": renamed}
        return list(found.values())[:limit]

    from app.reports.dimensions import build_with_suspension

    licence = active_licence_id(conn, user_id, now)
    index_signal = index_regime.read(conn, licence, date, cutoff)
    regime_signal = market_regime.read(conn, user_id, licence, date, cutoff)
    limits = close_limits.read(
        conn, codes, licence, date, cutoff, roster_root=roster_root,
        **({"same_day_cutoff": bar_cutoff} if post_close_bar_recovery else {}),
    )
    stocks: list[dict[str, Any]] = []
    for code in codes:
        suggestion = own.get(code)
        if suggestion is None:
            gaps.append(
                _gap("stocks." + code, "没有可用的本人建议；正式卡运行门禁或结论装配尚待完成。")
            )
        snapshot, dimensions, dimension_evidence, suspended = build_with_suspension(
            conn, user_id, identifier, code, date, now,
            index_signal=index_signal, regime_signal=regime_signal,
            limit_facts=limits.get(code),
            **({"post_close_bar_recovery": True} if post_close_bar_recovery else {}),
        )
        if suspended:
            gaps.append(
                {
                    "key": "stocks." + code + ".bars",
                    "reason": GapReason.SUSPENDED.value,
                    "message": "当日停牌",
                }
            )
        report_evidence.extend(dimension_evidence)
        # The shared index observation has one report-level gap regardless of stock count.
        gaps.extend(
            dict(g, key="stocks." + code + "." + d["dimension"] + "." + g["key"])
            for d in dimensions
            for g in d["gaps"]
            if g["key"] != index_regime.FEATURE
        )
        used_times.extend(
            dt.datetime.fromisoformat(d["data_as_of"])
            if isinstance(d["data_as_of"], str)
            else d["data_as_of"]
            for d in dimensions
            if d["data_as_of"] is not None
        )
        # Evidence retained for traceability is not itself a report component.
        # Its unused/older clocks must not override the frozen component clocks.
        stocks.append(
            {
                "security_code": code,
                "analysis_snapshot_id": str(snapshot),
                "dimensions": dimensions,
                "name": master[code].name if code in master else code,
                "close": None,
                "change_pct": None,
                "amount": None,
                "close_trade_date": None,
                "data_status": "partial"
                if suggestion or any(d["facts"] for d in dimensions)
                else "unavailable",
                "max_risk_level": max(
                    (f["level"] for f in (suggestion.risk_flags or [])),
                    key={"info": 0, "warning": 1, "critical": 2}.__getitem__,
                    default=None,
                )
                if suggestion
                else None,
                "suggestion_id": str(suggestion.id) if suggestion else None,
                "suggestion": summary(suggestion) if suggestion else None,
                "change_from_previous": None,
                "change_fields": [],
                "highlights": text_items(suggestion, "reasons", 3),
                "invalidation": text_items(suggestion, "invalidation"),
                "next_watch": [],
            }
        )
    pending = {
        "plan_drafts": int(
            conn.execute(
                select(func.count())
                .select_from(plan_drafts)
                .where(plan_drafts.c.user_id == user_id, plan_drafts.c.status == "pending")
            ).scalar_one()
        ),
        "active_reasons": int(
            conn.execute(
                select(func.count())
                .select_from(non_executable_reasons)
                .where(
                    non_executable_reasons.c.user_id == user_id,
                    non_executable_reasons.c.status == "active",
                )
            ).scalar_one()
        ),
    }
    if not apply_comparison(conn, user_id, date, stocks):
        gaps.append(
            _gap("stocks.change_from_previous", "最近开市日没有完成版日报，不推断全部为新增。")
        )
    used_times.extend(_fill_close(
        conn, user_id, date, now, stocks, post_close_bar_recovery=post_close_bar_recovery,
    ))
    from app.reports.market_close import freeze

    observation = freeze(conn, user_id, date, now)
    if observation is None:
        market_gaps = _market_gaps(conn, user_id, now, regime_gap=regime_signal.gap_message)
    else:
        market_gaps = [
            _gap("market.breadth", "盘后报价待正式日线确认，市场宽度与涨跌停数量未核实"),
            *(
                [_gap("market.regime", regime_signal.gap_message)]
                if regime_signal.gap_message is not None
                else []
            ),
            _gap("market.turnover_total", "全市场成交额未核实"),
        ]
        missing = observation.basis.missing
        if missing is None:
            market_gaps.append(_gap("market.basis", "截至日报时点的沪深上市股票总数未核实"))
        elif missing:
            market_gaps.append(
                _gap("market.observation", f"沪深有 {missing:,} 只缺少合格的盘后报价")
            )
    if index_signal.gap:
        gaps.append(_gap(index_regime.FEATURE, index_signal.gap))
    if market_gaps:
        gaps.insert(0, _gap("market", "；".join(gap["message"] for gap in market_gaps) + "。"))
    market_times = []
    if observation is not None:
        market_times.append(observation.earliest)
    if index_signal.available_at is not None:
        market_times.append(index_signal.available_at)
    if regime_signal.regime is not None and regime_signal.available_at is not None:
        market_times.append(regime_signal.available_at)
    used_times.extend(market_times)
    active_gaps = [gap for gap in gaps if gap.get("reason") != GapReason.SUSPENDED.value]
    final_status = "ready" if used_times and not active_gaps else "partial"
    data_status = "fresh" if final_status == "ready" else (
        "partial" if used_times else "unavailable"
    )
    body: dict[str, Any] = {
        "date": str(date),
        "generated_at": now.isoformat(),
        "account_id": str(identifier) if identifier else None,
        "market": {
            "regime": regime_signal.regime.value if regime_signal.regime is not None else None,
            "regime_position_range": (
                {
                    "min_pct": format(regime_signal.position_range[0], "f"),
                    "max_pct": format(regime_signal.position_range[1], "f"),
                }
                if regime_signal.regime is not None and regime_signal.position_range is not None
                else None
            ),
            "breadth": None,
            "summary": [],
            "data_status": "partial" if market_times else "unavailable",
            "data_as_of": min(market_times) if market_times else None,
            "gaps": market_gaps,
        },
        "account": report_account,
        "reconciliation": reconciliation,
        "stocks": stocks,
        "pending": pending,
        "explanation": {
            "source": "template",
            "text": "缺口日报；不代表正式卡或真实闭环验收通过。",
            "llm_call_id": None,
        },
        "evidence": report_evidence,
        "data_status": data_status,
        "data_as_of": min(used_times) if used_times else None,
        "gaps": gaps,
    }
    if observation is not None:
        ref = "market:post_close_quotes"
        body["market"].update(
            basis=observation.basis.model_dump(mode="json"),
            summary=[{"text": observation.summary(), "expr": None, "evidence_ids": [ref]}],
        )
        body["evidence"].append({
            "id": ref, "key": "market.post_close_quotes", "value": observation.count, "unit": "只",
            "provider": "mairui", "endpoint": market_overview.FULL_MARKET_ENDPOINT,
            "data_as_of": observation.earliest, "fetched_at": observation.fetched,
            "epistemic_type": "fact",
        })
        sample_ref = "market:post_close_trade_sample"
        body["market"]["summary"].append({
            "text": observation.trade_summary(), "expr": None, "evidence_ids": [sample_ref],
        })
        body["evidence"].append({
            "id": sample_ref, "key": "market.post_close_trade_sample",
            "value": observation.trading, "unit": "只", "provider": "mairui",
            "endpoint": market_overview.FULL_MARKET_ENDPOINT,
            "data_as_of": observation.earliest, "fetched_at": observation.fetched,
            "epistemic_type": "fact",
        })
    if index_signal.value is not None:
        index_proof = index_signal.evidence("market")
        body["market"]["summary"].append(
            {"text": index_signal.text, "expr": None, "evidence_ids": [index_proof.id]}
        )
        body["evidence"].append(index_proof.model_dump(mode="json"))
    if regime_signal.regime is not None:
        regime_proof = regime_signal.evidence("market")
        body["market"]["summary"].append(
            {"text": regime_signal.text, "expr": None, "evidence_ids": [regime_proof.id]}
        )
        body["evidence"].append(regime_proof.model_dump(mode="json"))
    # Include owned holdings even when the public report cannot estimate their value.
    regime_summary = json.loads(canonical(regime_signal.summary_meta))
    fingerprint = {
        "analysis": own_analysis,
        "body": {k: v for k, v in body.items() if k != "generated_at"},
        "market_regime": regime_summary,
        "positions": {
            code: {
                "qty": str(p.qty),
                "sellable": str(p.sellable),
                "cost_total": str(p.cost_total),
                "cost_known": p.cost_known,
            }
            for code, p in sorted(positions.items())
        },
    }
    digest = hashlib.sha256(canonical(fingerprint).encode()).hexdigest()
    previous = latest(conn, user_id, date)
    if previous and (previous.summary or {}).get("input_hash") == digest:
        return uuid.UUID(str(previous.id))
    body = ArchivedReport.model_validate_json(canonical(body)).model_dump(mode="json")
    revision = (
        int(
            conn.execute(
                select(func.coalesce(func.max(daily_reports.c.revision), 0)).where(
                    daily_reports.c.user_id == user_id, daily_reports.c.trade_date == date
                )
            ).scalar_one()
        )
        + 1
    )
    report_id = uuid.uuid4()
    conn.execute(
        insert(daily_reports).values(
            id=report_id,
            user_id=user_id,
            account_id=identifier,
            trade_date=date,
            revision=revision,
            status="building",
            summary={
                "input_hash": digest,
                "market_regime": regime_summary,
                "post_close_bar_recovery": post_close_bar_recovery,
                "bar_cutoff": bar_cutoff.isoformat(),
                "daily_bars_complete": not any(
                    gap["key"].startswith(DAILY_BAR_GAP_PREFIXES) for gap in gaps
                ),
                "supersedes_revision": previous.revision if previous else None,
            },
            body=json.loads(canonical(body)),
            explanation_text=body["explanation"]["text"],
            explanation_source="template",
            gaps=gaps,
            generated_at=now,
        )
    )
    for stock in stocks:
        conn.execute(
            insert(daily_report_items).values(
                id=uuid.uuid4(),
                report_id=report_id,
                security_code=stock["security_code"],
                relation="holding" if stock["security_code"] in positions else "watchlist",
                facts=stock,
                strategy_results=[],
                suggestion_id=stock["suggestion_id"],
            )
        )
    conn.execute(
        update(daily_reports).where(daily_reports.c.id == report_id).values(status=final_status)
    )
    return report_id
