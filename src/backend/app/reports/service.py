"""Owned, immutable partial daily reports. Never invent missing evaluation outputs."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Connection, func, insert, or_, select, text, update

from app.aggregates.market_overview import _change_pct_text
from app.aggregates.service import select_account
from app.api.v1.portfolio import _account, _ledger_as_of
from app.common.errors import AppError, ErrorCode
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.realtime import daily_report_items, daily_reports, pipeline_runs, suggestions
from app.db.tables.research import watchlist_items
from app.db.tables.signals import non_executable_reasons, plan_drafts
from app.db.tables.strategy import strategy_instances
from app.marketdata.index_bars import (
    BEIJING,
    FEATURE,
    MIN_WARMUP,
    IndexRegime,
    final_at,
    read_regime,
)
from app.reports.comparison import apply as apply_comparison
from app.reports.models import DailyReport
from app.schemas.enums import GapReason
from app.suggestions.service import summary

COMPLETE = ("ready", "partial")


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


def _fill_close(
    conn: Connection,
    user_id: uuid.UUID,
    date: dt.date,
    now: dt.datetime,
    stocks: list[dict[str, Any]],
) -> list[dt.datetime]:
    # daily_snapshot imports covered from this module.
    from app.marketdata.daily_snapshot import BEIJING, FINAL_AFTER, active_licence_id

    if not stocks:
        return []
    licence_id = active_licence_id(conn, user_id, now)
    if licence_id is None:
        return []

    codes = sorted({stock["security_code"] for stock in stocks})
    bar_columns = daily_bars.c
    rows = conn.execute(
        select(bar_columns.code, bar_columns.close, bar_columns.pre_close)
        .where(
            bar_columns.code.in_(codes),
            bar_columns.adj_type == "none",
            bar_columns.trade_date == date,
            bar_columns.source == "mairui",
            bar_columns.source_licence_id == licence_id,
            bar_columns.fetched_at <= now,
            bar_columns.fetched_at >= dt.datetime.combine(date, FINAL_AFTER, BEIJING),
            bar_columns.is_suspended.is_(False),
            bar_columns.close > 0,
        )
        .order_by(bar_columns.fetched_at.asc())
    )
    # Rows arrive oldest first, so a later fetch replaces any duplicate code.
    bars = {row.code: row for row in rows}
    for stock in stocks:
        bar = bars.get(stock["security_code"])
        if bar is None:
            continue
        close: Decimal = bar.close
        pre_close: Decimal | None = bar.pre_close
        stock["close"] = format(close, "f")
        stock["change_pct"] = (
            _change_pct_text((close - pre_close) / pre_close * 100)
            if pre_close is not None and pre_close > 0
            else None
        )
    # Like account valuation, attribute these prices to the trading day's
    # Beijing close and include that timestamp only once it is visible.
    close_at = dt.datetime.combine(date, dt.time(15), BEIJING)
    return [close_at] if bars and close_at <= now else []


def _market_index(
    index: IndexRegime, day: dt.date,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    gaps = [_gap("market.regime", "F25 需 G-02 批准和全市场宽度。")]
    market: dict[str, Any] = {
        "regime": None,
        "regime_position_range": None,
        "breadth": None,
        "summary": [],
        "data_status": "unavailable",
        "data_as_of": None,
        "gaps": gaps,
    }
    if index.value is None or index.available_at is None:
        messages = {
            "index_not_final_at_cutoff": "截至此时指数日线未到盘后可见时点。",
            "index_licence_unavailable": "缺少可用的本人指数数据许可。",
            "missing_current_index_bar": "当日缺少截止时点可见的沪深300收盘线。",
            "index_warmup_insufficient": (
                f"沪深300预热不足（有效 {index.sessions} 根，最低 {MIN_WARMUP} 根）。"
            ),
        }
        reason = index.reason or "missing_current_index_bar"
        gaps.append(_gap("market.index_regime", messages[reason]))
        return market, None
    at = index.available_at.isoformat()
    evidence = {
        "id": "market:index:" + str(index.input_hash),
        "key": FEATURE,
        "value": index.value,
        "unit": "enum",
        "provider": "system",
        "endpoint": "/hsindex/history/{code}/d/",
        "data_as_of": final_at(day).isoformat(),
        "fetched_at": at,
        "epistemic_type": "estimate",
    }
    label = {"uptrend": "上行", "range": "盘整", "downtrend": "下行"}[index.value]
    market.update(
        data_status="partial",
        data_as_of=at,
        summary=[{
            "text": "沪深300指数状态（F50）：" + label,
            "expr": None,
            "evidence_ids": [evidence["id"]],
        }],
    )
    return market, evidence


def build(conn: Connection, user_id: uuid.UUID, date: dt.date, now: dt.datetime) -> uuid.UUID:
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
    from app.marketdata.daily_snapshot import active_licence_id

    index = read_regime(
        conn, active_licence_id(conn, user_id, now), date,
        min(now, dt.datetime.combine(date, dt.time.max, BEIJING)),
    )
    market, index_evidence = _market_index(index, date)
    gaps = [_gap("market", "市场栏缺口见指数状态和 F25 证据。")]
    # Both shared and per-user runs record their results under stats.users.
    owner_result = pipeline_runs.c.stats["users"][str(user_id)]
    own_analysis = conn.execute(
        select(owner_result)
        .where(
            pipeline_runs.c.kind == "daily_batch",
            pipeline_runs.c.run_date == date,
            pipeline_runs.c.step == "tb76.daily_analysis",
            pipeline_runs.c.status.in_(["partial", "ok"]),
            func.jsonb_typeof(owner_result) == "object",
        )
        .order_by(pipeline_runs.c.finished_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if own_analysis is None:
        gaps.append(_gap("pipeline.analysis", "盘后策略装配尚无本人完成记录。"))
    else:
        gaps.extend(
            _gap("pipeline." + issue, "策略装配缺口；未填造置信度、止损或正式卡批准。")
            for issue in own_analysis.get("issues", [])
        )
    report_account = None
    used_times: list[dt.datetime] = []
    if index_evidence is not None and index.available_at is not None:
        used_times.append(index.available_at)
    if account and (positions or account.cash is not None):
        # Same daily-close > broker-reference > cost valuation as /portfolio,
        # bounded by the immutable report's actual knowledge time.
        values: list[Decimal] = []
        account_times: list[dt.datetime] = []
        computable = True
        used_cost_estimate = False
        price: Decimal | None
        price_at: dt.datetime | None
        for code, position in positions.items():
            bar = (
                conn.execute(
                    select(daily_bars)
                    .where(
                        daily_bars.c.code == code,
                        daily_bars.c.adj_type == "none",
                        daily_bars.c.trade_date <= date,
                        daily_bars.c.fetched_at <= now,
                        daily_bars.c.close > 0,
                    )
                    .order_by(daily_bars.c.trade_date.desc())
                    .limit(1)
                ).first()
                if code in master
                else None
            )
            close_at = (
                dt.datetime.combine(bar.trade_date, dt.time(15), dt.timezone(dt.timedelta(hours=8)))
                if bar
                else None
            )
            if bar and close_at is not None and close_at <= now:
                price, price_at = Decimal(bar.close), close_at
            else:
                price, price_at = position.price, position.price_at
            if price_at is not None and price_at > now:
                price = None
            if price is not None and code in master:
                values.append(position.qty * price)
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
        if computable:
            cash = account.cash if account.cash is not None else Decimal("0.00")
            if account.cash is None:
                gaps.append(
                    {
                        "key": "cash",
                        "reason": "user_input_missing",
                        "message": "未录入现金，按portfolio约定展示0.00，不代表已核实资金。",
                    }
                )
            value = sum(values, Decimal(0))
            total = value + cash
            report_account = {
                "total_assets": format(
                    total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"
                ),
                "cash": format(cash.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "f"),
                "position_pct": str(value / total * 100) if total != 0 else None,
                "pnl_day": None,
                "position_vs_regime": None,
            }
            if account.cash is not None and account.price_at is not None:
                account_times.append(account.price_at)
            if used_cost_estimate:
                estimate_at = account.price_at or ledger_at
                if estimate_at is not None:
                    account_times.append(estimate_at)
            if not account_times and ledger_at is not None:
                account_times.append(ledger_at)
            report_account["data_as_of"] = min(account_times).isoformat() if account_times else None
            used_times.extend(account_times)
            gaps.append(_gap("account.pnl_day", "缺上日持仓/前收净值；日盈亏保持null。"))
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

    if index_evidence is not None:
        report_evidence.append(index_evidence)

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

    stocks: list[dict[str, Any]] = []
    for code in codes:
        suggestion = own.get(code)
        if suggestion is None:
            gaps.append(
                _gap("stocks." + code, "没有可用的本人建议；正式卡运行门禁或结论装配尚待完成。")
            )
        from app.reports.dimensions import build_with_suspension

        snapshot, dimensions, dimension_evidence, suspended = build_with_suspension(
            conn, user_id, identifier, code, date, now, index_regime=index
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
        gaps.extend(
            dict(g, key="stocks." + code + "." + d["dimension"] + "." + g["key"])
            for d in dimensions
            for g in d["gaps"]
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
    used_times.extend(_fill_close(conn, user_id, date, now, stocks))
    body: dict[str, Any] = {
        "date": str(date),
        "generated_at": now.isoformat(),
        "account_id": str(identifier) if identifier else None,
        "market": market,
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
        "data_status": "partial" if used_times else "unavailable",
        "data_as_of": min(used_times) if used_times else None,
        "gaps": gaps,
    }
    # Include owned holdings even when the public report cannot estimate their value.
    fingerprint = {
        "analysis": own_analysis,
        "body": {k: v for k, v in body.items() if k != "generated_at"},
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
    body = DailyReport.model_validate_json(canonical(body)).model_dump(mode="json")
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
            summary={"input_hash": digest},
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
        update(daily_reports).where(daily_reports.c.id == report_id).values(status="partial")
    )
    return report_id
