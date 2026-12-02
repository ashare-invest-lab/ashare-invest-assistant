"""Read owner-visible quotes and their eligible daily closes."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Row, select

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.marketdata.subresource_read import DecimalText, Gap, Shape
from app.schemas.enums import DataStatus, GapReason, SecurityType

BEIJING = ZoneInfo("Asia/Shanghai")
MARKET_CLOSE = dt.time(15)


class QuoteItem(Shape):
    security_code: str
    name: str
    price: DecimalText | None = None
    change_pct: DecimalText | None = None
    volume: DecimalText | None = None
    amount: DecimalText | None = None
    t: str | None = None
    data_status: DataStatus
    data_as_of: str | None = None
    gaps: list[Gap]


class QuotesResponse(Shape):
    items: list[QuoteItem]


def _daily_closes(
    conn: Connection, codes: tuple[str, ...], licence: uuid.UUID, now: dt.datetime
) -> dict[str, Row[*tuple[Any, ...]]]:
    from app.marketdata.daily_finality import FINAL_AFTER, final_daily_bar_clause

    v = daily_bars.c
    local_now = now.astimezone(BEIJING)
    latest_close_date = local_now.date()
    if local_now.time() < FINAL_AFTER:
        latest_close_date -= dt.timedelta(days=1)
    rows = conn.execute(
        select(v.code, v.close, v.pre_close, v.trade_date, v.fetched_at, v.volume, v.amount)
        .where(
            v.code.in_(codes),
            v.source == "mairui",
            v.adj_type == "none",
            v.source_licence_id == licence,
            v.is_suspended.is_(False),
            # Select the latest valid session even if its close is explicitly missing.
            *(v[field].is_not(None) for field in ("open", "high", "low")),
            # Filter before DISTINCT ON so an unclosed day falls back to an older close.
            v.trade_date <= latest_close_date,
            # Compare instants: a later day's intraday backfill is still eligible.
            final_daily_bar_clause(v.trade_date, v.fetched_at),
            v.fetched_at <= now,
        )
        .order_by(v.code, v.trade_date.desc())
        .distinct(v.code)
    ).all()
    return {row.code: row for row in rows}


def _realtime_snapshots(
    conn: Connection, codes: tuple[str, ...], licence: uuid.UUID, now: dt.datetime
) -> dict[str, Row[*tuple[Any, ...]]]:
    c = quotes_snapshot.c
    rows = conn.execute(
        select(quotes_snapshot)
        .where(
            c.code.in_(codes),
            c.source == "mairui",
            c.source_licence_id == licence,
            c.batch_id.is_not(None),
            c.ts <= now,
            c.fetched_at <= now,
        )
        .order_by(c.code, c.ts.desc(), c.revision.desc(), c.fetched_at.desc())
    ).all()
    revisions: dict[tuple[str, dt.datetime], Row[*tuple[Any, ...]]] = {}
    for row in rows:
        timestamp = row.ts
        fetched_at = row.fetched_at
        if (
            row.batch_id is None
            or timestamp is None
            or fetched_at is None
            or timestamp.tzinfo is None
            or fetched_at.tzinfo is None
            or timestamp > now
            or fetched_at > now
        ):
            continue
        key = (row.code, timestamp)
        prior = revisions.get(key)
        if prior is None or row.revision > prior.revision:
            revisions[key] = row

    result: dict[str, Row[*tuple[Any, ...]]] = {}
    for row in revisions.values():
        previous = result.get(row.code)
        if previous is None or (row.ts, row.revision, row.fetched_at) > (
            previous.ts,
            previous.revision,
            previous.fetched_at,
        ):
            result[row.code] = row
    return result


def _fresh_close_day(conn: Connection, now: dt.datetime) -> dt.date | None:
    from app.marketdata.daily_finality import FINAL_AFTER

    local = now.astimezone(BEIJING)
    calendar = trading_calendar.c
    is_open = conn.execute(
        select(calendar.is_open).where(calendar.date == local.date())
    ).scalar_one_or_none()
    # A daily fallback cannot satisfy the realtime.yaml intraday quote threshold.
    # Missing calendar facts and an open day before finalization remain stale.
    if is_open is None or (is_open and local.time() < FINAL_AFTER):
        return None
    return conn.execute(
        select(calendar.date)
        .where(calendar.is_open.is_(True), calendar.date <= local.date())
        .order_by(calendar.date.desc())
        .limit(1)
    ).scalar_one_or_none()


def _is_post_close_snapshot(snapshot: Row[*tuple[Any, ...]]) -> bool:
    payload = getattr(snapshot, "payload", None)
    return snapshot.ts.astimezone(BEIJING).time() > MARKET_CLOSE or (
        isinstance(payload, dict) and payload.get("endpoint") == "mairui.ssjy_all"
    )


def _formal_close_supersedes(
    close: Row[*tuple[Any, ...]], snapshot: Row[*tuple[Any, ...]],
    *, post_close: bool, expired: bool,
) -> bool:
    close_day: dt.date = close.trade_date
    snapshot_time: dt.datetime = snapshot.ts
    same_or_later_session = close_day >= snapshot_time.astimezone(BEIJING).date()
    if post_close:
        return same_or_later_session
    # A late-arriving prior close can fill the gap only after the realtime tick expires.
    close_observed: dt.datetime = close.fetched_at
    snapshot_observed: dt.datetime = snapshot.fetched_at
    return expired and (same_or_later_session or close_observed > snapshot_observed)


def read_quotes(
    conn: Connection,
    owner: uuid.UUID,
    codes: tuple[str, ...],
    *,
    stale_threshold_s: int = 30,  # config/realtime.yaml default: 2 × 15 seconds.
) -> QuotesResponse:
    # daily_snapshot -> daily_bars -> aggregates.service also imports this reader.
    from app.marketdata.daily_snapshot import active_licence_id

    rows = conn.execute(
        select(securities.c.code, securities.c.name, securities.c.type).where(
            securities.c.code.in_(codes)
        )
    ).all()
    identities = {row.code: row for row in rows}
    if set(identities) != set(codes):
        raise AppError(ErrorCode.NOT_FOUND)
    now = dt.datetime.now(dt.UTC)
    licence = active_licence_id(conn, owner, now)
    realtime = _realtime_snapshots(conn, codes, licence, now) if licence is not None else {}
    closes = _daily_closes(conn, codes, licence, now) if licence is not None else {}
    fresh_day = _fresh_close_day(conn, now) if closes else None
    reason = GapReason.NO_SOURCE if licence is not None else GapReason.DATA_LICENCE_UNAVAILABLE
    message = "本人行情缓存尚无可用读取源" if licence is not None else "本人数据证书不可用"
    items: list[QuoteItem] = []
    for code in codes:
        realtime_row = realtime.get(code)
        row = closes.get(code)
        post_close = expired = False
        if realtime_row is not None:
            post_close = _is_post_close_snapshot(realtime_row)
            expired = (now - realtime_row.ts).total_seconds() > stale_threshold_s
            if row is not None and _formal_close_supersedes(
                row, realtime_row, post_close=post_close, expired=expired,
            ):
                realtime_row = None
        item = QuoteItem(
            security_code=code,
            name=identities[code].name,
            data_status=DataStatus.UNAVAILABLE,
            gaps=[Gap(key="quotes", reason=reason, message=message)],
        )
        if realtime_row is not None:
            item.price = (
                None
                if realtime_row.price is None
                else format(
                    realtime_row.price,
                    ".3f" if identities[code].type == SecurityType.ETF else "f",
                )
            )
            item.change_pct = (
                None
                if realtime_row.pct_change is None
                else format(realtime_row.pct_change, "f")
            )
            item.t = realtime_row.ts.astimezone(BEIJING).isoformat()
            item.data_as_of = item.t
            item.volume = None if realtime_row.volume is None else format(realtime_row.volume, "f")
            item.amount = None if realtime_row.amount is None else format(realtime_row.amount, "f")
            item.data_status = DataStatus.STALE if expired or post_close else DataStatus.FRESH
            item.gaps = []
            if post_close:
                observed = realtime_row.ts.astimezone(BEIJING)
                item.gaps.append(Gap(
                    key="quotes.after_hours_snapshot",
                    reason=GapReason.NOT_YET_PUBLISHED,
                    message=f"盘后快照 {observed:%Y-%m-%d %H:%M:%S}（北京时间）",
                ))
        elif row is not None:
            if row.close is not None:
                item.price = format(
                    row.close, ".3f" if identities[code].type == SecurityType.ETF else "f"
                )
                if row.pre_close is not None and row.pre_close > 0:
                    item.change_pct = format((row.close - row.pre_close) / row.pre_close * 100, "f")
            item.t = dt.datetime.combine(row.trade_date, MARKET_CLOSE, BEIJING).isoformat()
            item.data_as_of = item.t
            item.volume = None if row.volume is None else format(row.volume, "f")
            item.amount = None if row.amount is None else format(row.amount, "f")
            # Cross-day backfills do not prove a close fetched on its own session.
            item.data_status = (
                DataStatus.FRESH
                if row.trade_date == fresh_day
                and row.fetched_at.astimezone(BEIJING).date() == row.trade_date
                else DataStatus.STALE
            )
            item.gaps = []
            if expired and not post_close:
                item.gaps.append(Gap(
                    key="quotes.realtime", reason=GapReason.NO_SOURCE,
                    message="盘中行情已过期，已采用可见日线",
                ))
            if row.close is None:
                item.data_status = DataStatus.PARTIAL
                item.gaps.append(Gap(
                    key="quotes.price", reason=GapReason.NO_SOURCE,
                    message="最新可见日线缺少收盘价",
                ))
        items.append(item)
    return QuotesResponse(items=items)
