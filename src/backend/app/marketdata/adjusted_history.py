"""Point-in-time reads and per-share reconciliation for M2/M7."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.engine import Connection

from app.db.tables.horizon import horizon_input_versions
from app.db.tables.licences import user_data_licences
from app.db.tables.market import ex_rights_events, trading_calendar
from app.features.horizon_adjust_factors import read_adjustment_factors
from app.ingest.gbbq import ref_price

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _event_snapshot(
    conn: Connection, code: str, licence: UUID, day: date, as_of: datetime
) -> str | None:
    e = ex_rights_events.c
    snapshot = conn.scalar(
        select(e.snapshot_sha256)
        .where(
            e.code == code,
            e.ex_date <= day,
            e.registered_at <= as_of,
            or_(
                e.source == "tdx_gbbq",
                (e.source == "mairui_jnfh")
                & (e.source_licence_id == licence)
                & (e.announced_on <= as_of.astimezone(SHANGHAI).date()),
            ),
        )
        .order_by(e.registered_at.desc())
        .limit(1)
    )
    return cast(str, snapshot) if snapshot is not None else None


def _owner(conn: Connection, licence: UUID) -> UUID | None:
    owner = conn.scalar(
        select(user_data_licences.c.user_id).where(user_data_licences.c.id == licence)
    )
    return cast(UUID, owner) if owner is not None else None


def _factor(
    conn: Connection, *, code: str, licence: UUID, day: date, as_of: datetime, snapshot: str,
    anchor: date | None = None,
) -> Decimal | None:
    owner = _owner(conn, licence)
    if owner is None:
        return None
    bundle = read_adjustment_factors(
        conn,
        user_id=owner,
        licence_id=licence,
        code=code,
        dates=[day],
        as_of=as_of,
        snapshot_sha256=snapshot,
        anchor=anchor,
    )
    if not bundle.factors:
        return None
    return Decimal(bundle.factors[0]["value"])


def _raw_close_visible(
    conn: Connection, *, user_id: UUID, licence: UUID, code: str, day: date, as_of: datetime
) -> Decimal | None:
    h = horizon_input_versions.c
    row = conn.execute(
        select(h.payload)
        .where(
            h.user_id == user_id,
            h.licence_id == licence,
            h.kind == "daily_bar",
            h.source == "mairui",
            h.scope == "per_licence",
            h.code == code,
            h.data_date == day,
            h.available_at <= as_of,
        )
        .order_by(h.first_seen_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if not isinstance(row, dict) or row.get("adj_type") != "none":
        return None
    try:
        value = Decimal(str(row["close"]))
    except (KeyError, ValueError, ArithmeticError):
        return None
    return value if value > 0 else None


def qfq_close(
    conn: Connection, code: str, licence: UUID, day: date, anchor: date, as_of: datetime
) -> Decimal | None:
    """Anchor is an explicit trading day. Never fill a missing anchor by carrying forward."""
    if as_of.utcoffset() is None or day > anchor:
        return None
    snapshot = _event_snapshot(conn, code, licence, anchor, as_of)
    if snapshot is None:
        return None
    old_factor = _factor(
        conn, code=code, licence=licence, day=day, as_of=as_of, snapshot=snapshot, anchor=anchor
    )
    current_factor = _factor(
        conn, code=code, licence=licence, day=anchor, as_of=as_of, snapshot=snapshot, anchor=anchor
    )
    if old_factor is None or current_factor is None:
        return None
    owner = _owner(conn, licence)
    if owner is None:
        return None
    raw = _raw_close_visible(conn, user_id=owner, licence=licence, code=code, day=day, as_of=as_of)
    if raw is None:
        return None
    return raw * old_factor / current_factor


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
    owner = _owner(conn, licence)
    if owner is None:
        return []
    raw_previous = _raw_close_visible(
        conn, user_id=owner, licence=licence, code=code, day=previous, as_of=as_of
    )
    implied = qfq_close(conn, code, licence, previous, ex_day, as_of)
    if raw_previous is None or implied is None:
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
            raw_previous,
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
