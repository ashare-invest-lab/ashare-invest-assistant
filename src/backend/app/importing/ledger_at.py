"""Rebuild an independent brokerage comparison at the statement's business time."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, RowMapping, select, text

from app.common.errors import AppError, ErrorCode
from app.db.tables.accounts import broker_position_snapshot_items, opening_positions
from app.domain import portfolio as pf
from app.importing.preview import CHAIN_TOLERANCE

BEIJING = ZoneInfo("Asia/Shanghai")
ZERO = Decimal(0)


def trade_entry(t: RowMapping) -> pf.LedgerEntry:
    qty = Decimal(t["quantity"])
    fees = [t[c] for c in ("commission", "stamp_tax", "transfer_fee", "other_fee")]
    fee_sum = sum((Decimal(f) for f in fees if f is not None), ZERO)
    amount = Decimal(t["amount"]) if t["amount"] is not None else qty * Decimal(t["price"])
    cash = pf.trade_cash(
        t["side"], amount, fee_sum, None if t["net_amount"] is None else Decimal(t["net_amount"])
    )
    at = t["traded_at"]
    return pf.LedgerEntry(
        t["trade_date"],
        "" if at is None else at.astimezone(BEIJING).time().isoformat("seconds"),
        1,
        t["security_code"],
        qty if t["side"] == "buy" else -qty,
        cash,
        at,
    )


def _unknown(kind: str, note: str, code: str | None = None) -> pf.ReconItem:
    return pf.ReconItem(kind, code, None, None, None, note, (note,))


def _stamp(day: dt.date, clock: str | None) -> dt.datetime | None:
    if not clock or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]", clock):
        return None
    return dt.datetime.combine(day, dt.time.fromisoformat(clock), BEIJING)


def _before(day: dt.date, stamp: dt.datetime | None, cut: dt.datetime) -> bool | None:
    """All day-only facts on an earlier date are visible. Ties cannot establish order."""
    if stamp is not None and stamp.astimezone(BEIJING).date() != day:
        return None
    if day != cut.date():
        return day < cut.date()
    if stamp is None or stamp.replace(microsecond=0) == cut.replace(microsecond=0):
        return None
    return stamp < cut


def _cash(
    fills: list[RowMapping], changes: list[tuple[dt.date, dt.datetime | None]], cut: dt.datetime
) -> tuple[Decimal | None, str | None]:
    if not fills:
        return None, "现金不可核。请补充快照前有末余额的交割单。"
    day = max(t["trade_date"] for t in fills)
    last_day = [t for t in fills if t["trade_date"] == day]
    if any(t["traded_at"] is None for t in last_day):
        return None, "现金不可核。请补充末笔成交的业务时刻。"
    last = max(last_day, key=lambda t: t["traded_at"])
    at = last["traded_at"].astimezone(BEIJING)
    if (
        sum(t["traded_at"].replace(microsecond=0) == at.replace(microsecond=0) for t in last_day)
        > 1
    ):
        return None, "现金不可核。末笔有同秒成交，请补充能区分顺序的交割单。"
    if last["cash_balance_after"] is None:
        return None, "现金不可核。末笔成交未提供末余额，请补充有剩余金额的交割单。"
    for date, stamp in changes:
        if _before(date, stamp, cut) is not False and _before(date, stamp, at) is not True:
            return None, "现金不可核。流水或事件可能晚于末笔，请补充业务时刻和变动后余额。"
    return Decimal(last["cash_balance_after"]), None


def _chain(
    fills: list[RowMapping], changes: list[tuple[dt.date, dt.datetime | None]]
) -> tuple[int, str | None]:
    """Compare adjacent account fills from the same file in economic order."""
    timed = sorted((t for t in fills if t["traded_at"] is not None), key=lambda t: t["traded_at"])
    stamps = [t["traded_at"].astimezone(BEIJING).replace(microsecond=0) for t in timed]
    counts = Counter(stamps)
    moves = sorted(at.replace(microsecond=0) for _, at in changes if at is not None)
    undated = sorted(
        [day for day, at in changes if at is None]
        + [t["trade_date"] for t in fills if t["traded_at"] is None]
    )
    files = Counter(t["receipt_file"] for t in fills if t["receipt_file"])
    batches = Counter(t["import_batch_id"] for t in fills if t["import_batch_id"])
    unbound = any(t["receipt_file"] is None and batches[t["import_batch_id"]] > 1 for t in fills)
    uncertain = any(t["traded_at"] is None and files[t["receipt_file"]] > 1 for t in fills)
    previous: dict[str, int] = {}
    breaks = 0
    for j, end in enumerate(timed):
        file = end["receipt_file"]
        if file is None:
            continue
        i = previous.get(file)
        previous[file] = j
        if i is None:
            continue
        start, stop = stamps[i], stamps[j]
        balance = timed[i]["cash_balance_after"]
        if (
            j != i + 1
            or counts[start] > 1
            or counts[stop] > 1
            or bisect_left(moves, start) < bisect_right(moves, stop)
            or bisect_left(undated, start.date()) < bisect_right(undated, stop.date())
            or balance is None
            or end["cash_balance_after"] is None
            or end["net_amount"] is None
        ):
            uncertain = True
            continue
        if abs(end["cash_balance_after"] - balance - end["net_amount"]) > CHAIN_TOLERANCE:
            breaks += 1
    if unbound:
        return breaks, "资金连续性不可核。同批成交无法唯一关联原文件，请核实对应交割单。"
    if uncertain:
        return breaks, "资金连续性不可核。请补全各笔成交和流水的时刻、发生金额及末余额。"
    return breaks, None


def compare(
    conn: Connection, account: uuid.UUID, snapshot: uuid.UUID, pending: uuid.UUID | None
) -> tuple[list[pf.ReconItem], list[pf.ReconItem]] | None:
    """Return confirmed differences and unverified dimensions, or no ledger."""
    params = {"a": account, "s": snapshot, "pending": pending}
    snap = conn.execute(
        text("""
        SELECT s.as_of,s.cash_balance,s.currency,a.base_currency,a.user_id,
               b.file_findings,b.snapshot_as_of,b.created_at AS uploaded,s.created_at
          FROM app.broker_position_snapshots s JOIN app.accounts a ON a.id=s.account_id
          JOIN app.import_batches b ON b.id=s.import_batch_id AND b.user_id=a.user_id
            AND b.account_id=a.id AND b.kind='positions' AND b.reverted_at IS NULL
            AND (b.status='committed' OR (b.id=:pending AND b.status='previewed'))
         WHERE s.id=:s AND s.account_id=:a
    """),
        params,
    ).one_or_none()
    if snap is None:
        raise AppError(ErrorCode.NOT_FOUND)
    openings = conn.execute(
        select(opening_positions).where(opening_positions.c.account_id == account)
    ).all()
    # The confirming transaction already wrote its rows but has not yet marked
    # its batch committed. No other previewed batch is eligible.
    params["u"] = snap.user_id
    trades = (
        conn.execute(
            text("""
        WITH sources AS (
          SELECT r.batch_id,r.committed_trade_id,min(r.row_no) AS row_no,
                 min(f.id::text) AS file_id
            FROM app.import_rows r JOIN app.import_batches b ON b.id=r.batch_id
            LEFT JOIN app.import_files f ON f.id=r.file_id AND f.batch_id=b.id
           WHERE b.account_id=:a AND b.user_id=:u AND r.kind='trade'
             AND r.committed_trade_id IS NOT NULL AND r.status IN ('ok','warning')
           GROUP BY r.batch_id,r.committed_trade_id HAVING count(*)=1)
        SELECT t.trade_date,t.traded_at,t.security_code,t.side,t.quantity,t.amount,t.price,
               t.commission,t.stamp_tax,t.transfer_fee,t.other_fee,t.net_amount,t.cash_balance_after,
               t.user_id=:u AND (t.import_batch_id IS NULL OR b.id IS NOT NULL) AS owned,
               t.import_batch_id,s.file_id AS receipt_file
          FROM app.trades t LEFT JOIN app.import_batches b ON b.id=t.import_batch_id
            AND b.account_id=:a AND b.user_id=:u AND b.kind='trades' AND b.reverted_at IS NULL
            AND (b.status='committed' OR (b.id=:pending AND b.status='previewed'))
          LEFT JOIN sources s ON s.batch_id=b.id AND s.committed_trade_id=t.id
            AND s.row_no=t.import_row_no
         WHERE t.account_id=:a AND t.voided_at IS NULL
    """),
            params,
        )
        .mappings()
        .all()
    )
    events = conn.execute(
        text("""
        SELECT e.occurred_on,e.kind,e.security_code,e.quantity,e.amount,
               e.import_batch_id IS NULL OR b.id IS NOT NULL AS owned,
               (SELECT CASE WHEN count(*)=1 THEN max(r.normalized->>'trade_time') END
                  FROM app.import_rows r WHERE r.committed_event_id=e.id AND r.batch_id=b.id
                    AND r.kind='event') AS clock
          FROM app.account_events e LEFT JOIN app.import_batches b ON b.id=e.import_batch_id
            AND b.account_id=:a AND b.user_id=:u AND b.kind='trades' AND b.reverted_at IS NULL
            AND (b.status='committed' OR (b.id=:pending AND b.status='previewed'))
         WHERE e.account_id=:a
    """),
        params,
    ).all()
    if not (openings or trades or events):
        return None
    if (
        snap.as_of is None
        or snap.as_of > snap.created_at
        or (snap.snapshot_as_of is None and snap.as_of >= snap.uploaded)
        or (snap.snapshot_as_of is not None and snap.snapshot_as_of != snap.as_of)
        or any(f["code"] == "IMPORT_SNAPSHOT_AS_OF_ASSUMED" for f in snap.file_findings or [])
    ):
        note = "快照业务时点不可核。请补充标明真实导出时刻的券商快照。"
        return [], [_unknown("quantity_mismatch", note), _unknown("cash_gap", note)]
    cut = snap.as_of.astimezone(BEIJING)
    entries: list[pf.LedgerEntry] = []
    fills: list[RowMapping] = []
    changes: list[tuple[dt.date, dt.datetime | None]] = []
    qty_missing: dict[str, str] = {}
    cost_missing: dict[str, str] = {}
    cash_missing: str | None = None
    timing = "业务时点不可核。请补充可区分成交或事件与快照先后的时刻。"
    for o in openings:
        if o.as_of_date > cut.date():
            continue
        if o.as_of_date == cut.date():
            qty_missing[o.security_code] = "期初与快照同日，数量不可核。请确认期初生效时间。"
        if o.cost_price is None:
            cost_missing[o.security_code] = "成本不可核。请补全期初成本价。"
        entries.append(
            pf.LedgerEntry(
                o.as_of_date,
                "",
                0,
                o.security_code,
                o.quantity,
                -(o.cost_price or ZERO) * o.quantity,
            )
        )
    for t in trades:
        before = _before(t["trade_date"], t["traded_at"], cut)
        if before is False:
            continue
        if not t["owned"]:
            raise AppError(ErrorCode.INVALID_STATE_TRANSITION)
        if before is None:
            qty_missing[t["security_code"]] = timing
            cash_missing = timing
            changes.append((t["trade_date"], t["traded_at"]))
            continue
        fills.append(t)
        entries.append(trade_entry(t))
    for e in events:
        at = _stamp(e.occurred_on, e.clock)
        before = _before(e.occurred_on, at, cut)
        if before is False:
            continue
        if not e.owned:
            raise AppError(ErrorCode.INVALID_STATE_TRANSITION)
        if e.amount != ZERO:
            changes.append((e.occurred_on, at))
        if not e.security_code:
            continue
        affects_qty = e.kind in pf.QTY_IN_EVENTS | pf.QTY_OUT_EVENTS
        if affects_qty and e.quantity is None:
            qty_missing[e.security_code] = "数量不可核。请补全送转、配股或转托管数量。"
        if before is None:
            (qty_missing if affects_qty else cost_missing)[e.security_code] = timing
        else:
            entries.append(
                pf.LedgerEntry(
                    e.occurred_on,
                    e.clock or "~",
                    2,
                    e.security_code,
                    pf.event_qty(e.kind, e.quantity),
                    e.amount or ZERO,
                )
            )
    for m in conn.execute(
        text("""
        SELECT m.occurred_at,m.import_batch_id,
          (SELECT CASE WHEN count(*)=1 THEN max(r.normalized->>'occurred_time') END
             FROM app.import_rows r JOIN app.import_batches b ON b.id=r.batch_id
             WHERE b.account_id=:a AND b.user_id=:u AND b.kind='cash_movements'
               AND b.status='committed' AND b.reverted_at IS NULL AND b.id=m.import_batch_id
               AND r.dedup_key=m.dedup_key AND r.kind='cash_movement') AS clock
          FROM app.cash_movements m WHERE m.account_id=:a
    """),
        params,
    ):
        local = m.occurred_at.astimezone(BEIJING)
        date = local.date()
        # The importer stores midnight when the original clock is absent.
        stamp = local
        if m.import_batch_id is not None and local.time() == dt.time.min:
            stamp = local if _stamp(date, m.clock) == local else None
        changes.append((date, stamp))
    ours_cash, reason = _cash(fills, changes, cut)
    cash_missing = cash_missing or reason
    if snap.cash_balance is None:
        cash_missing = "现金不可核。请补充券商快照的现金余额。"
    different_currency = snap.base_currency != "CNY" or snap.currency not in (None, "CNY")
    if different_currency:
        cash_missing = "币种不可核。请补充同账户人民币快照。"

    broker: dict[str, tuple[Decimal, Decimal | None]] = {}
    b = broker_position_snapshot_items.c
    for it in conn.execute(
        select(b.security_code, b.quantity, b.broker_cost_price).where(b.snapshot_id == snapshot)
    ):
        code = it.security_code
        if it.quantity is None or it.quantity < 0:
            qty_missing[code] = "数量不可核。请补充含完整证券数量的券商快照。"
            continue
        prev_qty, prev_cost = broker.get(code, (ZERO, None))
        if it.quantity and (
            it.broker_cost_price is None or (prev_qty and prev_cost != it.broker_cost_price)
        ):
            cost_missing[code] = "成本不可核。请确认券商快照中的成本价。"
        if different_currency:
            cost_missing[code] = "成本币种不可核。请补充同账户人民币快照。"
        broker[code] = (prev_qty + it.quantity, it.broker_cost_price if it.quantity else prev_cost)
    if not entries and not qty_missing:
        # Activity strictly after the statement cannot prove an earlier empty account.
        return [], [
            _unknown("quantity_mismatch", "持仓不可核。请补充快照前的期初或成交。"),
            _unknown("cash_gap", cash_missing or timing),
        ]
    running: dict[str, Decimal] = defaultdict(Decimal)
    intraday: dict[tuple[dt.date, str], list[pf.LedgerEntry]] = defaultdict(list)
    for entry in sorted(entries, key=lambda x: (x.day, x.time, x.order)):
        running[entry.code] += entry.qty
        if running[entry.code] < 0:
            qty_missing[entry.code] = "数量不可核。卖出或转出超出已知持仓，请补全期初与流水。"
        if entry.order:
            intraday[entry.day, entry.code].append(entry)
    # Closing and reopening resets the diluted cost. Quantity alone cannot
    # determine that cost when a sale and another change cannot be ordered.
    for (_, code), group in intraday.items():
        clocks = {e.time for e in group}
        if (
            len(group) > 1
            and any(e.qty < 0 for e in group)
            and (clocks & {"", "~"} or len(clocks) < len(group))
        ):
            cost_missing[code] = "成本不可核。请补充可区分卖出和其他持仓变动先后的时刻。"
    lots = pf.replay(entries)
    pending_items = []
    for code, reason_qty in sorted(qty_missing.items()):
        lots.pop(code, None)
        broker.pop(code, None)
        pending_items.append(_unknown("quantity_mismatch", reason_qty, code))
    for code, reason_cost in sorted(cost_missing.items()):
        if code in broker and code in lots and broker[code][0] == lots[code].qty > 0:
            broker[code] = (broker[code][0], None)
            pending_items.append(_unknown("cost_differs", reason_cost, code))
    if cash_missing:
        ours_cash = None
        pending_items.append(_unknown("cash_gap", cash_missing))
    breaks, chain_reason = _chain(fills, changes)
    if chain_reason:
        pending_items.append(_unknown("cash_chain_break", chain_reason))
    verified = pf.reconcile(
        lots,
        broker,
        ours_cash=ours_cash,
        broker_cash=snap.cash_balance,
        chain_breaks=breaks,
    )
    return verified, pending_items
