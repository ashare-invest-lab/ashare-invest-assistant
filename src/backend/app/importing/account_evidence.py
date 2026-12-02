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


def read_cash(
    conn: Connection, account: uuid.UUID, snap: Row[Any] | None, now: dt.datetime
) -> Cash:
    s_at = snap.as_of if snap is not None else None
    s_day = s_at.astimezone(BEIJING).date() if s_at else None
    t = trades.c
    recent = conn.execute(
        select(t.trade_date, t.traded_at, t.cash_balance_after)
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
    if snap is not None and (s_at is None or snap.assumed_time):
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
        stamp = s_at
        balance = snap.cash_balance
        available = snap.cash_available
        basis: CashBasis | None = (
            "broker_available" if available is not None else "snapshot_balance"
        )
    elif last:
        stamp, balance = last.traded_at, last.cash_balance_after
        if stamp is None or (len(recent) == 2 and recent[1].traded_at == stamp):
            return Cash(missing="最新成交缺少可区分的成交时点，无法核实末余额。")
        if balance is None:
            return Cash(missing="最新成交未提供末余额，较早的现金不能代表成交后资金。")
        available = None
        basis = "trade_balance"
    else:
        return Cash(missing="缺少可核实的资金快照或成交末余额。")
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
    if available is None and balance is not None:
        s = broker_position_snapshots.c
        separate = snap is not None and conn.scalar(
            select(
                live_snapshots(account)
                .where(s.cash_available.is_not(None), func.coalesce(s.as_of, s.created_at) <= stamp)
                .exists()
            )
        )
        if not separate:
            available = balance
    return Cash(
        balance,
        available,
        "资金快照未提供现金余额。" if balance is None else None,
        basis if available is not None else None,
    )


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
