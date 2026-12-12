"""Owned ledger/product aggregation with honest gaps; DB calendar is the only 503 boundary."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from decimal import Decimal
from typing import Literal

from sqlalchemy import Connection, func, select

from app.aggregates import models as m
from app.aggregates import pnl_day, products, t_view
from app.aggregates.market_overview import MarketOverview, build_market_overview
from app.aggregates.reconciliation import read as read_reconciliation
from app.api.v1.portfolio import _account, latest_close_at, previous_open_day
from app.common.errors import AppError, ErrorCode
from app.config_files import MarketRulesConfig
from app.db.tables.accounts import accounts
from app.db.tables.market import securities
from app.db.tables.notify import notifications
from app.db.tables.realtime import daily_reports, user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.domain.portfolio import instrument_kind
from app.schemas.enums import (
    DataGapScope,
    DataStatus,
    GapReason,
    MarketSession,
    RiskLevel,
    SecurityType,
)
from app.suggestions.service import summary, view


def unavailable(issue: str) -> AppError:
    return AppError(ErrorCode.MAINTENANCE, details={"issue": issue})


def select_account(
    conn: Connection, user_id: uuid.UUID, identifier: uuid.UUID | None
) -> uuid.UUID | None:
    query = select(accounts.c.id).where(accounts.c.user_id == user_id)
    if identifier is not None:
        if conn.execute(query.where(accounts.c.id == identifier)).first() is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return identifier
    selected = conn.execute(
        query.where(accounts.c.archived_at.is_(None))
        .order_by(accounts.c.created_at.asc(), accounts.c.id.asc())
        .limit(1)
    ).scalar_one_or_none()
    return uuid.UUID(str(selected)) if selected is not None else None


def gap(key: str, message: str, reason: GapReason = GapReason.NO_SOURCE) -> m.Gap:
    return m.Gap(key=key, reason=reason, message=message)


def market(
    conn: Connection | m.MarketClock,
    user_id: uuid.UUID | None = None,
    clock: m.MarketClock | None = None,
    query_as_of: dt.datetime | None = None,
    stale_threshold_s: int = 30,
    *,
    market_rules: MarketRulesConfig | None = None,
    all_market_interval_s: int = 60,
) -> m.MarketOverview | MarketOverview:
    if isinstance(conn, m.MarketClock):
        return m.MarketOverview(
            trade_date=conn.trade_date,
            session=conn.session,
            indices=[],
            breadth=None,
            regime=None,
            regime_position_range=None,
            turnover_total=None,
            data_status=DataStatus.UNAVAILABLE,
            data_as_of=None,
            gaps=[gap("market", "行情聚合尚未接线；没有伪造指数、宽度或市场环境。")],
        )
    if user_id is None or clock is None or query_as_of is None:
        raise TypeError("market requires conn, user_id, clock and query_as_of")
    return build_market_overview(
        conn, user_id, clock, query_as_of, stale_threshold_s,
        market_rules=market_rules, all_market_interval_s=all_market_interval_s,
    )


def terminal(
    conn: Connection,
    user_id: uuid.UUID,
    account_id: uuid.UUID | None,
    clock: m.MarketClock,
    now: dt.datetime,
    scope: str,
    *,
    stale_threshold_s: int,
    _focus_only: bool = False,
    quote_as_of: dt.datetime | None = None,
) -> m.Terminal:
    # Keep the daily_snapshot -> daily_bars -> aggregates.service import path acyclic.
    from app.marketdata.quotes_read import read_quotes

    gaps: dict[str, m.Gap] = {}
    watched = conn.execute(
        select(watchlist_items)
        .where(watchlist_items.c.user_id == user_id, watchlist_items.c.removed_at.is_(None))
        .order_by(watchlist_items.c.added_at)
    ).all()
    watch_codes = [row.security_code for row in watched]
    focused = set(
        conn.execute(
            select(user_realtime_prefs.c.focus_codes).where(
                user_realtime_prefs.c.user_id == user_id
            )
        ).scalar_one_or_none()
        or []
    )
    from app.aggregates.account_valuation import active_ids, totals, value_account

    combined = None
    account = None
    if account_id:
        if getattr(conn, "dialect", None) is not None:
            group = {
                aid: value_account(conn, user_id, aid, clock.trade_date, now)
                for aid in active_ids(conn, user_id)
            }
            combined = totals(group.values())
            account = group.get(account_id)
            if account is None:
                account = value_account(conn, user_id, account_id, clock.trade_date, now)
        else:
            account = _account(conn, account_id, clock.trade_date, now)
    positions = account.positions if account else {}
    codes = set(
        watch_codes
        if scope == "watchlist"
        else positions
        if scope == "holdings"
        else list(positions) + watch_codes
    )
    requested = codes | positions.keys()
    master = (
        {
            row.code: row
            for row in conn.execute(select(securities).where(securities.c.code.in_(requested)))
        }
        if requested
        else {}
    )
    quotes = (
        {
            item.security_code: item
            for item in read_quotes(
                conn,
                user_id,
                tuple(sorted(master)),
                stale_threshold_s=stale_threshold_s,
                **({"as_of": quote_as_of} if quote_as_of is not None else {}),
            ).items
        }
        if master
        else {}
    )
    licence_gap = next(
        (
            source_gap
            for item in quotes.values()
            for source_gap in item.gaps
            if source_gap.reason == GapReason.DATA_LICENCE_UNAVAILABLE
        ),
        None,
    )
    if licence_gap is not None:
        gaps[licence_gap.key] = gap(licence_gap.key, licence_gap.message, licence_gap.reason)
    account_gaps: list[dict[str, str]] | None = getattr(account, "gaps", None)
    for detail in account_gaps or ():
        key = detail["key"]
        gaps.setdefault(key, gap(key, detail["message"], GapReason(detail["reason"])))
    row_quotes = {
        code: m.TerminalQuote(
            price=item.price,
            change_pct=item.change_pct,
            amount=item.amount,
            t=dt.datetime.fromisoformat(item.t),
            closing_snapshot_at=item.closing_snapshot_at,
            formal_close_at=item.formal_close_at,
        )
        for code, item in quotes.items()
        if code in master and item.price is not None and item.t is not None
    }
    priced: set[str] = set()
    post_close_holdings = 0
    valuations: dict[str, tuple[Decimal, dt.datetime | None]] = {}
    for code, held in positions.items():
        current_quote = row_quotes.get(code)
        at: dt.datetime | None
        if combined is not None:
            price, at = held.price, held.price_at
            if held.valuation_source == "post_close_snapshot":
                post_close_holdings += 1
        elif current_quote is not None:
            price, at = Decimal(current_quote.price), current_quote.t
            if quotes[code].post_close_snapshot:
                post_close_holdings += 1
        elif code in master and held.price is not None:
            price, at = held.price, held.price_at
        else:
            price, at = None, None
        if not held.cost_known:
            gaps.setdefault(
                "positions.cost",
                gap(
                    "positions.cost", "部分持仓缺少成本，按 0 输出。", GapReason.USER_INPUT_MISSING
                ),
            )
        if price is None:
            kind = instrument_kind(code, master[code].type if code in master else None)
            if kind == "convertible_bond":
                key, message = "positions.convertible_bond", "可转债无行情，仓位按成本估算。"
            elif code not in master:
                key, message = "positions.unknown_security", "持仓不在证券主数据中，按成本估算。"
            else:
                key, message = "positions.price", "部分持仓无合格行情或快照参考价，仓位按成本估算。"
            gaps.setdefault(key, gap(key, message))
            valuations[code] = held.cost_total, None
        else:
            priced.add(code)
            valuations[code] = held.qty * price, at
    cash_known = account is not None and account.cash is not None
    cash = account.cash if account else None
    verified = getattr(account, "positions_verified", True)
    market_value = sum((value for value, _ in valuations.values()), Decimal(0))
    total = market_value + cash if cash is not None and verified else None
    if combined is not None and account is not None:
        total = account.total
    if account is not None and not cash_known and "cash" not in gaps:
        gaps["cash"] = gap(
            "cash", "未录入可核实的现金余额，仓位比例不可计算。", GapReason.USER_INPUT_MISSING
        )
    current = products.owned_suggestions(conn, user_id, account_id, now)
    reason_counts = Counter(
        r.security_code
        for r in products.reasons(conn, user_id, account_id, now)
        if r.status == "active"
    )
    result_rows = []
    for code in codes:
        position = positions.get(code)
        info = master.get(code)
        security_type = SecurityType(info.type) if info else None
        item = quotes.get(code)
        quote = row_quotes.get(code)
        suggestion = (
            m.SuggestionSummary.model_validate_json(products.encoded(summary(current[code], conn)))
            if code in current
            else None
        )
        data_times = []
        if quote is not None and item is not None and item.data_as_of is not None:
            data_times.append(dt.datetime.fromisoformat(item.data_as_of))
        if suggestion is not None:
            suggestion_as_of = view(current[code])["data_as_of"]
            if suggestion_as_of is not None:
                data_times.append(dt.datetime.fromisoformat(suggestion_as_of))
        holding = None
        if position is not None:
            cost = position.cost_total / position.qty
            holding_value = valuations[code][0]
            pnl = (
                holding_value - position.cost_total
                if verified and code in priced and position.cost_known
                else None
            )
            holding = m.TerminalHolding(
                qty=str(position.qty),
                sellable_qty=str(position.sellable),
                cost_price=str(cost),
                weight_pct=str(holding_value / total * 100)
                if total is not None and total > 0
                else None,
                pnl=str(pnl) if pnl is not None else None,
                pnl_pct=str(pnl / position.cost_total * 100)
                if pnl is not None and position.cost_total > 0
                else None,
                security_type=security_type,
                estimated=code not in priced,
            )
        result_rows.append(
            m.TerminalRow(
                security_code=code,
                name=info.name if info else code,
                security_type=security_type,
                in_watchlist=code in watch_codes,
                focus=code in focused,
                quote=quote,
                holding=holding,
                suggestion=suggestion,
                active_reason_count=reason_counts[code],
                max_risk_level=max(
                    (RiskLevel(f["level"]) for f in current[code].risk_flags or []),
                    key={
                        RiskLevel.INFO: 0,
                        RiskLevel.WARNING: 1,
                        RiskLevel.CRITICAL: 2,
                    }.__getitem__,
                    default=None,
                )
                if code in current
                else None,
                data_status=item.data_status
                if item is not None and quote is not None
                else DataStatus.UNAVAILABLE,
                data_as_of=min(data_times, key=lambda at: at.astimezone(dt.UTC), default=None),
            )
        )
    watch_order = {code: index for index, code in enumerate(watch_codes)}
    result_rows.sort(
        key=lambda row: (
            0 if row.holding else 1 if row.focus else 2,
            -valuations[row.security_code][0]
            if row.holding
            else Decimal(watch_order.get(row.security_code, 0)),
            row.security_code,
        )
    )
    account_out = None
    if account_id is not None and account is not None:
        day_gap: m.Gap | None
        if combined is not None:
            day_pnl, day_gap = account.pnl_day, None
        elif not verified:
            day_pnl = None
            day_gap = gap("account.pnl_day", "当前持仓数量无法核对。", GapReason.USER_INPUT_MISSING)
        elif account_gaps is None:
            # Account readers without gap facts cannot prove the P&L inputs (e.g. test doubles).
            day_pnl = None
            day_gap = gap("account.pnl_day", "缺少账户输入的核验信息，日盈亏不可计算。")
        else:
            day_pnl, day_gap = pnl_day.account_pnl_day(
                conn,
                user_id,
                account_id,
                clock.trade_date,
                now,
                account.cash,
                list(valuations.values()),
                previous_open_day,
            )
        if day_gap is not None:
            gaps.setdefault(day_gap.key, day_gap)
        available = getattr(account, "cash_available", None)
        status = pnl_day.account_status(
            bool(positions), cash_known or available is not None, gaps.values()
        )
        if status is DataStatus.FRESH and valuations:
            oldest = min((at for _, at in valuations.values() if at is not None), default=None)
            status = pnl_day.account_status(
                bool(positions), cash_known, gaps.values(), oldest, latest_close_at(conn, now)
            )
        rounded_pnl = day_pnl.quantize(Decimal("0.01")) if day_pnl is not None else None
        values = totals([account]) if combined is not None else None
        account_out = m.Account(
            account_id=account_id,
            cash=values["cash"] if values else None,
            cash_as_of=getattr(account, "cash_as_of", None),
            cash_verified_through=getattr(account, "cash_verified_through", None),
            marks=values["marks"] if values else [],
            total_assets=values["total_assets"] if values else (
                str(total) if total is not None else None
            ),
            post_close_snapshot_holdings=post_close_holdings if verified else None,
            cash_available=values["cash_available"] if values else (
                str(available) if available is not None else None
            ),
            cash_available_basis=getattr(account, "cash_available_basis", None),
            position_pct=values["position_pct"] if values else str(market_value / total * 100)
            if total is not None and total > 0
            else None,
            pnl_day=format(abs(rounded_pnl) if rounded_pnl == 0 else rounded_pnl, "f")
            if rounded_pnl is not None
            else None,
            regime=None,
            regime_position_range=None,
            data_status=status,
        )
    unread = conn.execute(
        select(func.count())
        .select_from(notifications)
        .where(notifications.c.user_id == user_id, notifications.c.read_at.is_(None))
    ).scalar_one()
    focused_rows, focus_more = products.focus_rows(result_rows)
    returned_rows = focused_rows[:50] if _focus_only else result_rows[:300]
    value = m.Terminal(
        server_time=now,
        trade_date=clock.trade_date,
        session=clock.session,
        stale_threshold_s=stale_threshold_s,
        account_id=account_id,
        account=account_out,
        combined_account=combined,
        rows=returned_rows,
        truncated=len(result_rows) > 300,
        unread_notifications=int(unread),
        data_status=pnl_day.rollup_status(
            account_out.data_status if account_out else None,
            [row.data_status for row in returned_rows],
            gaps.values(),
        ),
        data_as_of=min(
            (row.data_as_of for row in returned_rows if row.data_as_of is not None),
            key=lambda at: at.astimezone(dt.UTC),
            default=None,
        ),
        gaps=list(gaps.values()),
    )
    value._focus_more = focus_more
    return value


def today(
    conn: Connection,
    user_id: uuid.UUID,
    account_id: uuid.UUID | None,
    clock: m.MarketClock,
    now: dt.datetime,
    *,
    interval_s: int,
    stale_threshold_s: int,
) -> m.Today:
    from app.marketdata.daily_snapshot import active_licence_id
    from app.marketdata.opening_auction_read import zero_grid_opening_auction_hint

    base = terminal(
        conn,
        user_id,
        account_id,
        clock,
        now,
        "all",
        stale_threshold_s=stale_threshold_s,
        _focus_only=True,
        quote_as_of=now,
    )
    recon = read_reconciliation(conn, account_id, now)
    reconciliation = m.Reconciliation.model_validate_json(
        products.encoded(
            {k: recon[k] for k in ["status", "as_of", "diff_count", "important_count"]}
        )
    )
    current = products.owned_suggestions(conn, user_id, account_id, now)
    reason_rows = products.reasons(conn, user_id, account_id, now)
    names = {r.code: r.name for r in conn.execute(select(securities.c.code, securities.c.name))}
    actual = products.blocks(
        conn, user_id, account_id, now, clock.trade_date, current, names, reason_rows
    )
    base.gaps.extend(gap(key, message) for key, message in actual["gaps"])
    reports = (
        conn.execute(
            select(daily_reports.c.status)
            .where(
                daily_reports.c.user_id == user_id,
                daily_reports.c.trade_date == clock.trade_date,
                daily_reports.c.account_id == account_id,
            )
            .order_by(daily_reports.c.revision.desc())
        )
        .scalars()
        .all()
    )
    status: Literal["ready", "generating", "not_yet"] = (
        "ready"
        if any(state in {"ready", "partial"} for state in reports)
        else "generating"
        if "building" in reports
        else "not_yet"
    )
    trades = t_view.today_trades(conn, account_id, clock.trade_date) if account_id else {}
    basis = t_view.snapshot_basis(conn, account_id) if account_id else None
    previous_open = (
        previous_open_day(conn, now.astimezone(t_view.BEIJING).date()) if basis else None
    )
    licence = (
        active_licence_id(conn, user_id, now)
        if any(row.holding is not None for row in base.rows)
        else None
    )
    trading_day = (
        clock.session is not MarketSession.NON_TRADING_DAY
        and clock.trade_date == now.astimezone(t_view.BEIJING).date()
    )
    focus = []
    for row in base.rows:
        view = None
        if row.holding is not None:
            code = row.security_code
            qty = Decimal(row.holding.qty)
            bought, sold = trades.get(code, (Decimal(0), Decimal(0)))
            bars = (
                t_view.today_bars(conn, code, clock.trade_date, now, licence=licence)
                if licence is not None else ()
            )
            opening_auction_hint = None
            if (
                trading_day and licence is not None and bars
                and all(
                    not bar.incomplete and not bar.unit_pending and bar.volume == bar.amount == 0
                    for bar in bars
                )
            ):
                opening_auction_hint = zero_grid_opening_auction_hint(
                    conn, code, clock.trade_date, now, licence=licence,
                )
            history = (
                t_view.history_volumes(conn, code, clock.trade_date, now, licence=licence)
                if licence is not None else t_view.History(())
            )
            view = t_view.build(
                code=code,
                security_type=row.holding.security_type,
                base_qty=qty - bought + sold,
                sold_today=sold,
                holding_sellable=Decimal(row.holding.sellable_qty),
                bars=bars,
                history=history,
                now=now,
                trading_day=trading_day,
                # 未接调度事实源（T-B185 裁定②）：仓库里没有分时拉取排程（任务注册和 ingest
                # 入口都没有），无法得出真值，先保留 False，按 §3.7⑥ 没数据即 unavailable。
                # 事实源随 T-A209 M0（真实盘中采集器）立项后再接。
                scheduled=False,
                interval_s=interval_s,
                thresholds=t_view.THRESHOLDS,
                base_source="snapshot" if basis is not None else "ledger",
                snapshot_as_of=basis[0] if basis is not None else None,
                sellable_known=basis[1].get(code, False) if basis is not None else True,
                snapshot_at=basis.snapshot_at if basis is not None else None,
                previous_open=previous_open,
                licence_available=licence is not None,
                opening_auction_hint=opening_auction_hint,
            )
            if (licence is not None and view.vwap is not None and view.volume_ratio is None
                    and history.reference_days):
                view.post_close_reference = t_view.post_close_reference(
                    conn, code, clock.trade_date, now, licence=licence, history=history,
                )
        focus.append(
            m.TodayRow(**{k: getattr(row, k) for k in m.TerminalRow.model_fields}, t_view=view)
        )
    empty = m.EmptyBlock(items=(), more=False)
    action_gaps = [
        m.TodayGap(
            key=item.key,
            reason=item.reason,
            scope=DataGapScope.ACCOUNT,
            dataset=None,
            message=item.message,
            security_count=0,
            securities=[],
            since=None,
            route="/portfolio/import",
        )
        for item in base.gaps
        if item.reason is GapReason.USER_INPUT_MISSING
    ]
    return m.Today(
        server_time=now,
        trade_date=clock.trade_date,
        session=clock.session,
        stale_threshold_s=base.stale_threshold_s,
        account_id=account_id,
        market=m.TodayMarket(
            regime=None, regime_position_range=None, data_status=DataStatus.UNAVAILABLE
        ),
        focus=m.Focus(items=focus[:50], more=base._focus_more),
        pending_plan_drafts=actual["pending_plan_drafts"],
        released_reasons=actual["released_reasons"],
        risk_flags=actual["risk_flags"],
        invalidations_today=actual["invalidations_today"],
        daily_report=m.Report(date=clock.trade_date, status=status),
        reconciliation=reconciliation,
        unread_notifications=base.unread_notifications,
        alerts=actual["alerts"],
        plan_triggers=empty,
        data_gaps=m.GapBlock(items=action_gaps, more=False),
        evidence=actual["evidence"],
        data_status=pnl_day.rollup_status(
            base.account.data_status if base.account else None,
            [row.data_status for row in focus[:50]],
            base.gaps,
        ),
        data_as_of=min(
            (row.data_as_of for row in focus[:50] if row.data_as_of is not None),
            key=lambda at: at.astimezone(dt.UTC),
            default=None,
        ),
        gaps=base.gaps,
    )
