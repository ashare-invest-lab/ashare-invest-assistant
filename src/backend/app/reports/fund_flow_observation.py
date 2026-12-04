"""Personal daily-report appendix from the exact captured stock/window response."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field
from sqlalchemy import Connection, Date, and_, cast, func, or_, select

from app.db.tables.market import daily_bars, quotes_snapshot, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause

if TYPE_CHECKING:
    from app.ingest.fund_flow_raw import Receipt

FIELDS = ("zmbtdcje", "zmbddcje", "zmstdcje", "zmsddcje")


BarStatus = Literal["valid", "suspended", "disputed", "unknown"]


class Day(BaseModel):
    market_date: dt.date
    bar: BarStatus
    values: dict[str, str | None]
    duplicate: bool


class Source(BaseModel):
    endpoint: str
    requested_at: dt.datetime
    received_at: dt.datetime
    sha256: str


class Observation(BaseModel):
    security_code: str
    status: Literal["received", "no_licence", "unqualified", "no_receipt", "no_window"]
    source: Source | None = None
    days: list[Day] = Field(default_factory=list)
    complete_valid_days: int = 0
    traded_days_missing_flow: int = 0


def _number(value: object) -> str | None:
    if not isinstance(value, (int, Decimal, str)) or isinstance(value, bool):
        return None
    try:
        n = Decimal(value)
    except InvalidOperation:
        return None
    return str(n) if n.is_finite() else None


def _days(
    receipt: Receipt, sessions: list[dt.date], bars: dict, quoted: set[dt.date], result: Observation
) -> None:
    values: dict[dt.date, dict[str, str | None]] = {}
    duplicates = set()
    for row in json.loads(receipt.raw, parse_float=Decimal):
        t = dt.datetime.fromisoformat(row["t"])
        day = t.astimezone(BEIJING).date() if t.tzinfo else t.date()
        if day in values:
            duplicates.add(day)
        values[day] = {k: _number(row.get(k)) for k in FIELDS}
    for day in sessions:
        row = values.get(day, {}) if day not in duplicates else {}
        complete = len(row) == len(FIELDS) and None not in row.values()
        b = bars.get(day)
        volume = b.volume if b is not None else None
        traded_daily = volume is not None and volume.is_finite() and volume > 0
        status: BarStatus = "unknown"
        if b and b.is_suspended:
            status = "disputed" if traded_daily or day in quoted else "suspended"
        elif (
            b
            and b.is_suspended is False
            and traded_daily
            and all(x is not None and x.is_finite() for x in (b.low, b.open, b.close, b.high))
            and 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
        ):
            status = "valid"
        if complete and status == "valid":
            result.complete_valid_days += 1
        if (traded_daily or day in quoted) and not complete:
            result.traded_days_missing_flow += 1
        result.days.append(
            Day(market_date=day, bar=status, values=row, duplicate=day in duplicates)
        )


def observe(
    conn: Connection, owner: uuid.UUID, code: str, end: dt.date, now: dt.datetime
) -> Observation:
    from app.ingest.daily_bars_bj import BjRefusedError
    from app.ingest.fund_flow_raw import read_window
    from app.marketdata.daily_snapshot import active_licence_id

    result = Observation(security_code=code, status="no_licence")
    licence = active_licence_id(conn, owner, now)
    if licence is None:
        return result
    cal = trading_calendar.c
    sessions = list(
        reversed(
            conn.scalars(
                select(cal.date)
                .where(cal.is_open, cal.date <= end)
                .order_by(cal.date.desc())
                .limit(20)
            ).all()
        )
    )
    if len(sessions) != 20 or sessions[-1] != end:
        result.status = "no_window"
        return result
    try:
        receipt = read_window(conn, owner, licence, code, sessions[0], end, now)
    except (BjRefusedError, KeyError, TypeError, ValueError):
        result.status = "unqualified"
        return result
    if receipt is None:
        result.status = "no_receipt"
        return result
    b = daily_bars.c
    bars = {
        r.trade_date: r
        for r in conn.execute(
            select(b.trade_date, b.open, b.high, b.low, b.close, b.volume, b.is_suspended).where(
                b.code == code,
                b.trade_date.in_(sessions),
                b.adj_type == "none",
                b.source == "mairui",
                b.source_licence_id == licence,
                b.fetched_at <= now,
                final_daily_bar_clause(b.trade_date, b.fetched_at),
            )
        )
    }
    result.status = "received"
    result.source = Source(
        endpoint=receipt.request["endpoint"],
        requested_at=receipt.requested_at,
        received_at=receipt.received_at,
        sha256=receipt.sha256,
    )
    q, r = quotes_snapshot.c, ingest_request_log.c
    start_time = dt.datetime.combine(sessions[0], dt.time.min, BEIJING)
    end_time = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min, BEIJING)
    # A settled same-licence trading snapshot can contradict a suspended daily bar.
    quotes = (
        select(
            q.ts,
            q.volume,
            q.amount,
            q.is_suspended,
            func.dense_rank().over(partition_by=q.ts, order_by=q.revision.desc()).label("rank"),
        )
        .outerjoin(ingest_request_log, q.batch_id == r.id)
        .where(
            q.code == code,
            q.source == "mairui",
            q.source_licence_id == licence,
            q.batch_id.is_not(None),
            q.fetched_at <= now,
            or_(
                and_(q.payload["endpoint"].astext.is_(None), q.content_fingerprint.is_not(None)),
                and_(
                    r.licence_id == licence,
                    r.status == "done",
                    r.http_status == 200,
                    r.dataset == "quotes_snapshot",
                    r.endpoint_key == "mairui.ssjy_all",
                    q.payload["endpoint"].astext == r.endpoint_key,
                    q.fetched_at.between(r.requested_at, r.finished_at),
                    r.finished_at <= now,
                ),
            ),
            q.ts >= start_time,
            q.ts < end_time,
            q.ts <= q.fetched_at,
        )
        .subquery()
    )
    # Tied latest revisions are ambiguous. Count positive observations only.
    current = (
        select(quotes.c.ts)
        .where(quotes.c.rank == 1)
        .group_by(quotes.c.ts)
        .having(
            func.count() == 1,
            func.bool_and(
                or_(
                    and_(quotes.c.volume > 0, quotes.c.volume < Decimal("Infinity")),
                    and_(quotes.c.amount > 0, quotes.c.amount < Decimal("Infinity")),
                )
            ),
            func.bool_and(quotes.c.is_suspended.is_not(True)),
        )
        .subquery()
    )
    quoted = set(
        conn.scalars(select(cast(func.timezone("Asia/Shanghai", current.c.ts), Date)).distinct())
    )
    _days(receipt, sessions, bars, quoted, result)
    return result
