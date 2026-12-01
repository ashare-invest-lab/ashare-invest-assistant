"""Point-in-time reads and per-share reconciliation for M2/M7."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.engine import Connection, RowMapping

from app.db.tables.market import adj_factor_versions, ex_rights_events, trading_calendar
from app.ingest.gbbq import ref_price

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _visible_factor(
    conn: Connection, code: str, licence: UUID, day: date, as_of: datetime
) -> RowMapping | None:
    if as_of.utcoffset() is None:
        raise ValueError("as_of must have a timezone")
    if day > as_of.astimezone(SHANGHAI).date():
        return None
    v = adj_factor_versions.c
    return (
        conn.execute(
            select(adj_factor_versions)
            .where(
                v.code == code,
                v.trade_date == day,
                v.source == "mairui",
                v.source_licence_id == licence,
                v.first_seen_at <= as_of,
            )
            .order_by(v.first_seen_at.desc())
            .limit(1)
        )
        .mappings()
        .one_or_none()
    )


def qfq_close(
    conn: Connection, code: str, licence: UUID, day: date, anchor: date, as_of: datetime
) -> Decimal | None:
    """Anchor is an explicit trading day. Never fill a missing anchor by carrying forward."""
    if day > anchor:
        return None
    old = _visible_factor(conn, code, licence, day, as_of)
    if old is not None and day == anchor:
        return Decimal(old.raw_close)
    current = _visible_factor(conn, code, licence, anchor, as_of)
    if old is None or current is None:
        return None
    return Decimal(old.raw_close * old.factor / current.factor)


@dataclass(frozen=True)
class Comparison:
    source: str
    snapshot_sha256: str
    implied: Decimal
    reference: Decimal
    matches: bool


def compare_event(
    conn: Connection, code: str, licence: UUID, ex_day: date, as_of: datetime
) -> list[Comparison]:
    """Compare each distinct visible snapshot against the implied ex-rights reference in yuan."""
    previous = conn.scalar(
        select(func.max(trading_calendar.c.date)).where(
            trading_calendar.c.is_open, trading_calendar.c.date < ex_day
        )
    )
    if previous is None:
        return []
    implied = qfq_close(conn, code, licence, previous, ex_day, as_of)
    before = _visible_factor(conn, code, licence, previous, as_of)
    if implied is None or before is None:
        return []
    e = ex_rights_events.c
    rows = conn.execute(
        select(ex_rights_events)
        .where(
            e.code == code,
            e.ex_date == ex_day,
            e.registered_at <= as_of,
            or_(
                e.source == "tdx_gbbq",
                (e.source == "mairui_jnfh")
                & (e.source_licence_id == licence)
                & (e.announced_on <= as_of.astimezone(SHANGHAI).date()),
            ),
        )
        .order_by(e.source, e.registered_at, e.snapshot_sha256)
    ).mappings()
    result = []
    for event in rows:
        reference = ref_price(
            before.raw_close,
            event.cash_per_share,
            event.rights_price,
            event.bonus_ratio,
            event.rights_ratio,
        )
        result.append(
            Comparison(
                event.source,
                event.snapshot_sha256,
                implied,
                reference,
                abs(reference - implied) <= Decimal("0.01"),
            )
        )
    return result
