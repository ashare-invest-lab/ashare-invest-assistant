"""Reconcile current account quantities and broker balances by effective time, without writes."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Connection, Numeric, Row, and_, case, cast, func, literal, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.db.tables.accounts import (
    account_events,
    accounts,
    broker_position_snapshots,
    cash_movements,
    import_batches,
    import_rows,
    trades,
)
from app.importing.pipeline import live_snapshots

type CashBasis = Literal["broker_available", "snapshot_balance", "trade_balance"]


@dataclass(frozen=True)
class Cash:
    balance: Decimal | None = None
    available: Decimal | None = None
    missing: str | None = None
    basis: CashBasis | None = None
    as_of: dt.datetime | None = None
    absent: bool = False


BEIJING = dt.timezone(dt.timedelta(hours=8))


def unverified_same_time_cash(
    account: uuid.UUID,
    stamp: ColumnElement[dt.datetime],
    balance: ColumnElement[Decimal],
    now: dt.datetime,
) -> ColumnElement[bool]:
    """Only one visible, matching original receipt can prove a balance within the same second."""
    m, b, r = cash_movements.c, import_batches.alias("cash_batch"), import_rows.alias("cash_row")
    owner = select(accounts.c.user_id).where(accounts.c.id == account).scalar_subquery()
    receipt = cash_movements.outerjoin(b, b.c.id == m.import_batch_id).outerjoin(
        r,
        and_(
            r.c.batch_id == b.c.id,
            r.c.dedup_key == m.dedup_key,
            r.c.kind == "cash_movement",
            r.c.status.in_(("ok", "warning")),
        ),
    )

    def number(field: str) -> ColumnElement[Decimal]:
        value = r.c.normalized[field].as_string()
        return case((value.regexp_match(r"^-?[0-9]{1,20}([.][0-9]{1,4})?$"), cast(value, Numeric)))

    local = func.timezone("Asia/Shanghai", stamp)
    matched = and_(
        b.c.user_id == owner,
        b.c.account_id == account,
        b.c.kind == "cash_movements",
        b.c.status == "committed",
        b.c.reverted_at.is_(None),
        r.c.normalized["kind"].as_string() == m.kind,
        r.c.normalized["occurred_on"].as_string() == func.to_char(local, "YYYY-MM-DD"),
        r.c.normalized["occurred_time"].as_string() == func.to_char(local, "HH24:MI:SS"),
        number("amount") == m.amount,
        number("balance_after") == balance,
    )
    return (
        select(func.count())
        .select_from(receipt)
        .where(
            m.account_id == account,
            m.occurred_at == stamp,
            or_(m.import_batch_id.is_(None), and_(b.c.created_at <= now, b.c.committed_at <= now)),
        )
        .having(or_(func.count() > 1, func.count() != func.count().filter(matched)))
        .exists()
    )


def _verified_trade(conn: Connection, trade: Row[Any], now: dt.datetime) -> bool:
    r, b = import_rows.c, import_batches.c
    rows = conn.execute(
        select(r.normalized, r.batch_id, r.row_no, r.kind, r.status, b.committed_at,
               b.user_id, b.account_id, b.kind.label("batch_kind"), b.status.label("state"),
               b.reverted_at, b.created_at)
        .join_from(import_rows, import_batches, r.batch_id == b.id)
        .where(r.committed_trade_id == trade.id)
    ).all()
    if len(rows) != 1 or trade.source != "import" or trade.traded_at.microsecond:
        return False
    row = rows[0]
    raw = row.normalized
    if not (
        isinstance(raw, dict) and row.batch_id == trade.import_batch_id
        and row.row_no == trade.import_row_no and row.kind == "trade"
        and row.status in {"ok", "warning"} and row.batch_kind == "trades"
        and row.state == "committed" and row.reverted_at is None
        and row.user_id == trade.user_id and row.account_id == trade.account_id
        and row.committed_at and trade.traded_at <= row.committed_at <= now
        and row.created_at <= row.committed_at and trade.created_at <= now
        and raw.get("security_code") == trade.security_code and raw.get("side") == trade.side
        and raw.get("trade_date") == str(trade.trade_date)
        and trade.traded_at.astimezone(BEIJING).date() == trade.trade_date
        and raw.get("trade_time") == trade.traded_at.astimezone(BEIJING).strftime("%H:%M:%S")
    ):
        return False
    fields = {
        "qty": trade.quantity, "price": trade.price, "amount": trade.amount,
        "_balance": trade.cash_balance_after, "net_amount": trade.net_amount,
        "_commission": trade.commission, "_stamp_tax": trade.stamp_tax,
        "_transfer_fee": trade.transfer_fee, "_other_fee": trade.other_fee,
    }
    try:
        for key, expected in fields.items():
            value = raw.get(key)
            if value is None:
                if expected is not None:
                    return False
            elif not isinstance(value, str) or not Decimal(value).is_finite() or (
                Decimal(value) != expected
            ):
                return False
        if trade.amount is None or not trade.amount.is_finite():
            return False
        signed = abs(trade.amount) * (-1 if trade.side == "buy" else 1)
        fees = sum((fields[k] or Decimal(0)) for k in (
            "_commission", "_stamp_tax", "_transfer_fee", "_other_fee",
        ))
        if raw.get("fee_total") is not None and Decimal(raw["fee_total"]) != fees:
            return False
        return trade.net_amount is None or bool(trade.net_amount == signed - fees)
    except (TypeError, ValueError, ArithmeticError):
        return False


def read_cash(
    conn: Connection, account: uuid.UUID, snap: Row[Any] | None, now: dt.datetime
) -> Cash:
    # A quantity-only statement must still be reconciled by positions_match.
    s, b = broker_position_snapshots.c, import_batches.c
    if snap is not None and snap.cash_balance is None:
        snap = conn.execute(
            live_snapshots(account).add_columns(
                b.file_findings.contains([{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}])
                .label("assumed_time")
            ).where(s.cash_balance.is_not(None), s.as_of <= now)
            .order_by(s.as_of.desc(), s.version_no.desc()).limit(1)
        ).first()
    s_at = snap.as_of if snap is not None else None
    s_day = s_at.astimezone(BEIJING).date() if s_at else None
    t = trades.c
    recent = conn.execute(
        select(trades)
        .where(t.account_id == account, t.voided_at.is_(None))
        .order_by(t.trade_date.desc(), t.traded_at.desc().nulls_first())
        .limit(2)
    ).all()
    last = recent[0] if recent else None
    if last and (
        last.trade_date > now.astimezone(BEIJING).date()
        or (last.traded_at and last.traded_at > now)
    ):
        return Cash(missing="持仓账本含查询时点之后的成交，无法核实当前资产。")
    if snap is not None and (s_at is None or (
        snap.assumed_time and not (last and last.traded_at and last.traded_at > s_at)
    )):
        return Cash(missing="资金快照缺少有效时点，无法与成交核对。")
    if last and s_day == last.trade_date and (last.traded_at is None or last.traded_at == s_at):
        return Cash(missing="快照与成交的先后无法区分，请补充成交后资金快照。")
    if (
        snap is not None
        and s_at
        and (
            last is None
            or s_day > last.trade_date
            or (s_day == last.trade_date and last.traded_at and s_at > last.traded_at)
        )
    ):
        if not conn.scalar(select(live_snapshots(account).where(
            s.id == snap.id, s.created_at <= now, s.as_of <= s.created_at,
            or_(s.currency.is_(None), s.currency == "CNY"),
            b.account_id == account, b.kind == "positions", b.reverted_at.is_(None),
            b.user_id == select(accounts.c.user_id)
            .where(accounts.c.id == account).scalar_subquery(),
            b.created_at <= now, b.committed_at <= now, b.committed_at >= s.as_of,
            or_(b.snapshot_as_of == s.as_of,
                and_(b.snapshot_as_of.is_(None), s.as_of < b.created_at)),
        ).exists())):
            return Cash(missing="余额快照的归属或可见时点无法核实。")
        if conn.scalar(select(live_snapshots(account).where(
            s.as_of == s_at, s.id != snap.id, s.cash_balance.is_not(None),
            or_(s.cash_balance != snap.cash_balance,
                s.cash_available.is_distinct_from(snap.cash_available)),
        ).exists())):
            return Cash(missing="同一时点的券商余额相互矛盾。")
        stamp = s_at
        balance = snap.cash_balance
        available = snap.cash_available
    elif last:
        stamp, balance = last.traded_at, last.cash_balance_after
        if stamp is None or (len(recent) == 2 and recent[1].traded_at == stamp):
            return Cash(missing="最新成交缺少可区分的成交时点，无法核实末余额。")
        if balance is None:
            return Cash(missing="最新成交未提供末余额，较早的现金不能代表成交后资金。")
        if not _verified_trade(conn, last, now):
            return Cash(missing="末笔交割单缺少唯一匹配的券商原收据。")
        available = None
    else:
        return Cash(missing="缺少可核实的资金快照或成交末余额。", absent=True)
    day = stamp.astimezone(BEIJING).date()
    # Account events currently carry an effective date only. On the same day their
    # order is unproven unless the import also records the business time.
    c, e = cash_movements.c, account_events.c
    if conn.scalar(
        select(
            select(c.id)
            .where(c.account_id == account, c.occurred_at > stamp, c.occurred_at <= now)
            .exists()
            | unverified_same_time_cash(account, literal(stamp), literal(balance), now)
        )
    ):
        return Cash(missing="资金凭据同一时点或之后存在资金流水，需更新余额。")
    r = import_rows.c
    event_time = r.normalized["trade_time"].as_string()
    earlier = (
        select(r.id)
        .where(
            r.batch_id == e.import_batch_id,
            r.committed_event_id == e.id,
            event_time.regexp_match(r"^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$"),
            event_time < stamp.astimezone(BEIJING).strftime("%H:%M:%S"),
        )
        .exists()
    )
    if conn.scalar(
        select(
            select(e.id)
            .where(
                e.account_id == account,
                e.occurred_on >= day,
                e.occurred_on <= now.astimezone(BEIJING).date(),
                or_(e.occurred_on > day, ~earlier),
            )
            .exists()
        )
    ):
        return Cash(missing="存在无法确认已计入资金凭据的账户事件，需补充余额。")
    return Cash(balance, available, None, "broker_available" if available is not None else None,
                stamp)


def positions_match(
    conn: Connection,
    account: uuid.UUID,
    snap: Row[Any],
    items: dict[str, Any],
    positions: dict[str, Any],
    ledger: bool,
) -> bool:
    if any(item.quantity is None for item in items.values()) or snap.as_of is None:
        return False
    if not ledger:
        return True
    # Reconcile the broker's known quantities plus subsequent trades with the live
    # ledger. A partial ledger can otherwise look like a fully liquidated account.
    expected = {code: item.quantity for code, item in items.items()}
    t = trades.c
    day = snap.as_of.astimezone(BEIJING).date()
    delta = case((t.side == "buy", t.quantity), else_=-t.quantity)
    later = conn.execute(
        select(t.security_code, func.sum(delta), func.count(t.id) - func.count(t.traded_at))
        .where(
            t.account_id == account,
            t.voided_at.is_(None),
            t.trade_date >= day,
            or_(t.traded_at > snap.as_of, t.traded_at.is_(None)),
        )
        .group_by(t.security_code)
    )
    for code, change, undated in later:
        if undated:
            return False
        expected[code] = expected.get(code, Decimal(0)) + change
    return {code: qty for code, qty in expected.items() if qty != 0} == {
        code: position.qty for code, position in positions.items()
    }
