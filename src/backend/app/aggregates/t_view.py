"""/today 持仓行的做 T 视图 t_view（契约 docs/T-A146=1fe3ab9 intraday-bars.md §3.7、§3.8）。

分时指标取本人有效证书的最高可见修订。当日可用盘中值，量比分母只取完整定稿日。
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Literal, NamedTuple

from sqlalchemy import ColumnElement, Connection, Time, and_, case, cast, exists, func, or_, select
from sqlalchemy.sql import Subquery

from app.aggregates import models
from app.api.v1.portfolio import (
    INFERRED_SELLABLE,
    SNAPSHOT_TPLUS_CUTOFF,
    _has_ledger,
    snapshot_stale_message,
)
from app.db.base import MONEY_MAX as MINUTE_FIELD_MAX
from app.db.tables.accounts import (
    broker_position_snapshot_items,
    broker_position_snapshots,
    trades,
)
from app.db.tables.market import minute_bars, trading_calendar
from app.importing.pipeline import live_snapshots
from app.marketdata.daily_finality import effective_daily_bars
from app.marketdata.minute_units import (
    UNIT_PENDING,
    checked_turnover,
    factor_counts,
    pick_factor,
    share_factor,
)
from app.schemas.enums import DataStatus, GapReason, SecurityType

logger = logging.getLogger(__name__)

BEIJING = dt.timezone(dt.timedelta(hours=8))
# 连续竞价时段（§3.7⑤⑥、§3.8 的 N 表）
OPEN = dt.time(9, 30)
MORNING_END = dt.time(11, 30)
AFTERNOON_START = dt.time(13, 0)
CLOSE = dt.time(15, 0)
# §3.8：过去 5 个有成交交易日、每日 240 分钟（T-R58 惯例口径，未经检验）
HISTORY_DAYS = 5
DAY_MINUTES = 240
NO_TRADES = "今日无成交"


class MinuteShortfall(NamedTuple):
    day: dt.date
    absent: int
    provisional: int
    invalid: int


class History(NamedTuple):
    volumes: tuple[Decimal | None, ...]
    missing: tuple[tuple[dt.date, int], ...] = ()
    details: tuple[MinuteShortfall, ...] = ()
    reference_days: tuple[dt.date, ...] = ()


def _history_gap(details: tuple[MinuteShortfall, ...]) -> models.Gap:
    pending_only = all(not row.absent and not row.invalid for row in details)
    if pending_only and all(row.provisional == DAY_MINUTES for row in details):
        days = sorted(row.day for row in details)
        period = str(days[0]) if len(days) == 1 else f"{days[0]} 至 {days[-1]}"
        message = f"量比待定稿，{period} 的 {len(days)} 个交易日均已收到 {DAY_MINUTES} 根"
    else:
        dates = []
        for row in details:
            counts = (
                ("缺", row.absent),
                ("已到待定稿", row.provisional),
                ("数值或时点无效", row.invalid),
            )
            issues = "、".join(f"{label} {n} 根" for label, n in counts if n)
            dates.append(f"{row.day} {issues}")
        message = "量比所需历史分时 " + "，".join(dates)
    return models.Gap(
        key="t_view.volume_ratio", message=message,
        reason=GapReason.NOT_YET_PUBLISHED if pending_only else GapReason.NO_SOURCE,
    )


def minutes_elapsed(as_of: dt.datetime) -> int:
    """按北京时间累计交易分钟，忽略秒；出处 intraday-bars.md §3.8。"""
    local = as_of.astimezone(BEIJING)
    minute = local.hour * 60 + local.minute
    opening = OPEN.hour * 60 + OPEN.minute
    morning_end = MORNING_END.hour * 60 + MORNING_END.minute
    afternoon_start = AFTERNOON_START.hour * 60 + AFTERNOON_START.minute
    closing = CLOSE.hour * 60 + CLOSE.minute
    if minute <= opening:
        return 0
    if minute <= morning_end:
        return minute - opening
    if minute <= afternoon_start:
        return morning_end - opening
    if minute <= closing:
        return morning_end - opening + minute - afternoon_start
    return DAY_MINUTES


def volume_ratio(
    today_volume: Decimal | None,
    n: int,
    history: Sequence[Decimal | None],
    *,
    missing: Sequence[tuple[dt.date, int]] = (),
) -> tuple[str | None, str | None]:
    """计算五日每分钟均量的量比及缺口；出处 intraday-bars.md §3.8。"""
    if len(history) < HISTORY_DAYS:
        return None, "历史分时不足 5 个交易日"
    if missing:
        dates = "、".join(f"{day.isoformat()} 共 {count} 根" for day, count in missing)
        return None, f"历史分时缺 {dates}"
    if today_volume is None:
        return None, UNIT_PENDING
    v5 = Decimal(0)
    for volume in history[:HISTORY_DAYS]:
        if volume is None:
            return None, UNIT_PENDING
        v5 += volume
    if v5 == 0:
        return None, "历史 5 日无成交"
    if today_volume == 0 or n <= 0:
        return None, NO_TRADES
    # 等价于 (V今 ÷ N) ÷ (V5 ÷ 1200)；合成一次除法，避免中间结果先被截到 28 位影响 HALF_UP 边界
    with localcontext() as ctx:
        ctx.prec = 50
        ratio = today_volume * (HISTORY_DAYS * DAY_MINUTES) / (Decimal(n) * v5)
        return format(ratio.quantize(Decimal("0.01"), ROUND_HALF_UP), "f"), None


def clamp_sellable(
    base_qty: Decimal, sold_today: Decimal, holding_sellable: Decimal | None
) -> tuple[Decimal, bool]:
    """限制可卖量并标记原始数量异常；出处 intraday-bars.md §3.7④。"""
    remaining = base_qty - sold_today
    raw = holding_sellable if holding_sellable is not None else remaining
    return max(Decimal(0), min(remaining, raw)), raw > base_qty or raw < 0


class Bar(NamedTuple):
    ts: dt.datetime
    close: Decimal
    volume: Decimal
    amount: Decimal
    unit_pending: bool = False
    is_final: bool = True
    incomplete: bool = False
    at_storage_limit: bool = False


@dataclass(frozen=True)
class Thresholds:
    dev_pct: Decimal
    volume_ratio: Decimal
    validated: bool


# §3.7③ 契约不写数值，等 T-R58 复测，未验证不下发也不出信号。
THRESHOLDS: Thresholds | None = None


def build(
    *,
    code: str,
    security_type: SecurityType | None,
    base_qty: Decimal,
    sold_today: Decimal,
    holding_sellable: Decimal | None,
    bars: Sequence[Bar],
    history: History | Sequence[Decimal | None],
    now: dt.datetime,
    trading_day: bool,
    scheduled: bool,
    interval_s: int,
    thresholds: Thresholds | None,
    base_source: Literal["ledger", "snapshot"] = "ledger",
    snapshot_as_of: dt.datetime | None = None,
    sellable_known: bool = True,
    previous_open: dt.date | None = None,
    snapshot_at: dt.datetime | None = None,
    licence_available: bool = True,
    opening_auction_hint: str | None = None,
) -> models.TView:
    local_time = now.astimezone(BEIJING).time()
    if security_type is not SecurityType.STOCK:
        key, message = "t_view.security_type", "不适用：该品种暂不提供做 T 视图。"
    elif base_qty <= 0:
        key, message = "t_view.base_qty", "不适用：昨日无底仓。"
    elif not trading_day:
        key, message = "t_view.session", "今日休市。"
    elif local_time < OPEN:
        key, message = "t_view.session", "开盘后显示。"
    else:
        key, message = "", ""
    if key:
        return models.TView(
            vwap=None,
            dev_pct=None,
            volume_ratio=None,
            base_qty=None,
            sellable_qty=None,
            as_of=None,
            data_status=DataStatus.UNAVAILABLE,
            gaps=[models.Gap(key=key, reason=GapReason.NOT_APPLICABLE, message=message)],
        )

    gaps: list[models.Gap] = []
    snapshot_preopen = (
        snapshot_as_of is not None
        and snapshot_as_of.tzinfo is not None
        and snapshot_as_of.astimezone(BEIJING)
        < dt.datetime.combine(now.astimezone(BEIJING).date(), SNAPSHOT_TPLUS_CUTOFF, BEIJING)
    )
    stale_message = snapshot_stale_message(snapshot_at or snapshot_as_of, previous_open)
    if base_source == "snapshot" and stale_message:
        gaps.append(
            models.Gap(
                key="t_view.base_qty", reason=GapReason.USER_INPUT_MISSING, message=stale_message
            )
        )
    if base_source == "snapshot" and not snapshot_preopen:
        gaps.append(
            models.Gap(
                key="t_view.base_qty",
                reason=GapReason.USER_INPUT_MISSING,
                message="未导入今日成交流水，底仓按持仓快照计，可能含今日买入",
            )
        )
    sellable_qty = None
    clamped = False
    inferred = base_source == "snapshot" and snapshot_preopen and not sellable_known
    if sellable_known or inferred:
        sellable, clamped = clamp_sellable(base_qty, sold_today, holding_sellable)
        sellable_qty = format(sellable.normalize(), "f")
        if inferred:
            gaps.append(
                models.Gap(
                    key="t_view.sellable_qty",
                    reason=GapReason.USER_INPUT_MISSING,
                    message=INFERRED_SELLABLE,
                )
            )
    else:
        gaps.append(
            models.Gap(
                key="t_view.sellable_qty",
                reason=GapReason.USER_INPUT_MISSING,
                message="持仓快照没有可卖数量，无法核实今日可卖，暂不提供可卖数",
            )
        )
    if clamped:
        gaps.append(
            models.Gap(
                key="t_view.sellable_qty",
                reason=GapReason.UPSTREAM_ERROR,
                message="可卖数量与底仓不一致，已按较小值显示",
            )
        )
        logger.warning("t_view_sellable_exceeds_base:%s", code)
    used = [b for b in bars if b.ts <= now] if licence_available else []
    if not used:
        if licence_available:
            status = DataStatus.PENDING if scheduled else DataStatus.UNAVAILABLE
            minute_gap = models.Gap(
                key="t_view",
                reason=GapReason.NOT_YET_PUBLISHED if scheduled else GapReason.NO_SOURCE,
                message="今日分时拉取中" if scheduled else "今日分时数据未取到",
            )
            gaps.append(minute_gap)
        else:
            status = DataStatus.UNAVAILABLE
            gaps.append(
                models.Gap(
                    key="t_view",
                    reason=GapReason.DATA_LICENCE_UNAVAILABLE,
                    message="本人证书不可用，不计算做 T 指标",
                )
            )
        return models.TView(
            vwap=None,
            dev_pct=None,
            volume_ratio=None,
            base_qty=format(base_qty.normalize(), "f"),
            sellable_qty=sellable_qty,
            as_of=None,
            data_status=status,
            gaps=gaps,
        )

    as_of = used[-1].ts.astimezone(BEIJING)
    if any(b.at_storage_limit for b in used):
        thresholds = None
        gaps.append(models.Gap(
            key="t_view.volume_ratio", reason=GapReason.UPSTREAM_ERROR,
            message="分钟成交量或成交额已达存储上限，量比待核",
        ))
    vwap = dev = vwap_msg = None
    vol: Decimal | None = None
    if any(b.incomplete for b in used):
        vwap_msg = "最新分钟记录缺少计算依据"
    elif any(b.unit_pending for b in used):
        vwap_msg = UNIT_PENDING
    else:
        vol = sum((b.volume for b in used), Decimal(0))
        amt = sum((b.amount for b in used), Decimal(0))
        if vol > 0 and amt > 0:
            vwap_exact = amt / vol
            vwap = format(vwap_exact.quantize(Decimal("0.01"), ROUND_HALF_UP), "f")
            dev = format(
                ((used[-1].close - vwap_exact) / vwap_exact * 100).quantize(
                    Decimal("0.0001"), ROUND_HALF_UP
                ),
                "f",
            )
        else:
            vwap_msg = opening_auction_hint or NO_TRADES
    volumes = history.volumes if isinstance(history, History) else history
    missing = history.missing if isinstance(history, History) else ()
    ratio, ratio_msg = volume_ratio(vol, minutes_elapsed(as_of), volumes, missing=missing)
    if ratio_msg == UNIT_PENDING and vol is None:
        ratio_msg = vwap_msg
    elif ratio_msg == NO_TRADES and opening_auction_hint is not None:
        ratio_msg = opening_auction_hint
    if vwap_msg:
        gaps.append(models.Gap(key="t_view.vwap", reason=GapReason.NO_SOURCE, message=vwap_msg))
    if isinstance(history, History) and history.details:
        gaps.append(_history_gap(history.details))
    elif ratio_msg:
        gaps.append(
            models.Gap(key="t_view.volume_ratio", reason=GapReason.NO_SOURCE, message=ratio_msg)
        )
    if trading_day and local_time >= CLOSE and any(not bar.is_final for bar in used):
        gaps.append(
            models.Gap(
                key="t_view",
                reason=GapReason.NOT_YET_PUBLISHED,
                message="今日分时尚未定稿，数值按盘中数据计算",
            )
        )
    data_status = DataStatus.PARTIAL if gaps else DataStatus.FRESH
    if (
        trading_day
        and (OPEN <= local_time < MORNING_END or AFTERNOON_START <= local_time < CLOSE)
        and as_of < now - dt.timedelta(seconds=2 * interval_s)
    ):
        data_status = DataStatus.STALE
    return models.TView(
        vwap=vwap,
        dev_pct=dev,
        volume_ratio=ratio,
        base_qty=format(base_qty.normalize(), "f"),
        sellable_qty=sellable_qty,
        as_of=as_of,
        data_status=data_status,
        gaps=gaps,
        dev_pct_threshold=format(thresholds.dev_pct, "f")
        if thresholds is not None and thresholds.validated
        else None,
        volume_ratio_threshold=format(thresholds.volume_ratio, "f")
        if thresholds is not None and thresholds.validated
        else None,
    )


def _ranked_minutes(
    code: str, licence: uuid.UUID, now: dt.datetime, *time_filters: ColumnElement[bool]
) -> Subquery:
    bars = minute_bars.c
    # 先在证书可见的版本中排名，调用方再检查最高版的定稿状态和字段。
    position = func.row_number().over(
        partition_by=bars.ts, order_by=(bars.revision.desc(), bars.row_id.desc())
    )
    return (
        select(
            bars.ts,
            bars.open,
            bars.close,
            bars.volume,
            bars.amount,
            bars.low,
            bars.high,
            bars.fetched_at,
            bars.is_final,
            position.label("position"),
        )
        .where(
            bars.code == code,
            bars.source == "mairui",
            bars.source_licence_id == licence,
            bars.fetched_at <= now,
            bars.ts <= now,
            *time_filters,
        )
        .subquery()
    )


def today_bars(
    conn: Connection, code: str, day: dt.date, now: dt.datetime, *, licence: uuid.UUID
) -> list[Bar]:
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    end = start + dt.timedelta(days=1)
    ranked = _ranked_minutes(
        code, licence, now, minute_bars.c.ts >= start, minute_bars.c.ts < end
    )
    query = (
        select(ranked)
        .where(ranked.c.position == 1)
        .order_by(ranked.c.ts)
    )
    visible = list(conn.execute(query))
    if not visible:
        return []
    fetch_cutoff = max(row.fetched_at for row in visible)
    rows = [row for row in visible if row.ts <= fetch_cutoff]
    usable = [
        row for row in rows
        if row.fetched_at >= row.ts and row.is_final is not None
        and row.close is not None and row.close > 0
        and row.volume is not None and row.amount is not None
    ]
    factor = share_factor((row.low, row.high, row.volume, row.amount) for row in rows)
    return [
        Bar(
            ts=row.ts.astimezone(BEIJING),
            close=Decimal(row.close),
            volume=Decimal(row.volume) * (factor or 1),
            amount=Decimal(row.amount),
            unit_pending=factor is None,
            is_final=row.is_final,
            incomplete=len(usable) != len(rows),
            at_storage_limit=max(row.amount, row.volume) >= MINUTE_FIELD_MAX,
        )
        for row in usable
    ]


_HISTORY: dict[tuple[uuid.UUID, str, dt.date], tuple[dt.datetime, History]] = {}


def history_volumes(
    conn: Connection, code: str, day: dt.date, now: dt.datetime, *, licence: uuid.UUID
) -> History:
    """跳过有停牌证据的零量日，选最近五个可见开市日核对定稿分钟完整性。"""
    key = (licence, code, day)
    cached = _HISTORY.get(key)
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    daily, minutes = effective_daily_bars(conn, now).c, minute_bars.c
    if cached is not None and cached[0] <= now:
        since = cached[0]
        revisions = [
            exists().where(
                cols.code == code, cols.source == "mairui", cols.source_licence_id == licence,
                historical, cols.fetched_at > since, cols.fetched_at <= now,
            )
            for cols, historical in ((minutes, minutes.ts < start), (daily, daily.trade_date < day))
        ]
        if since == now or not conn.scalar(select(or_(*revisions))):
            return cached[1]
        _HISTORY.pop(key, None)
        cached = None
    for old_key in list(_HISTORY):
        if old_key[2] != day:
            _HISTORY.pop(old_key, None)
    trade_date = trading_calendar.c.date
    owned_suspension = exists().where(
        daily.code == code,
        daily.trade_date == trade_date,
        daily.adj_type == "none",
        daily.source == "mairui",
        daily.source_licence_id == licence,
        daily.fetched_at <= now,
        daily.is_suspended.is_(True),
    )
    # 先从日历取窗口。某日一分钟都没有时，仍需报告缺 240 根。
    recent = (
        select(trade_date)
        .where(trade_date < day, trading_calendar.c.is_open.is_(True), ~owned_suspension)
        .order_by(trade_date.desc())
        .limit(HISTORY_DAYS)
        .subquery()
    )
    oldest = conn.scalar(select(func.min(recent.c.date)))
    if oldest is None:
        return History(())
    first = dt.datetime.combine(oldest, dt.time(), BEIJING)
    ranked = _ranked_minutes(
        code, licence, now, minute_bars.c.ts >= first, minute_bars.c.ts < start
    )
    bars = ranked.c
    local = func.timezone("Asia/Shanghai", bars.ts)
    date, clock = func.date(local), cast(local, Time)
    # 候选日取决于可见最高版，只有合格分钟才能计入根数和量额。
    on_grid = and_(
        local == func.date_trunc("minute", local),
        or_(
            (clock > OPEN) & (clock <= MORNING_END),
            (clock > AFTERNOON_START) & (clock <= CLOSE),
        )
    )
    usable = and_(
        on_grid, bars.close > 0, bars.fetched_at >= bars.ts,
        bars.volume < MINUTE_FIELD_MAX,
        bars.amount < MINUTE_FIELD_MAX,
        or_(
            and_(bars.volume == 0, bars.amount == 0),
            and_(bars.volume > 0, bars.amount > 0, bars.low > 0, bars.high >= bars.low),
        ),
    )
    qualified = and_(usable, bars.is_final.is_(True))
    present = func.count().filter(on_grid)
    provisional = func.count().filter(usable, bars.is_final.is_(False))
    volume = case((qualified, bars.volume))
    checked, ok_by_factor, positive = factor_counts(bars.low, bars.high, volume, bars.amount)
    count, total = func.count(volume), func.sum(volume)
    rows = conn.execute(
        select(
            trade_date, count, present, provisional, total, checked, positive,
            func.sum(bars.low * volume),
            func.sum(bars.high * volume), func.sum(case((qualified, bars.amount))),
            *ok_by_factor.values(),
        )
        .select_from(
            trading_calendar.outerjoin(ranked, and_(trade_date == date, bars.position == 1))
        )
        .where(trade_date >= oldest, trade_date < day, trading_calendar.c.is_open.is_(True))
        .group_by(trade_date)
        # 停牌判定先看整日可见量，再让其余候选日进入完整性检查。
        .having(or_(func.sum(bars.volume) > 0, ~owned_suspension))
        .order_by(trade_date.desc())
        .limit(HISTORY_DAYS)
    )
    volumes: list[Decimal | None] = []
    missing: list[tuple[dt.date, int]] = []
    details = []
    selected_days = []
    for row in rows:
        (
            date_key, size, seen, pending, day_volume, checked_n, positive_n,
            low, high, amount, *matches,
        ) = row
        selected_days.append(date_key)
        if size < DAY_MINUTES:
            volumes.append(None)
            missing.append((date_key, DAY_MINUTES - size))
            details.append(
                MinuteShortfall(date_key, DAY_MINUTES - seen, pending, seen - size - pending)
            )
            continue
        factor = pick_factor(
            checked_n, dict(zip(ok_by_factor, matches, strict=True)), positive=positive_n
        )
        factor = checked_turnover(factor, low or Decimal(0), high or Decimal(0), amount)
        volumes.append(Decimal(day_volume) * factor if factor is not None else None)
    reference_days: tuple[dt.date, ...] = ()
    if (len(selected_days) == HISTORY_DAYS and details
            and all(not d.absent and not d.invalid for d in details)):
        reference_days = tuple(selected_days)
    result = History(tuple(volumes), tuple(missing), tuple(details), reference_days)
    known_volumes = [volume for volume in volumes if volume is not None]
    # 较早时点的查询单独计算，保留当天已缓存的快照。
    if (
        cached is None
        and len(known_volumes) == HISTORY_DAYS
        and sum(known_volumes, Decimal(0)) != 0
    ):
        _HISTORY.setdefault(key, (now, result))
    return result


def post_close_reference(
    conn: Connection, code: str, day: dt.date, now: dt.datetime,
    *, licence: uuid.UUID, history: History,
) -> models.PostCloseVolumeRatio | None:
    """Recalculate six complete observation grids at one cutoff, solely for /today display."""
    from app.ingest.minute_bars_history import expected_slots

    local = now.astimezone(BEIJING)
    if local.date() != day or local.time() < CLOSE or not history.reference_days:
        return None
    days = (day, *history.reference_days)
    grids = [expected_slots(d) for d in days]
    sessions = or_(*(minute_bars.c.ts.between(grid[0], grid[-1]) for grid in grids))
    ranked = _ranked_minutes(code, licence, now, sessions)
    r = ranked.c
    valid = select(ranked).where(
        r.position == 1, r.fetched_at >= r.ts, r.is_final.is_not(None),
        r.close > 0, r.close < float("inf"),
        or_(
            and_(r.volume == 0, r.amount == 0),
            and_(r.low > 0, r.high < float("inf"), r.open.between(r.low, r.high),
                 r.close.between(r.low, r.high)),
        ),
        r.amount >= 0, r.amount < MINUTE_FIELD_MAX,
        r.volume >= 0, r.volume < MINUTE_FIELD_MAX,
    )
    by_time = {row.ts: row for row in conn.execute(valid)}
    volumes = []
    for grid in grids:
        if any(ts not in by_time for ts in grid):
            return None
        rows = [by_time[ts] for ts in grid]
        factor = share_factor((r.low, r.high, r.volume, r.amount) for r in rows)
        raw = sum(r.volume for r in rows)
        if factor is None or raw <= 0:
            return None
        volumes.append(raw * factor)
    value, _ = volume_ratio(volumes[0], DAY_MINUTES, volumes[1:])
    if value is None:
        return None
    last_bar = by_time[grids[0][-1]]
    return models.PostCloseVolumeRatio(
        value=value, source="mairui", as_of=last_bar.ts.astimezone(BEIJING)
    )


class SnapshotBasis(NamedTuple):
    as_of: dt.datetime | None
    sellable_known: dict[str, bool]
    snapshot_at: dt.datetime | None


def snapshot_basis(conn: Connection, account_id: uuid.UUID) -> SnapshotBasis | None:
    """T-A149 §3.8 ④：无流水时返回最新有效快照 as_of 与各代码可卖数是否已知；有流水返回 None。"""
    if _has_ledger(conn, account_id):
        return None
    snap = conn.execute(
        live_snapshots(account_id).order_by(broker_position_snapshots.c.version_no.desc()).limit(1)
    ).first()
    if snap is None:
        return SnapshotBasis(None, {}, None)
    items = conn.execute(
        select(
            broker_position_snapshot_items.c.security_code,
            broker_position_snapshot_items.c.sellable_quantity,
        ).where(broker_position_snapshot_items.c.snapshot_id == snap.id)
    )
    return SnapshotBasis(
        snap.as_of,
        {item.security_code: item.sellable_quantity is not None for item in items},
        snap.as_of or snap.created_at,
    )


def today_trades(
    conn: Connection, account_id: uuid.UUID, day: dt.date
) -> dict[str, tuple[Decimal, Decimal]]:
    rows = conn.execute(
        select(trades.c.security_code, trades.c.side, func.sum(trades.c.quantity))
        .where(
            trades.c.account_id == account_id,
            trades.c.voided_at.is_(None),
            trades.c.trade_date == day,
        )
        .group_by(trades.c.security_code, trades.c.side)
    )
    result: dict[str, tuple[Decimal, Decimal]] = {}
    for code, side, quantity in rows:
        bought, sold = result.get(code, (Decimal(0), Decimal(0)))
        if side == "buy":
            bought = Decimal(quantity)
        elif side == "sell":
            sold = Decimal(quantity)
        result[code] = bought, sold
    return result
