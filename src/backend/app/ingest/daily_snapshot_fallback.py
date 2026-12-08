"""Fill only missing current-day unadjusted bars from a settled close snapshot batch."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import Connection, Engine, select

from app.aggregates.market_overview import _row_mapping, _stock_rows
from app.config import Settings
from app.db.tables.market import daily_bars, quotes_snapshot, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.marketdata.daily_finality import BEIJING, final_at
from app.marketdata.realtime_close import SOURCE_KEY

MIN_CALIBRATION_SAMPLES = 4
AMOUNT_TOLERANCE = Decimal("0.00001")


@dataclass(frozen=True)
class SnapshotGapMarker:
    code: str
    trade_date: dt.date
    adj_type: str
    licence_id: uuid.UUID
    batch_id: uuid.UUID
    snapshot_ts: dt.datetime
    endpoint: str


def startup_self_check(settings: Settings) -> str | None:
    if settings.daily_bars_snapshot_fallback_write_enabled and not (
        settings.daily_bars_snapshot_fallback_enabled
    ):
        return "daily_snapshot_fallback_write_requires_step"
    if not settings.daily_bars_snapshot_fallback_enabled:
        return None
    if settings.daily_bars_source != "mairui":
        return "daily_snapshot_fallback_source_invalid"
    boards = settings.business.realtime.boards
    if not any((boards.main, boards.chinext, boards.star, boards.bse)):
        return "daily_snapshot_fallback_universe_empty"
    return None


def _blocked(reason: str) -> Counter[str]:
    return Counter({f"blocked_{reason}": 1})


def _number(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _close_batch(
    conn: Connection, day: dt.date, now: dt.datetime
) -> tuple[Any | None, list[Any], Counter[str] | None]:
    r = ingest_request_log.c
    close = dt.datetime.combine(day, dt.time(15), BEIJING)
    midnight = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), BEIJING)
    receipts = conn.execute(
        select(r.id, r.licence_id, r.requested_at, r.finished_at).where(
            r.requester == "market.close",
            r.dataset == "quotes_snapshot",
            r.endpoint_key == SOURCE_KEY,
            r.status == "done",
            r.http_status == 200,
            r.requested_at >= close,
            r.requested_at < midnight,
            r.finished_at.is_not(None),
            r.finished_at < midnight,
            r.finished_at <= now,
        )
    ).all()
    if not receipts:
        return None, [], _blocked("snapshot_batch_missing")
    if len(receipts) != 1:
        return None, [], _blocked("snapshot_batch_ambiguous")
    receipt = receipts[0]
    q = quotes_snapshot.c
    rows = conn.execute(
        select(q)
        .where(
            q.batch_id == receipt.id,
            q.source == "mairui",
            q.source_licence_id == receipt.licence_id,
            q.payload["endpoint"].astext == SOURCE_KEY,
            q.ts >= close,
            q.ts < midnight,
            q.ts <= q.fetched_at,
            q.fetched_at >= receipt.requested_at,
            q.fetched_at <= receipt.finished_at,
            q.fetched_at <= now,
        )
        .order_by(q.code, q.revision, q.fetched_at, q.row_id)
    ).mappings().all()
    if not rows:
        return None, [], _blocked("snapshot_rows_missing")
    if len({row["fetched_at"] for row in rows}) != 1:
        return None, [], _blocked("snapshot_shape_unknown")
    return receipt, rows, None


def _calibrate(
    snapshots: dict[str, Mapping[str, Any]],
    existing: dict[str, Mapping[str, Any]],
    licence: uuid.UUID,
) -> Counter[str] | None:
    overlap = [
        code
        for code, row in existing.items()
        if code in snapshots
        and row["source"] == "mairui"
        and row["source_licence_id"] == licence
    ]
    if len(overlap) < MIN_CALIBRATION_SAMPLES:
        return _blocked("calibration_overlap_insufficient")
    volume_samples = amount_samples = 0
    for code in overlap:
        snap, bar = snapshots[code], existing[code]
        payload = snap["payload"]
        prices = (
            (_number(snap["price"]), _number(bar["close"])),
            (_number(payload.get("o")), _number(bar["open"])),
            (_number(payload.get("h")), _number(bar["high"])),
            (_number(payload.get("l")), _number(bar["low"])),
        )
        if any(left is None or right is None or left != right for left, right in prices):
            return _blocked("calibration_price_mismatch")
        snap_volume, bar_volume = _number(snap["volume"]), _number(bar["volume"])
        if snap_volume is not None or bar_volume is not None:
            if (
                snap_volume is None
                or bar_volume is None
                or snap_volume <= 0
                or bar_volume <= 0
                or snap_volume != bar_volume
            ):
                return _blocked("calibration_volume_mismatch")
            volume_samples += 1
        snap_amount, bar_amount = _number(snap["amount"]), _number(bar["amount"])
        if snap_amount is not None or bar_amount is not None:
            if (
                snap_amount is None
                or bar_amount is None
                or snap_amount <= 0
                or bar_amount <= 0
                or abs(snap_amount - bar_amount) > abs(bar_amount) * AMOUNT_TOLERANCE
            ):
                return _blocked("calibration_amount_mismatch")
            amount_samples += 1
    if volume_samples < MIN_CALIBRATION_SAMPLES:
        return _blocked("calibration_volume_insufficient")
    if amount_samples < MIN_CALIBRATION_SAMPLES:
        return _blocked("calibration_amount_insufficient")
    return None


def _allowed_codes(conn: Connection, settings: Settings, day: dt.date) -> set[str]:
    boards = settings.business.realtime.boards
    enabled = {
        "main": boards.main,
        "chinext": boards.chinext,
        "star": boards.star,
        "bse": boards.bse,
    }
    allowed: set[str] = set()
    for item in _stock_rows(conn, day):
        row = _row_mapping(item)
        code = str(row["code"])
        if enabled.get(str(row["board"])) is True and code.endswith("." + str(row["exchange"])):
            allowed.add(code)
    return allowed


def _snapshot_bar(row: Mapping[str, Any], day: dt.date) -> tuple[DailyBar | None, str | None]:
    if row["is_suspended"] not in (None, False):
        return None, "suspicious_suspension"
    price = _number(row["price"])
    if price is None or price <= 0:
        return None, "invalid_price"
    volume = _number(row["volume"])
    if volume is None or volume <= 0:
        return None, "zero_or_missing_volume"
    amount = _number(row["amount"])
    if amount is None or amount <= 0:
        return None, "zero_or_missing_amount"
    payload = row["payload"]
    open_, high, low = (_number(payload.get(key)) for key in ("o", "h", "l"))
    if (
        open_ is None
        or high is None
        or low is None
        or min(open_, price, low) <= 0
        or not low <= open_ <= high
        or not low <= price <= high
    ):
        return None, "invalid_ohlc"
    return (
        DailyBar(
            code=row["code"],
            trade_date=day,
            adj_type="none",
            open=open_,
            high=high,
            low=low,
            close=price,
            pre_close=None,
            volume=volume,
            amount=amount,
            is_suspended=False,
        ),
        None,
    )


def tick(
    engine: Engine,
    settings: Settings,
    *,
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    marker_sink: Callable[[tuple[SnapshotGapMarker, ...]], None] | None = None,
) -> Counter[str]:
    if not settings.daily_bars_snapshot_fallback_enabled:
        return Counter({"disabled": 1})
    if settings.daily_bars_source != "mairui":
        return _blocked("source_invalid")
    now = clock()
    if now.utcoffset() is None:
        return _blocked("clock_invalid")
    local = now.astimezone(BEIJING)
    day = local.date()
    if local < final_at(day):
        return _blocked("before_final")
    totals: Counter[str] = Counter()
    with engine.begin() as conn:
        if not conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        ):
            return _blocked("non_trading_day")
        receipt, rows, blocked = _close_batch(conn, day, now)
        if blocked is not None:
            return blocked
        totals["snapshot_rows"] = len(rows)
        grouped: dict[str, list[Any]] = {}
        for row in rows:
            grouped.setdefault(row["code"], []).append(row)
        snapshots: dict[str, Any] = {}
        for code, versions in grouped.items():
            if len(versions) == 1:
                snapshots[code] = versions[0]
            else:
                totals["snapshot_shape_unknown"] += 1
        b = daily_bars.c
        existing = {
            row["code"]: row
            for row in conn.execute(
                select(b).where(b.trade_date == day, b.adj_type == "none", b.code.in_(grouped))
            ).mappings()
        }
        blocked = _calibrate(snapshots, existing, receipt.licence_id)
        if blocked is not None:
            return blocked
        allowed = _allowed_codes(conn, settings, day)
        bars: list[DailyBar] = []
        for code, row in snapshots.items():
            if code in existing:
                totals["existing_preserved"] += 1
                continue
            if code not in allowed:
                totals["unmapped_or_outside_v1"] += 1
                continue
            bar, reason = _snapshot_bar(row, day)
            if reason is not None:
                totals[reason] += 1
            elif bar is not None:
                bars.append(bar)
        markers = tuple(
            SnapshotGapMarker(
                code=bar.code,
                trade_date=day,
                adj_type="none",
                licence_id=receipt.licence_id,
                batch_id=receipt.id,
                snapshot_ts=snapshots[bar.code]["ts"],
                endpoint=SOURCE_KEY,
            )
            for bar in bars
        )
        totals["markers"] = len(markers)
        if marker_sink is not None:
            marker_sink(markers)
        if not settings.daily_bars_snapshot_fallback_write_enabled:
            totals["write_disabled"] = 1
            return totals
        if bars:
            stats = upsert_daily_bars(
                conn,
                DailyBarsResult(bars=bars, source_rows=len(bars)),
                source="mairui",
                licence_id=receipt.licence_id,
                fetched_at=now,
            )
            if stats.conflicts or stats.issues:
                raise RuntimeError("daily_snapshot_fallback_write_conflict")
            totals["inserted"] = stats.inserted
            totals["unchanged"] = stats.unchanged
    return totals
