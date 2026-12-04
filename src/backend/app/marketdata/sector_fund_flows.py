"""Owner-scoped sector fund flows (I-B2-5 / M12): record received receipts and serve by licence.

Two vendor endpoints feed ``market.sector_fund_flows``: ``/hibk/zjhhy`` (证监会行业 → ``industry``)
and ``/hibk/gnbk`` (概念板块 → ``concept``). Official docs list ``jlr`` 净流入（元）, ``lrzj``
流入资金（元）, ``lczj`` 流出资金（元）, ``jlrl`` 净流入率（%）, ``zdf`` 涨跌幅（%）, ``t``
服务端更新时间, ``lzgdm``/``lzgmc`` 领涨股. Neither defines 主力, turnover or advance/decline
counts, so ``main_net``, ``amount``, ``up_count`` and ``down_count`` stay NULL (never 0).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import Connection, Row, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.tables.market import sector_fund_flows as flows
from app.db.tables.market import trading_calendar
from app.marketdata.daily_finality import BEIJING
from app.marketdata.quotes_read import MARKET_CLOSE
from app.schemas.enums import DataStatus, GapReason, IndustryTaxonomy, SectorKind, SectorSort

PROVIDER: Final = "mairui"
VENDOR_UPDATE_TIME: Final = dt.time(15, 40)
ENDPOINTS: Final[dict[SectorKind, str]] = {
    SectorKind.INDUSTRY: "/hibk/zjhhy",
    SectorKind.CONCEPT: "/hibk/gnbk",
}
TAXONOMY: Final[dict[SectorKind, IndustryTaxonomy | None]] = {
    SectorKind.INDUSTRY: IndustryTaxonomy.CSRC,
    SectorKind.CONCEPT: None,
}
VENDOR_FIELDS: Final[dict[str, str]] = {
    "change_pct": "zdf",
    "inflow": "lrzj",
    "outflow": "lczj",
    "net_inflow": "jlr",
    "net_inflow_pct": "jlrl",
}
CALENDAR_LOOKBACK: Final = 32
_NUMBER: Final = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_VENDOR_TIME: Final = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[ T]?(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?$"
)


class SectorFlowReceiptError(ValueError):
    """Refused receipt: nothing is written when raised."""


@dataclass(frozen=True)
class SectorFlowRow:
    sector_code: str
    name: str
    vendor_updated_at: dt.datetime
    leader_code: str | None
    leader_name: str | None
    values: dict[str, Decimal | None]


@dataclass(frozen=True)
class Recorded:
    inserted: int
    revised: int
    unchanged: int
    trade_dates: tuple[dt.date, ...]


def _decimal(raw: object) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int | Decimal):
        return Decimal(raw)
    if isinstance(raw, str):
        text = raw.strip()
        return Decimal(text) if _NUMBER.match(text) else None
    return None


def _label(raw: object) -> str | None:
    return raw.strip() or None if isinstance(raw, str) else None


def _vendor_time(raw: object) -> dt.datetime:
    match = _VENDOR_TIME.match(raw.strip()) if isinstance(raw, str) else None
    if match is None:
        raise SectorFlowReceiptError("vendor_update_time_invalid")
    year, month, day, hour, minute, second = (int(part) for part in match.groups())
    return dt.datetime(year, month, day, hour, minute, second, tzinfo=BEIJING)


def parse_receipt(body: str | bytes) -> tuple[SectorFlowRow, ...]:
    """Parse raw JSON text with Decimal precision (no float rounding)."""
    try:
        payload = json.loads(body, parse_float=Decimal)
    except ValueError as exc:
        raise SectorFlowReceiptError("receipt_not_json") from exc
    if not isinstance(payload, list):
        raise SectorFlowReceiptError("receipt_not_a_list")
    rows: list[SectorFlowRow] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            raise SectorFlowReceiptError("row_not_an_object")
        code, name = _label(item.get("dm")), _label(item.get("mc"))
        if code is None or name is None:
            raise SectorFlowReceiptError("row_identity_missing")
        if code in seen:
            raise SectorFlowReceiptError("row_code_repeated")
        seen.add(code)
        rows.append(
            SectorFlowRow(
                sector_code=code,
                name=name,
                vendor_updated_at=_vendor_time(item.get("t")),
                leader_code=_label(item.get("lzgdm")),
                leader_name=_label(item.get("lzgmc")),
                values={field: _decimal(item.get(key)) for field, key in VENDOR_FIELDS.items()},
            )
        )
    return tuple(rows)


def _cell(value: Decimal | None) -> str:
    return "" if value is None else format(Decimal(0) if value == 0 else value.normalize(), "f")


def _fingerprint(row: SectorFlowRow) -> str:
    parts = [
        row.vendor_updated_at.isoformat(),
        row.name,
        row.sector_code,
        *(_cell(row.values[field]) for field in VENDOR_FIELDS),
        row.leader_code or "",
        row.leader_name or "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def _published(day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, VENDOR_UPDATE_TIME, BEIJING)


def close_observation(observed: dt.datetime, day: dt.date, received: dt.datetime) -> bool:
    """A post-close observation actually received after the scheduled publication."""
    return (
        observed.astimezone(BEIJING).date() == day
        and dt.datetime.combine(day, MARKET_CLOSE, BEIJING) <= observed <= received
        and _published(day) <= received
    )


def _open_days(conn: Connection, through: dt.date) -> list[dt.date] | None:
    rows = conn.execute(
        select(trading_calendar.c.date, trading_calendar.c.is_open)
        .where(trading_calendar.c.date <= through)
        .order_by(trading_calendar.c.date.desc())
        .limit(CALENDAR_LOOKBACK)
    ).all()
    if not rows or rows[0].date != through:
        return None
    return [row.date for row in rows if row.is_open]


def _qualified_day(conn: Connection, anchor: dt.datetime) -> dt.date | None:
    days = _open_days(conn, anchor.astimezone(BEIJING).date())
    return None if days is None else next((d for d in days if _published(d) <= anchor), None)


def _history(conn: Connection, criteria: list[Any]) -> Sequence[Any]:
    c = flows.c
    return conn.execute(
        select(c.revision, c.content_fingerprint, c.first_seen_at)
        .where(*criteria)
        .order_by(c.revision)
    ).all()


def record_sector_fund_flows(
    conn: Connection,
    *,
    kind: SectorKind,
    licence_id: uuid.UUID,
    fetched_at: dt.datetime,
    body: str | bytes,
    close_day: dt.date | None = None,
) -> Recorded:
    """Append received rows under ``licence_id``; identical replays write nothing."""
    if fetched_at.tzinfo is None:
        raise SectorFlowReceiptError("fetched_at_without_timezone")
    rows = parse_receipt(body)
    calendar_days: dict[dt.date, list[dt.date] | None] = {}
    placed: list[tuple[SectorFlowRow, dt.date]] = []
    for row in rows:
        anchor = min(fetched_at, row.vendor_updated_at)
        anchor_day = anchor.astimezone(BEIJING).date()
        if anchor_day not in calendar_days:
            calendar_days[anchor_day] = _open_days(conn, anchor_day)
        days = calendar_days[anchor_day]
        trade_date: dt.date | None
        if close_day is not None:
            if close_day not in (days or ()) or not close_observation(
                row.vendor_updated_at, close_day, fetched_at
            ):
                raise SectorFlowReceiptError("no_qualified_trade_date")
            trade_date = close_day
        else:
            trade_date = next((d for d in days or () if _published(d) <= anchor), None)
        if trade_date is None:
            raise SectorFlowReceiptError("no_qualified_trade_date")
        placed.append((row, trade_date))
    c = flows.c
    inserted = revised = unchanged = 0
    trade_dates: dict[dt.date, None] = {}
    for row, trade_date in placed:
        trade_dates[trade_date] = None
        fingerprint = _fingerprint(row)
        criteria = [
            c.kind == kind.value, c.trade_date == trade_date, c.sector_code == row.sector_code,
            c.source == PROVIDER, c.source_licence_id == licence_id,
        ]
        history = _history(conn, criteria)
        if any(stored.content_fingerprint == fingerprint for stored in history):
            unchanged += 1
            continue
        values: dict[str, Any] = {
            "kind": kind.value,
            "trade_date": trade_date,
            "sector_code": row.sector_code,
            "source": PROVIDER,
            "source_licence_id": licence_id,
            "revision": history[-1].revision + 1 if history else 0,
            "content_fingerprint": fingerprint,
            "fetched_at": fetched_at,
            "first_seen_at": history[0].first_seen_at if history else fetched_at,
            "vendor_updated_at": row.vendor_updated_at,
            "name": row.name,
            "leader_code": row.leader_code,
            "leader_name": row.leader_name,
            **row.values,
        }
        for _ in range(4):
            written = conn.execute(
                pg_insert(flows).values(**values).on_conflict_do_nothing().returning(c.revision)
            ).scalar_one_or_none()
            if written is not None:
                revised += 1 if history else 0
                inserted += 0 if history else 1
                break
            latest = _history(conn, criteria)
            if any(stored.content_fingerprint == fingerprint for stored in latest):
                unchanged += 1
                break
            values["revision"] = latest[-1].revision + 1
        else:
            raise SectorFlowReceiptError("revision_contended")
    return Recorded(inserted, revised, unchanged, tuple(sorted(trade_dates)))


def _text(value: Decimal | None) -> str | None:
    return None if value is None else format(Decimal(0) if value == 0 else value, "f")


def _order(rows: list[Row[Any]], sort: SectorSort) -> list[Row[Any]]:
    by_inflow = sort in (SectorSort.MAIN_NET_DESC, SectorSort.MAIN_NET_ASC)
    field = "inflow" if by_inflow else "change_pct"
    descending = sort in (SectorSort.MAIN_NET_DESC, SectorSort.CHANGE_PCT_DESC)

    def key(row: Row[Any]) -> tuple[int, Decimal, str]:
        value: Decimal | None = getattr(row, field)
        if value is None:
            return (1, Decimal(0), str(row.sector_code))
        return (0, -value if descending else value, str(row.sector_code))

    return sorted(rows, key=key)


def _item(row: Row[Any]) -> dict[str, Any]:
    leader = (
        {"security_code": row.leader_code, "name": row.leader_name, "change_pct": None}
        if row.leader_code and row.leader_name
        else None
    )
    return {
        "sector_code": row.sector_code,
        "name": row.name,
        "change_pct": _text(row.change_pct),
        "main_net": None,
        "amount": None,
        "up_count": None,
        "down_count": None,
        "leader": leader,
        "net_inflow": _text(row.net_inflow),
        "net_inflow_pct": _text(row.net_inflow_pct),
        "inflow": _text(row.inflow),
        "outflow": _text(row.outflow),
        "received_at": row.fetched_at.astimezone(BEIJING).isoformat(),
        "is_revision": row.revision > 0,
    }


def read_sector_fund_flows(
    conn: Connection,
    *,
    licence_id: uuid.UUID,
    kind: SectorKind,
    sort: SectorSort,
    limit: int,
    now: dt.datetime,
) -> dict[str, Any] | None:
    """Latest version per sector received by ``licence_id`` up to ``now``, or None."""
    c = flows.c
    ranked = (
        select(
            c.trade_date, c.sector_code, c.name, c.change_pct, c.inflow, c.outflow,
            c.net_inflow, c.net_inflow_pct, c.leader_code, c.leader_name, c.revision,
            c.fetched_at, c.vendor_updated_at,
            func.row_number().over(
                partition_by=(c.trade_date, c.sector_code), order_by=c.revision.desc(),
            ).label("position"),
        )
        .where(
            c.kind == kind.value, c.source == PROVIDER, c.source_licence_id == licence_id,
            c.fetched_at <= now, c.vendor_updated_at <= c.fetched_at,
        )
        .subquery()
    )
    latest = [
        row
        for row in conn.execute(select(ranked).where(ranked.c.position == 1)).all()
        if _published(row.trade_date) <= now
    ]
    if not latest:
        return None
    trade_date = max(row.trade_date for row in latest)
    page = _order([row for row in latest if row.trade_date == trade_date], sort)[:limit]
    first = min(row.fetched_at for row in page).astimezone(BEIJING).isoformat()
    observed = min(row.vendor_updated_at for row in page)
    gaps: list[dict[str, str]] = [
        {
            "key": f"sector_flows.{kind.value}.main_net",
            "reason": GapReason.NO_SOURCE.value,
            "message": "来源不提供主力净流入口径，改按流入资金排序",
        }
    ]
    expected = _qualified_day(conn, now)
    if expected is not None and expected > trade_date:
        pending = (
            f"{expected.isoformat()} 的板块资金尚无本人回执，显示 {trade_date.isoformat()}"
        )
        gaps.append(
            {
                "key": f"sector_flows.{kind.value}.{expected.isoformat()}",
                "reason": GapReason.NOT_YET_PUBLISHED.value,
                "message": pending,
            }
        )
    taxonomy = TAXONOMY[kind]
    return {
        "kind": kind.value,
        "taxonomy": taxonomy.value if taxonomy is not None else None,
        "trade_date": trade_date.isoformat(),
        "items": [_item(row) for row in page],
        "sources": [{"provider": PROVIDER, "endpoint": ENDPOINTS[kind], "fetched_at": first}],
        "data_status": DataStatus.PARTIAL.value,
        "data_as_of": observed.astimezone(BEIJING).isoformat(),
        "gaps": gaps,
        "query_as_of": now.astimezone(BEIJING).isoformat(),
    }
