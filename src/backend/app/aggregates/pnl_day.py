"""Account-level daily P&L and aggregate data status."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from zoneinfo import ZoneInfo

from psycopg.errors import UndefinedColumn, UndefinedTable
from sqlalchemy import Connection, Date, and_, cast, column, func, literal_column, select
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.sql.elements import ColumnElement

from app.aggregates.models import Gap
from app.db.tables.accounts import (
    account_events,
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    import_batches,
    trades,
)
from app.db.tables.licences import user_data_licence_status as licence_status
from app.db.tables.market import daily_bars
from app.importing.account_evidence import unverified_same_time_cash
from app.importing.pipeline import live_snapshots
from app.marketdata.daily_finality import final_daily_bar_clause
from app.schemas.enums import DataStatus, GapReason

BEIJING = ZoneInfo("Asia/Shanghai")
ZERO = Decimal(0)


def compute_pnl_day(
    now_total: Decimal | None, base_total: Decimal | None, net_flow: Decimal | None
) -> Decimal | None:
    if now_total is None or base_total is None or net_flow is None:
        return None
    return now_total - base_total - net_flow


def _gap(message: str, reason: GapReason = GapReason.NO_SOURCE) -> Gap:
    return Gap(key="account.pnl_day", reason=reason, message=message)


def _missing(gaps: list[Gap] | None, detail: Gap) -> Decimal | None:
    if gaps is not None:
        gaps.append(detail)
    return None


def _read_base_closes(
    conn: Connection, codes: set[str], base_day: dt.date, licence_id: uuid.UUID, now: dt.datetime
) -> dict[str, Decimal]:
    v = daily_bars.c
    query = select(v.code, v.close).where(
        v.code.in_(sorted(codes)),
        v.trade_date == base_day,
        v.adj_type == "none",
        v.source == "mairui",
        v.source_licence_id == licence_id,
        v.is_suspended.is_(False),
        *(v[field].is_not(None) for field in ("open", "high", "low", "close")),
        v.close > 0,
        v.close < Decimal("Infinity"),
        final_daily_bar_clause(v.trade_date, v.fetched_at),
        v.fetched_at <= now,
    )
    return dict(conn.execute(query).all())


def read_base_total(
    conn: Connection,
    account_id: uuid.UUID,
    base_day: dt.date,
    licence_id: uuid.UUID | None,
    now: dt.datetime,
    *,
    gaps: list[Gap] | None = None,
) -> Decimal | None:
    if licence_id is None:
        return _missing(gaps, _gap("本人数据证书不可用，无法读取上一交易日收盘价。"))
    s = broker_position_snapshots.c
    b = import_batches.c
    a, lic = accounts.c, licence_status.c
    # The caller resolved the active licence. Bind the snapshot and its import
    # to that same owner, including for cash-only accounts with no market rows.
    owner = (
        select(a.user_id)
        .select_from(accounts.join(licence_status, lic.user_id == a.user_id))
        .where(a.id == account_id, lic.id == licence_id, lic.created_at <= now)
        .scalar_subquery()
    )
    close = dt.datetime.combine(base_day, dt.time(15), BEIJING)
    end = dt.datetime.combine(base_day + dt.timedelta(days=1), dt.time.min, BEIJING)
    t, m, e = trades.c, cash_movements.c, account_events.c
    later_trade = (
        select(t.id)
        .where(
            t.account_id == account_id,
            t.trade_date == base_day,
            t.created_at <= now,
            (t.voided_at.is_(None) | (t.voided_at > now)),
            t.traded_at.is_(None) | (t.traded_at >= s.as_of),
        )
        .exists()
    )
    # Manual cash movements have no separate creation instant. A conflicting
    # later business movement makes this snapshot insufficient as proof.
    mb = import_batches.alias("movement_batch")
    visible_batch = select(mb.c.id).where(
        mb.c.account_id == account_id,
        mb.c.user_id == owner,
        mb.c.status == "committed",
        mb.c.committed_at <= now,
        mb.c.reverted_at.is_(None),
    )
    later_cash = (
        select(m.id)
        .where(
            m.account_id == account_id,
            m.occurred_at > s.as_of,
            m.occurred_at < end,
            m.import_batch_id.is_(None) | m.import_batch_id.in_(visible_batch),
        )
        .exists()
    )
    # An event with a date but no intraday business time cannot be reliably
    # ordered against a same-day snapshot; there is no ledger replay here.
    unordered_event = (
        select(e.id)
        .where(
            e.account_id == account_id,
            e.occurred_on == base_day,
            e.import_batch_id.is_(None) | e.import_batch_id.in_(visible_batch),
        )
        .exists()
    )
    assumed: ColumnElement[object] = literal_column(
        """'[{"code":"IMPORT_SNAPSHOT_AS_OF_ASSUMED"}]'::jsonb"""
    )
    local_at = func.timezone("Asia/Shanghai", s.as_of)
    snap = conn.execute(
        live_snapshots(account_id)
        .where(
            cast(local_at, Date) == base_day,
            s.as_of >= close,
            # The importer substitutes batch.created_at for undeclared snapshot
            # times and records the assumption. Upload time cannot prove a close.
            b.file_findings.contains(assumed).is_not(True),
            (b.snapshot_as_of == s.as_of) | (b.snapshot_as_of.is_(None) & (s.as_of < b.created_at)),
            ~later_trade,
            ~later_cash,
            ~unverified_same_time_cash(account_id, s.as_of, s.cash_balance, now),
            ~unordered_event,
            s.as_of <= s.created_at,
            s.as_of <= b.committed_at,
            s.created_at <= now,
            s.as_of <= now,
            b.account_id == account_id,
            b.user_id == owner,
            b.kind == "positions",
            b.created_at <= now,
            b.committed_at <= now,
            b.reverted_at.is_(None),
        )
        .order_by(s.as_of.desc(), s.version_no.desc())
        .limit(1)
    ).first()
    if snap is None or snap.cash_balance is None:
        message = "缺少上一交易日持仓快照。" if snap is None else "上一交易日持仓快照缺少现金余额。"
        return _missing(gaps, _gap(message, GapReason.USER_INPUT_MISSING))

    i = broker_position_snapshot_items.c
    query = select(i.security_code, i.quantity).where(i.snapshot_id == snap.id)
    holdings = []
    for code, quantity in conn.execute(query):
        if quantity is None:
            return _missing(gaps, _gap("基准快照缺少持仓数量。", GapReason.USER_INPUT_MISSING))
        if quantity > 0:
            holdings.append((code, Decimal(quantity)))
    cash = Decimal(snap.cash_balance)
    if not holdings:
        return cash

    closes = _read_base_closes(conn, {code for code, _ in holdings}, base_day, licence_id, now)
    if any(code not in closes for code, _ in holdings):
        return _missing(gaps, _gap("部分持仓缺少上一交易日的合格收盘价。"))
    return cash + sum((qty * Decimal(closes[code]) for code, qty in holdings), ZERO)


def _read_optional_table[T](
    conn: Connection, read: Callable[[], T], states: tuple[str, ...]
) -> T | None:
    try:
        with conn.begin_nested():
            return read()
    except (ProgrammingError, UndefinedTable, UndefinedColumn) as exc:
        error = exc.orig if isinstance(exc, ProgrammingError) else exc
        if (getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)) not in states:
            raise
        return None


def _active_cash_batch() -> ColumnElement[bool]:
    b = import_batches.c
    return and_(b.status == "committed", b.reverted_at.is_(None), b.kind == "cash_movements")


def cash_journal_covered(
    conn: Connection, account_id: uuid.UUID, base_day: dt.date, trade_date: dt.date
) -> bool:
    start, end = column("coverage_from", Date), column("coverage_to", Date)
    account = import_batches.c.account_id == account_id
    query = select(start, end).where(
        account, _active_cash_batch(), start <= trade_date, end > base_day
    )
    rows = _read_optional_table(conn, lambda: conn.execute(query).all(), ("42P01", "42703")) or ()
    covered_through = base_day
    for first, last in sorted((lo, hi) for lo, hi in rows if lo is not None and hi is not None):
        if (first - covered_through).days > 1:
            break
        covered_through = max(covered_through, last)
    return covered_through >= trade_date


def read_net_flow(
    conn: Connection,
    account_id: uuid.UUID,
    trade_date: dt.date,
    base_day: dt.date,
    licence_id: uuid.UUID | None,
    now: dt.datetime,
    *,
    gaps: list[Gap] | None = None,
) -> Decimal | None:
    e = account_events.c
    event_query = select(e.kind, e.security_code, e.quantity).where(
        e.account_id == account_id, e.occurred_on > base_day, e.occurred_on <= trade_date
    )
    events = conn.execute(event_query).all()
    if any(kind in {"bonus_share", "rights"} for kind, *_ in events):
        return _missing(gaps, _gap("窗口内有送股或配股，持仓数量与昨收口径不可比。"))
    transfers: list[tuple[str, Decimal]] = []
    for kind, code, quantity in events:
        if kind not in {"transfer_in", "transfer_out"}:
            continue
        if not code or quantity is None:
            return _missing(
                gaps, _gap("窗口内转托管缺少证券代码或数量。", GapReason.USER_INPUT_MISSING)
            )
        magnitude = abs(Decimal(quantity))
        transfers.append((code, magnitude if kind == "transfer_in" else -magnitude))
    transfer_value = ZERO
    if transfers:
        if licence_id is None:
            return _missing(
                gaps,
                _gap("本人数据证书不可用，无法对转托管计价。", GapReason.DATA_LICENCE_UNAVAILABLE),
            )
        closes = _read_base_closes(conn, {code for code, _ in transfers}, base_day, licence_id, now)
        if any(code not in closes for code, _ in transfers):
            return _missing(gaps, _gap("部分转托管证券缺少上一交易日的合格收盘价。"))
        transfer_value = sum((qty * Decimal(closes[code]) for code, qty in transfers), ZERO)

    if not cash_journal_covered(conn, account_id, base_day, trade_date):
        return _missing(gaps, _gap("缺少窗口内完整银证流水覆盖。", GapReason.USER_INPUT_MISSING))
    c, b = cash_movements.c, import_batches.c
    batch_id: ColumnElement[uuid.UUID] = literal_column("app.cash_movements.import_batch_id")
    dedup_key: ColumnElement[str | None] = literal_column("app.cash_movements.dedup_key")
    batch_join = and_(b.id == batch_id, b.account_id == account_id, _active_cash_batch())
    query = select(c.kind, c.amount, dedup_key).join(import_batches, batch_join)
    local_day = cast(func.timezone("Asia/Shanghai", c.occurred_at), Date)
    query = query.where(c.account_id == account_id, local_day > base_day, local_day <= trade_date)
    query = query.where(c.kind.in_(("deposit", "withdraw")))
    movements = _read_optional_table(conn, lambda: conn.execute(query).all(), ("42P01", "42703"))
    if movements is None:
        return _missing(gaps, _gap("银证流水表不可用。"))
    seen: set[str] = set()
    cash_flow = ZERO
    for kind, amount, key in movements:
        if key in seen:
            continue
        if key is not None:
            seen.add(key)
        cash_flow += abs(amount) if kind == "deposit" else -abs(amount)
    return transfer_value + cash_flow


def account_pnl_day(
    conn: Connection,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    trade_date: dt.date,
    now: dt.datetime,
    cash: Decimal | None,
    positions: Sequence[tuple[Decimal, dt.datetime | None]],
    previous_open_day: Callable[[Connection, dt.date], dt.date | None],
) -> tuple[Decimal | None, Gap | None]:
    from app.marketdata.daily_snapshot import active_licence_id

    if cash is None:
        return None, _gap("缺少当前现金余额。", GapReason.USER_INPUT_MISSING)
    if any(
        at is None or at.tzinfo is None or at.astimezone(BEIJING).date() != trade_date
        for _, at in positions
    ):
        return None, _gap("部分持仓缺少当日现价。")
    base_day = previous_open_day(conn, trade_date)
    if base_day is None:
        return None, _gap("交易日历缺少严格上一交易日。")
    licence = active_licence_id(conn, user_id, now)
    if licence is None:
        return None, _gap(
            "本人数据证书不可用，无法读取上一交易日收盘价。", GapReason.DATA_LICENCE_UNAVAILABLE
        )
    gaps: list[Gap] = []
    base_total = read_base_total(conn, account_id, base_day, licence, now, gaps=gaps)
    if base_total is None:
        return None, gaps[0] if gaps else _gap("缺少上一交易日资产基准。")
    net_flow = read_net_flow(conn, account_id, trade_date, base_day, licence, now, gaps=gaps)
    if net_flow is None:
        return None, gaps[0] if gaps else _gap("缺少窗口内资金流。")
    now_total = cash + sum((value for value, _ in positions), ZERO)
    return compute_pnl_day(now_total, base_total, net_flow), None


def account_status(
    has_positions: bool,
    cash_known: bool,
    gaps: Iterable[Gap],
    oldest_price: dt.datetime | None = None,
    latest_close: dt.datetime | None = None,
) -> DataStatus:
    if not has_positions and not cash_known:
        return DataStatus.UNAVAILABLE
    if any(item.key != "exposure.sector" for item in gaps):
        return DataStatus.PARTIAL
    if oldest_price is not None and latest_close is not None and oldest_price < latest_close:
        return DataStatus.STALE
    return DataStatus.FRESH


def rollup_status(
    account: DataStatus | None, rows: Sequence[DataStatus], gaps: Iterable[Gap]
) -> DataStatus:
    if DataStatus.UNAVAILABLE in rows:
        return DataStatus.PARTIAL
    statuses = [*rows, account] if account is not None else rows
    if not statuses:
        return DataStatus.FRESH
    if all(status is DataStatus.UNAVAILABLE for status in statuses):
        return DataStatus.UNAVAILABLE
    if (
        DataStatus.PARTIAL in statuses
        or DataStatus.UNAVAILABLE in statuses
        or any(item.key != "exposure.sector" for item in gaps)
    ):
        return DataStatus.PARTIAL
    return DataStatus.STALE if DataStatus.STALE in statuses else DataStatus.FRESH
