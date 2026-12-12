"""One owner-scoped account projection for live views and frozen report revisions."""

import datetime as dt
from collections.abc import Iterable
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, select, text

from app.aggregates import pnl_day
from app.api.v1.portfolio import BEIJING, _Acc, _account, _Pos, _s, previous_open_day
from app.db.tables.accounts import accounts
from app.db.tables.market import securities


def active_ids(conn: Connection, owner: UUID) -> list[UUID]:
    a = accounts.c
    return list(
        conn.scalars(
            select(a.id)
            .where(a.user_id == owner, a.archived_at.is_(None))
            .order_by(a.created_at, a.id)
        )
    )


def _visible(
    conn: Connection, owner: UUID, aid: UUID, day: dt.date, cut: dt.datetime,
    *, quantities_only: bool = False,
) -> bool:
    # Reverts delete cash movements and events. Check their batches even for an empty ledger.
    return bool(
        conn.scalar(
            text("""
      SELECT EXISTS (SELECT FROM app.accounts WHERE id=:a AND user_id=:u
          AND base_currency='CNY' AND (:qty OR created_at<=:cut))
        AND NOT EXISTS (SELECT FROM app.import_batches WHERE account_id=:a
          AND status IN ('committed','reverted') AND (
            user_id<>:u OR reverted_at>:cut OR committed_at>:cut
            OR (NOT :qty AND created_at>:cut)
            OR (status='reverted' AND reverted_at IS NULL)))
        AND NOT EXISTS (SELECT FROM app.trades WHERE account_id=:a AND
          (user_id<>:u OR (NOT :qty AND created_at>:cut) OR voided_at>:cut OR
           (voided_at IS NULL AND (trade_date>:day OR traded_at>:cut))))
        AND NOT EXISTS (SELECT FROM app.holdings WHERE account_id=:a
          AND (rebuilt_at>:cut OR last_trade_at>:cut))
        AND NOT EXISTS (SELECT FROM app.opening_positions WHERE account_id=:a AND as_of_date>:day)
        AND NOT EXISTS (SELECT FROM app.broker_position_snapshots s
          JOIN app.import_batches b ON b.id=s.import_batch_id
          WHERE s.account_id=:a AND b.status='committed' AND
          (s.currency<>'CNY' OR s.as_of>:cut
           OR (NOT :qty AND (b.committed_at IS NULL OR s.as_of IS NULL OR s.created_at>:cut))
           OR b.user_id<>:u OR b.account_id<>:a
           OR b.kind<>'positions' OR b.reverted_at IS NOT NULL))
        AND NOT EXISTS (SELECT FROM app.account_events e
          LEFT JOIN app.import_batches b ON b.id=e.import_batch_id
          WHERE e.account_id=:a AND (e.occurred_on>:day OR (e.import_batch_id IS NOT NULL AND
            (b.user_id<>:u OR b.account_id<>:a OR b.status<>'committed'
             OR b.reverted_at IS NOT NULL OR b.committed_at IS NULL))))
        AND NOT EXISTS (SELECT FROM app.cash_movements m
          LEFT JOIN app.import_batches b ON b.id=m.import_batch_id
          WHERE m.account_id=:a AND (m.occurred_at>:cut OR (m.import_batch_id IS NOT NULL AND
            (b.user_id<>:u OR b.account_id<>:a OR b.kind<>'cash_movements'
             OR b.status<>'committed' OR b.reverted_at IS NOT NULL OR b.committed_at IS NULL))))
    """),
            {"a": aid, "u": owner, "day": day, "cut": cut, "qty": quantities_only},
        )
    )


def _gap(key: str, message: str) -> dict[str, str]:
    return {"key": key, "reason": "user_input_missing", "message": message}


def value_account(
    conn: Connection,
    owner: UUID,
    aid: UUID,
    day: dt.date,
    cut: dt.datetime,
    *,
    final_cut: dt.datetime | None = None,
) -> _Acc:
    from app.marketdata.daily_snapshot import active_licence_id
    from app.marketdata.quotes_read import _daily_closes, read_quotes
    from app.reports.report_pnl_evidence import inputs_visible

    if not _visible(conn, owner, aid, day, cut):
        # Only live lists may retain quantities when historical creation clocks
        # are unprovable. Never use this path for archives or after a mutation.
        if final_cut is None and _visible(conn, owner, aid, day, cut, quantities_only=True):
            reference = _account(conn, aid, cut.astimezone(BEIJING).date(), cut)
            reference.cash = reference.cash_available = None
            reference.cash_as_of = None
            reference.cash_available_basis = None
            reference.positions_verified = False
            reference.gaps.append(_gap("account", "仅展示持仓，缺少估值截点的完整入账凭据。"))
            return reference
        return _Acc(
            positions_verified=False,
            gaps=[_gap("account", "账户账本已变更或超出估值截点，无法还原。")],
        )
    acc = _account(conn, aid, cut.astimezone(BEIJING).date(), cut)
    if acc.cash_as_of:
        acc.cash_as_of = acc.cash_as_of.astimezone(BEIJING)
    codes = (
        tuple(conn.scalars(select(securities.c.code).where(securities.c.code.in_(acc.positions))))
        if acc.positions
        else ()
    )
    licence = active_licence_id(conn, owner, cut) if codes else None
    if licence and not conn.scalar(
        text("""
        SELECT EXISTS (SELECT FROM app.user_data_licence_status
            WHERE id=:id AND user_id=:u AND created_at<=:cut AND status_changed_at<=:cut)
    """),
        {"id": licence, "u": owner, "cut": cut},
    ):
        licence = None
    closes = _daily_closes(conn, codes, licence, cut) if licence else {}
    if licence and final_cut and final_cut > cut:
        closes.update(
            {
                code: row
                for code, row in _daily_closes(conn, codes, licence, final_cut).items()
                if row.trade_date == day
            }
        )
    snapshots = {}
    if licence and codes:
        for item in read_quotes(conn, owner, codes, stale_threshold_s=30, as_of=cut).items:
            if item.post_close_snapshot and item.t and item.price:
                at = dt.datetime.fromisoformat(item.t)
                price = Decimal(item.price)
                if at.astimezone(BEIJING).date() == day and price.is_finite() and price > 0:
                    snapshots[item.security_code] = (price, at)
    if acc.positions_verified and acc.cash_as_of:
        acc.cash_verified_through = conn.scalar(
            text("""
        SELECT max(committed_at) FROM app.import_batches WHERE account_id=:a AND user_id=:u
          AND kind='cash_movements' AND status='committed' AND reverted_at IS NULL
          AND coverage_source='declared' AND coverage_from<=:start AND coverage_to>=:end
          AND created_at<=committed_at AND committed_at BETWEEN :anchor AND :cut
        """),
            {
                "a": aid,
                "u": owner,
                "start": acc.cash_as_of.astimezone(BEIJING).date(),
                "end": cut.astimezone(BEIJING).date(),
                "anchor": acc.cash_as_of,
                "cut": cut,
            },
        )
    if acc.cash_verified_through:
        acc.cash_verified_through = acc.cash_verified_through.astimezone(BEIJING)
    marks = []
    for code, pos in acc.positions.items():
        bar = closes.get(code)
        if (
            bar
            and bar.close > 0
            and (bar.trade_date == day or (bar.trade_date < day and code not in snapshots))
        ):
            pos.price = bar.close
            pos.price_at = dt.datetime.combine(bar.trade_date, dt.time(15), BEIJING)
            pos.valuation_source = "close"
        elif code in snapshots:
            pos.price, pos.price_at = snapshots[code]
            pos.valuation_source = "post_close_snapshot"
        elif code in codes and pos.price is not None and pos.price.is_finite() and pos.price > 0:
            pos.valuation_source = "broker"
        else:
            pos.price = pos.price_at = None
        marks.append((pos.value, pos.price_at if pos.valuation_source == "close" else None))
    if not acc.positions_verified:
        acc.gaps.append(_gap("account.pnl_day", "当前持仓数量无法核对。"))
        return acc
    if any(at is None or at.astimezone(BEIJING).date() != day for _, at in marks):
        acc.gaps.append(
            {
                "key": "account.pnl_day",
                "reason": "no_source",
                "message": "部分持仓缺少当日收盘价，日盈亏不计算。",
            }
        )
        return acc
    result, gap = pnl_day.account_pnl_day(
        conn, owner, aid, day, cut, acc.cash, marks, previous_open_day
    )
    if gap:
        acc.gaps.append({"key": gap.key, "reason": gap.reason.value, "message": gap.message})
    elif acc.cash_as_of and acc.cash_as_of.astimezone(BEIJING).date() != day:
        acc.gaps.append(_gap("account.pnl_day", "缺少当前现金余额。"))
    elif acc.cash_as_of and inputs_visible(
        conn, owner, aid, previous_open_day(conn, day), day, cut, cut, acc.cash_as_of
    ):
        if result is not None:
            rounded = result.quantize(Decimal("0.01"))
            acc.pnl_day = abs(rounded) if rounded == 0 else rounded
    else:
        acc.gaps.append(_gap("account.pnl_day", "缺少当日可核的现金、估值或流水依据。"))
    return acc


def totals(values: Iterable[_Acc]) -> dict[str, Any]:
    group = list(values)

    def summed(items: list[Decimal | None]) -> Decimal | None:
        if not group or None in items:
            return None
        return sum((v for v in items if v is not None), Decimal(0))

    def earliest(items: list[dt.datetime | None]) -> str | None:
        if not group or None in items:
            return None
        return min(v for v in items if v is not None).isoformat()

    total = summed([acc.total for acc in group])
    cash = summed([acc.cash for acc in group])
    parts: dict[str, list[_Pos]] = {}
    for acc in group:
        for code, pos in acc.positions.items():
            parts.setdefault(code, []).append(pos)
    marks = []
    for code, positions in sorted(parts.items()):
        sources = {pos.valuation_source for pos in positions}
        value = summed([p.value if p.price or p.cost_known else None for p in positions])
        marks.append(
            {
                "security_code": code,
                "source": next(iter(sources)) if len(sources) == 1 else "mixed",
                "as_of": earliest([p.price_at for p in positions]),
                "qty": format(sum((p.qty for p in positions), Decimal(0)).normalize(), "f"),
                "value": _s(value),
                "weight_pct": _s(value / total * 100)
                if total is not None and total > 0 and value is not None
                else None,
            }
        )
    return {
        "cash": _s(cash),
        "total_assets": _s(total),
        "position_pct": format((total - cash) / total * 100, "f")
        if total is not None and total > 0 and cash is not None
        else None,
        "pnl_day": _s(summed([acc.pnl_day for acc in group])),
        "cash_available": _s(summed([acc.cash_available for acc in group])),
        "cash_as_of": earliest([acc.cash_as_of for acc in group]),
        "cash_verified_through": earliest([acc.cash_verified_through for acc in group]),
        "gaps": [gap for acc in group for gap in acc.gaps],
        "marks": marks,
    }
