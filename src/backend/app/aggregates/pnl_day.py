"""Account-level daily P&L and aggregate data status."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from zoneinfo import ZoneInfo

from psycopg.errors import UndefinedTable
from sqlalchemy import Connection, Date, cast, func, select
from sqlalchemy.exc import ProgrammingError

from app.aggregates.models import Gap
from app.db.tables.accounts import (
    account_events,
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    import_batches,
)
from app.db.tables.market import daily_bars
from app.importing.pipeline import live_snapshots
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
    return dict(
        conn.execute(
            select(v.code, v.close).where(
                v.code.in_(sorted(codes)),
                v.trade_date == base_day,
                v.adj_type == "none",
                v.source == "mairui",
                v.source_licence_id == licence_id,
                v.is_suspended.is_(False),
                *(v[field].is_not(None) for field in ("open", "high", "low", "close")),
                v.fetched_at >= dt.datetime.combine(base_day, dt.time(15), BEIJING),
                v.fetched_at <= now,
            )
        ).all()
    )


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
    local_at = func.timezone("Asia/Shanghai", func.coalesce(s.as_of, s.created_at))
    snap = conn.execute(
        live_snapshots(account_id)
        .where(cast(local_at, Date) == base_day)
        .order_by(s.version_no.desc())
        .limit(1)
    ).first()
    if snap is None or snap.cash_balance is None:
        message = "缺少上一交易日持仓快照。" if snap is None else "上一交易日持仓快照缺少现金余额。"
        return _missing(gaps, _gap(message, GapReason.USER_INPUT_MISSING))

    i = broker_position_snapshot_items.c
    holdings = []
    for code, quantity in conn.execute(
        select(i.security_code, i.quantity).where(i.snapshot_id == snap.id)
    ):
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


def _read_optional_table[T](conn: Connection, read: Callable[[], T]) -> T | None:
    try:
        with conn.begin_nested():
            return read()
    except (ProgrammingError, UndefinedTable) as exc:
        error = exc.orig if isinstance(exc, ProgrammingError) else exc
        if "42P01" not in (getattr(error, "sqlstate", None), getattr(error, "pgcode", None)):
            raise
        return None


def cash_journal_covered(conn: Connection, account_id: uuid.UUID, trade_date: dt.date) -> bool:
    b = import_batches.c
    query = select(b.id).where(
        b.account_id == account_id,
        b.status == "committed",
        b.reverted_at.is_(None),
        b.kind == "cash_movements",
    )
    return _read_optional_table(conn, lambda: conn.execute(query.limit(1)).first()) is not None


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
    events = conn.execute(
        select(e.kind, e.security_code, e.quantity).where(
            e.account_id == account_id, e.occurred_on == trade_date
        )
    ).all()
    if any(kind in {"bonus_share", "rights"} for kind, *_ in events):
        return _missing(gaps, _gap("当日有送股或配股，持仓数量与昨收口径不可比。"))
    transfers: list[tuple[str, Decimal]] = []
    for kind, code, quantity in events:
        if kind not in {"transfer_in", "transfer_out"}:
            continue
        if not code or quantity is None:
            return _missing(
                gaps, _gap("当日转托管缺少证券代码或数量。", GapReason.USER_INPUT_MISSING)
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
        transfer_value = sum(
            (quantity * Decimal(closes[code]) for code, quantity in transfers), ZERO
        )

    c = cash_movements.c
    local_day = cast(func.timezone("Asia/Shanghai", c.occurred_at), Date)
    query = select(c.kind, c.amount).where(
        c.account_id == account_id, local_day == trade_date, c.kind.in_(("deposit", "withdraw"))
    )
    movements = _read_optional_table(conn, lambda: conn.execute(query).all())
    if movements is None:
        return _missing(gaps, _gap("银证流水表不可用。"))
    if not movements and not cash_journal_covered(conn, account_id, trade_date):
        return _missing(gaps, _gap("缺少当日银证流水覆盖。", GapReason.USER_INPUT_MISSING))
    return transfer_value + sum(
        (abs(amount) * (1 if kind == "deposit" else -1) for kind, amount in movements), ZERO
    )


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
        return None, gaps[0] if gaps else _gap("缺少当日资金流。")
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
