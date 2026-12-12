"""Personal daily-report appendix from the exact captured stock/window response."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field
from sqlalchemy import Connection, Date, and_, case, cast, func, or_, select

from app.db.tables.market import daily_bars, quotes_snapshot, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause

if TYPE_CHECKING:
    from sqlalchemy.engine import Row

    from app.ingest.fund_flow_raw import Receipt

    BarNumber = Decimal | None
    BarRow = Row[dt.date, BarNumber, BarNumber, BarNumber, BarNumber, BarNumber, bool | None]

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


def _positive_volume(volume: Decimal | None) -> bool:
    return volume is not None and volume.is_finite() and volume > 0


def _days(
    receipt: Receipt,
    sessions: list[dt.date],
    bars: dict[dt.date, BarRow],
    quoted: set[dt.date],
    result: Observation,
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
        traded_daily = b is not None and _positive_volume(b.volume)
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


def _native_trade(
    code: str, stamp: dt.datetime, payload: dict[str, object], fingerprint: str
) -> bool:
    from app.marketdata import realtime_collect as rt

    try:
        rows, _ = rt._match_rows([code], [payload])
    except rt.RealtimeCollectionStoppedError:
        return False
    if not rows or rows[0]["ts"] != stamp or rt._fingerprint(rows[0]) != fingerprint:
        return False
    # The native personal writer maps amount, while its volume mapping is unverified.
    amount = _number(rows[0]["amount"])
    return amount is not None and Decimal(amount) > 0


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
    # Positive daily volume already establishes a trade without loading intraday payloads.
    unresolved = set(sessions).difference(
        day for day, bar in bars.items() if _positive_volume(bar.volume)
    )
    native = and_(
        r.id.is_(None),
        q.payload["endpoint"].astext.is_(None),
        q.content_fingerprint.is_not(None),
        q.volume.is_(None),
        q.amount > 0,
        q.amount < Decimal("Infinity"),
        q.is_suspended.is_(None),
    )
    settled = and_(
        r.licence_id == licence,
        r.status == "done",
        r.http_status == 200,
        r.dataset == "quotes_snapshot",
        r.endpoint_key == "mairui.ssjy_all",
        q.payload["endpoint"].astext == r.endpoint_key,
        q.fetched_at.between(r.requested_at, r.finished_at),
        r.finished_at <= now,
    )
    quotes = (
        select(
            q.ts,
            q.volume,
            q.amount,
            q.is_suspended,
            native.label("native"),
            settled.label("settled"),
            case((native, q.payload)).label("native_payload"),
            q.content_fingerprint,
            func.dense_rank().over(partition_by=q.ts, order_by=q.revision.desc()).label("rank"),
            func.count().over(partition_by=(q.ts, q.revision)).label("peers"),
        )
        .outerjoin(ingest_request_log, q.batch_id == r.id)
        .where(
            q.code == code,
            q.source == "mairui",
            q.source_licence_id == licence,
            q.batch_id.is_not(None),
            q.fetched_at <= now,
            q.ts >= start_time,
            q.ts < end_time,
            q.ts <= q.fetched_at,
            cast(func.timezone("Asia/Shanghai", q.ts), Date).in_(unresolved),
        )
        .subquery()
    )
    c = quotes.c
    candidates = select(c.ts, c.native_payload, c.content_fingerprint, c.settled).where(
        c.rank == 1,
        c.peers == 1,
        or_(c.native, c.settled),
        c.is_suspended.is_not(True),
        or_(
            and_(c.volume > 0, c.volume < Decimal("Infinity")),
            and_(c.amount > 0, c.amount < Decimal("Infinity")),
        ),
    )
    quoted: set[dt.date] = set()
    for row in conn.execute(candidates):
        day = row.ts.astimezone(BEIJING).date()
        if day not in quoted and (
            row.settled
            or (
                isinstance(row.native_payload, dict)
                and _native_trade(code, row.ts, row.native_payload, row.content_fingerprint)
            )
        ):
            quoted.add(day)
    _days(receipt, sessions, bars, quoted, result)
    return result


def report_flow(
    conn: Connection, owner: uuid.UUID, code: str, day: dt.date, now: dt.datetime,
) -> tuple[str | None, dt.datetime | None, dict[str, object]]:
    """T-R106: the 21st open day proves maturity of the 20th, never its own flow."""
    from decimal import localcontext
    from itertools import pairwise

    from app.ingest.daily_bars_bj import BjRefusedError, open_days
    from app.marketdata.daily_snapshot import active_licence_id, report_bar_cutoff
    from app.marketdata.owned_fund_flows import load

    cutoff = report_bar_cutoff(day, now)
    local = cutoff.astimezone(BEIJING)
    licence = active_licence_id(conn, owner, cutoff)
    if licence is None:
        return None, None, {"issue": "data_licence_unavailable"}
    cal = trading_calendar.c
    last = local.date() - dt.timedelta(days=int(local.time() < dt.time(9, 30)))
    days = list(reversed(conn.scalars(
        select(cal.date).where(cal.is_open, cal.date <= last).order_by(cal.date.desc()).limit(21)
    ).all()))
    try:
        if len(days) != 21 or not open_days(conn, days[0], local.date()):
            return None, None, {"issue": "fund_flow_window_incomplete"}
    except BjRefusedError:
        return None, None, {"issue": "fund_flow_calendar_gap"}

    flows, bars = load(conn, owner, licence, code, days[:-1], cutoff)
    complete: list[dict[str, str]] = []
    stamps = []
    missing, conflicts = [], []
    with localcontext() as ctx:
        ctx.prec = 64
        total = Decimal(0)
        for d, following in pairwise(days):
            bar = bars.get(d)
            if not bar or bar.is_suspended is not False or not _positive_volume(bar.volume):
                continue
            flow = flows.get(d)
            if d in flows and flow is None:
                conflicts.append(str(d))
            if (
                flow is None or not flow.final or flow.main is None
                or flow.available_at(following) > cutoff
            ):
                missing.append(str(d))
                continue
            available = flow.available_at(following)
            stamps.append(max(available, bar.fetched_at))
            total += flow.main
            complete.append({
                "day": str(d), "available_at": available.isoformat(),
                "received_at": flow.received_at.isoformat(), "sha256": flow.sha256,
                "bar_fetched_at": bar.fetched_at.isoformat(),
            })
    issue = (
        "fund_flow_conflict" if conflicts else
        "traded_days_missing_flow" if missing else
        "fund_flow_insufficient_valid_days" if len(complete) < 15 else
        "source_verification_pending"
    )
    basis: dict[str, object] = {
        "start": str(days[0]), "end": str(days[-2]), "complete_valid_days": len(complete),
        "traded_days_missing_flow": len(missing), "missing": missing, "conflicts": conflicts,
        "complete": complete, "issue": issue,
    }
    if missing or len(complete) < 15:
        return None, None, basis
    return format(total, "f"), max(stamps), basis
