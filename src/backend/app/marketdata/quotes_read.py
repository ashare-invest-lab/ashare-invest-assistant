"""Read owner-visible quotes and their eligible daily closes."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import Connection, Numeric, Row, cast, literal, select

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata.change_pct import change_pct_text, daily_change_pct
from app.marketdata.subresource_read import DecimalText, Gap, Shape
from app.schemas.enums import DataStatus, GapReason, SecurityType

BEIJING = ZoneInfo("Asia/Shanghai")
MARKET_OPEN = dt.time(9, 30)
LUNCH_START = dt.time(11, 30)
AFTERNOON_OPEN = dt.time(13)
MARKET_CLOSE = dt.time(15)
BULK_QUOTES = "mairui.ssjy_all"


class QuoteItem(Shape):
    security_code: str
    name: str
    price: DecimalText | None = None
    change_pct: DecimalText | None = None
    volume: DecimalText | None = None
    amount: DecimalText | None = None
    t: str | None = None
    closing_snapshot_at: dt.datetime | None = Field(default=None, exclude_if=lambda v: v is None)
    formal_close_at: dt.datetime | None = Field(default=None, exclude=True)
    post_close_snapshot: bool = Field(default=False, exclude=True)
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
            *(v[field].is_not(None) for field in ("open", "high", "low", "close")),
            # Filter before DISTINCT ON so an unclosed day falls back to an older close.
            v.trade_date <= latest_close_date,
            # Compare instants: a later day's intraday backfill is still eligible.
            final_daily_bar_clause(v.trade_date, v.fetched_at),
            v.fetched_at <= now,
            # PostgreSQL orders numeric NaN above Infinity.
            v.close > cast(literal("-Infinity"), Numeric),
            v.close < cast(literal("Infinity"), Numeric),
        )
        .order_by(v.code, v.trade_date.desc())
        .distinct(v.code)
    ).all()
    return {row.code: row for row in rows}


def _suspended_today(
    conn: Connection, codes: tuple[str, ...], licence: uuid.UUID, now: dt.datetime
) -> set[str]:
    v = daily_bars.c
    rows = conn.execute(select(v.code).where(
        v.code.in_(codes),
        v.source == "mairui",
        v.adj_type == "none",
        v.source_licence_id == licence,
        v.trade_date == now.astimezone(BEIJING).date(),
        v.fetched_at <= now,
        v.is_suspended.is_(True),
    ))
    return {row.code for row in rows.all()}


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


def _reference_time(conn: Connection, now: dt.datetime) -> dt.datetime | None:
    """Return the Beijing market time used to age a visible realtime quote."""
    local = now.astimezone(BEIJING)
    day = local.date()
    calendar = trading_calendar.c
    is_open = conn.execute(
        select(calendar.is_open).where(calendar.date == day)
    ).scalar_one_or_none()
    if not isinstance(is_open, bool):
        return None

    clock = local.time()
    if is_open and clock >= MARKET_OPEN:
        if clock >= MARKET_CLOSE:
            return dt.datetime.combine(day, MARKET_CLOSE, BEIJING)
        if LUNCH_START <= clock < AFTERNOON_OPEN:
            return dt.datetime.combine(day, LUNCH_START, BEIJING)
        return local

    previous = conn.execute(
        select(calendar.date)
        .where(calendar.is_open.is_(True), calendar.date < day)
        .order_by(calendar.date.desc())
        .limit(1)
    ).scalar_one_or_none()
    if previous is None:
        return None
    return dt.datetime.combine(previous, MARKET_CLOSE, BEIJING)


def _is_bulk_snapshot(snapshot: Row[*tuple[Any, ...]]) -> bool:
    payload = getattr(snapshot, "payload", None)
    return isinstance(payload, dict) and payload.get("endpoint") == BULK_QUOTES


def _bulk_receipts(
    conn: Connection, snapshots: Mapping[str, Row[*tuple[Any, ...]]], licence: uuid.UUID,
    now: dt.datetime,
) -> dict[uuid.UUID, list[Row[*tuple[Any, ...]]]]:
    batches = {row.batch_id for row in snapshots.values() if _is_bulk_snapshot(row)}
    if not batches:
        return {}
    c = ingest_request_log.c
    rows = conn.execute(
        select(c.id, c.requester, c.requested_at, c.finished_at).where(
            c.id.in_(batches),
            c.licence_id == licence,
            c.endpoint_key == BULK_QUOTES,
            c.dataset == "quotes_snapshot",
            c.status == "done",
            c.http_status == 200,
            c.finished_at <= now,
        ).order_by(c.requested_at.desc())
    )
    result: dict[uuid.UUID, list[Row[*tuple[Any, ...]]]] = {}
    for row in rows:
        result.setdefault(row.id, []).append(row)
    return result


def _matching_bulk_receipt(
    snapshot: Row[*tuple[Any, ...]], receipts: Sequence[Row[*tuple[Any, ...]]],
) -> Row[*tuple[Any, ...]] | None:
    if not _is_bulk_snapshot(snapshot):
        return None
    day = snapshot.ts.astimezone(BEIJING).date()
    # A reservation ID may recur. Match the attempt that actually observed this row.
    for receipt in receipts:
        requested = receipt.requested_at.astimezone(BEIJING)
        if requested.date() == day and requested <= snapshot.fetched_at <= receipt.finished_at:
            return receipt
    return None


def _is_post_close_snapshot(
    stamp: dt.datetime, receipt: Row[*tuple[Any, ...]] | None,
) -> bool:
    if receipt is not None:
        requester: str = receipt.requester
        requested: dt.datetime = receipt.requested_at.astimezone(BEIJING)
        return requester == "market.close" or requested.time() >= MARKET_CLOSE
    return stamp.time() > MARKET_CLOSE


def _formal_close_supersedes(
    close: Row[*tuple[Any, ...]], snapshot: Row[*tuple[Any, ...]],
    *, post_close: bool, expired: bool,
) -> bool:
    close_day: dt.date = close.trade_date
    snapshot_time: dt.datetime = snapshot.ts
    return (expired or post_close) and close_day >= snapshot_time.astimezone(BEIJING).date()


def read_quotes(
    conn: Connection,
    owner: uuid.UUID,
    codes: tuple[str, ...],
    *,
    stale_threshold_s: int = 30,  # config/realtime.yaml default: 2 × 15 seconds.
    as_of: dt.datetime | None = None,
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
    now = as_of if as_of is not None else dt.datetime.now(dt.UTC)
    today = now.astimezone(BEIJING).date()
    licence = active_licence_id(conn, owner, now)
    realtime = _realtime_snapshots(conn, codes, licence, now) if licence is not None else {}
    closes = _daily_closes(conn, codes, licence, now) if licence is not None else {}
    # A valid close already established today's daily row as unsuspended.
    suspension_candidates = tuple(
        code for code in codes if code not in closes or closes[code].trade_date != today
    )
    suspended = (
        _suspended_today(conn, suspension_candidates, licence, now)
        if licence is not None and suspension_candidates else set()
    )
    receipts = _bulk_receipts(conn, realtime, licence, now) if licence is not None else {}
    fresh_day = _fresh_close_day(conn, now) if closes else None
    reference = _reference_time(conn, now) if realtime else None
    age_at = reference if reference is not None else now
    reason = (
        GapReason.NOT_YET_PUBLISHED if licence is not None else GapReason.DATA_LICENCE_UNAVAILABLE
    )
    message = "本人行情缓存尚无可用读取源" if licence is not None else "本人数据证书不可用"
    local_now = now.astimezone(BEIJING)
    items: list[QuoteItem] = []
    for code in codes:
        realtime_row = realtime.get(code)
        row = closes.get(code)
        if row is not None and not row.close.is_finite():
            row = None
        post_close = session_expired = wall_clock_expired = False
        receipt = None
        if realtime_row is not None:
            receipt = _matching_bulk_receipt(realtime_row, receipts.get(realtime_row.batch_id, ()))
            post_close = _is_post_close_snapshot(
                realtime_row.ts.astimezone(BEIJING), receipt,
            )
            session_expired = (age_at - realtime_row.ts).total_seconds() > stale_threshold_s
            wall_clock_expired = (now - realtime_row.ts).total_seconds() > stale_threshold_s
            if row is not None and _formal_close_supersedes(
                row, realtime_row, post_close=post_close, expired=wall_clock_expired,
            ):
                realtime_row = None
        item = QuoteItem(
            security_code=code,
            name=identities[code].name,
            data_status=DataStatus.UNAVAILABLE,
            gaps=[Gap(key="quotes", reason=reason, message=message)],
        )
        suspended_on = today if code in suspended else None
        if (
            suspended_on is None and realtime_row is not None
            and getattr(realtime_row, "is_suspended", None) is True
        ):
            suspended_on = realtime_row.ts.astimezone(BEIJING).date()
        if suspended_on is not None:
            item.gaps = [
                Gap(key="quotes", reason=GapReason.SUSPENDED, message=f"{suspended_on} 停牌"),
            ]
            if row is not None:
                item.price = format(
                    row.close, ".3f" if identities[code].type == SecurityType.ETF else "f"
                )
                item.formal_close_at = dt.datetime.combine(row.trade_date, MARKET_CLOSE, BEIJING)
                item.t = item.formal_close_at.isoformat()
                item.data_as_of = item.t
                item.data_status = DataStatus.STALE
        elif realtime_row is not None:
            item.price = (
                None
                if realtime_row.price is None
                else format(
                    realtime_row.price,
                    ".3f" if identities[code].type == SecurityType.ETF else "f",
                )
            )
            item.change_pct = change_pct_text(realtime_row.pct_change)
            item.t = realtime_row.ts.astimezone(BEIJING).isoformat()
            item.data_as_of = item.t
            item.volume = None if realtime_row.volume is None else format(realtime_row.volume, "f")
            item.amount = None if realtime_row.amount is None else format(realtime_row.amount, "f")
            item.data_status = (
                DataStatus.STALE if session_expired or post_close else DataStatus.FRESH
            )
            item.gaps = []
            if post_close:
                item.post_close_snapshot = True
                observed: dt.datetime = realtime_row.ts.astimezone(BEIJING)
                if receipt is not None and observed.time() >= MARKET_CLOSE:
                    item.closing_snapshot_at = observed
                pending = (
                    item.closing_snapshot_at is not None and observed.date() == local_now.date()
                )
                label = "盘后报价／待日线终值" if pending else "盘后快照"
                item.gaps.append(Gap(
                    key="quotes.close_pending" if pending else "quotes.after_hours_snapshot",
                    reason=GapReason.NOT_YET_PUBLISHED,
                    message=f"{label} {observed:%Y-%m-%d %H:%M:%S}（北京时间）",
                ))
        elif row is not None:
            item.price = format(
                row.close, ".3f" if identities[code].type == SecurityType.ETF else "f"
            )
            item.change_pct = change_pct_text(daily_change_pct(row.close, row.pre_close))
            item.formal_close_at = dt.datetime.combine(row.trade_date, MARKET_CLOSE, BEIJING)
            item.t = item.formal_close_at.isoformat()
            item.data_as_of = item.t
            item.volume = None if row.volume is None else format(row.volume, "f")
            item.amount = None if row.amount is None else format(row.amount, "f")
            # Eligibility already checks fetched_at. Freshness uses the market session.
            item.data_status = DataStatus.FRESH if row.trade_date == fresh_day else DataStatus.STALE
            item.gaps = []
            if wall_clock_expired and not post_close:
                item.gaps.append(Gap(
                    key="quotes.realtime", reason=GapReason.NO_SOURCE,
                    message="盘中行情已过期，已采用可见日线",
                ))
        items.append(item)
    return QuotesResponse(items=items)
