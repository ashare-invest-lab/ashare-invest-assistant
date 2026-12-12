"""Generate today's owned factors after the local gbbq version transaction commits."""
from bisect import bisect_left
from datetime import date, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, func, select

from app.db.tables.market import trading_calendar
from app.features import horizon_adjust_factors as af
from app.ingest.gbbq import BareGbbqSnapshot
from app.ingest.horizon_adjust_inputs import (
    latest_complete_observation,
    lock_rights,
    register_reference_close,
    register_rights,
    rights_heads,
    source_evidence,
)
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_finality import effective_daily_bars
from app.marketdata.daily_snapshot import (
    ANALYZE_AS_OF,
    FINAL_AFTER,
    _at,
    _calendar_dates,
    _has_ohlc,
    _sessions,
    active_licence_id,
)

TRANSFORM = "owned-gbbq-cumulative-v1"


def _scope_licence(conn: Connection, owner: UUID, code: str, day: date, now: datetime) -> UUID:
    licence = active_licence_id(conn, owner, now)
    if licence is None or code not in daily_universe(conn, owner, day):
        raise ValueError("owned_scope_required")
    return licence


def _window(conn: Connection, start: date, anchor: date, rights: list[RowMapping],
            ) -> tuple[list[date], list[RowMapping]]:
    """Include a preceding session for every selected event, even at the left edge."""
    while True:
        selected = [r for r in rights if start <= r.data_date <= anchor]
        if not selected:
            return [], []
        earliest = min(r.data_date for r in selected)
        previous = conn.scalar(select(func.max(trading_calendar.c.date)).where(
            trading_calendar.c.date < earliest, trading_calendar.c.is_open.is_(True)))
        if previous is None:
            raise ValueError("reference_calendar_missing")
        if previous >= start:
            break
        start = previous
    sessions = _sessions(_calendar_dates(conn, start, anchor), start, anchor)
    if not sessions or sessions[-1] != anchor.isoformat():
        raise ValueError("window_calendar_incomplete")
    return [date.fromisoformat(day) for day in sessions], selected


def _bars(conn: Connection, code: str, licence: UUID, required: set[date], now: datetime,
          ) -> dict[date, RowMapping]:
    daily_bars = effective_daily_bars(conn, now)
    c = daily_bars.c
    rows = conn.execute(select(daily_bars).where(
        c.code == code, c.trade_date.in_(required), c.adj_type == "none",
        c.source == "mairui", c.source_licence_id == licence, c.is_suspended.is_(False),
        c.fetched_at <= now,
    )).mappings()
    bars = {r.trade_date: r for r in rows if _has_ohlc(r) and r.close > 0
            and r.fetched_at >= _at(r.trade_date, FINAL_AFTER)}
    if bars.keys() != required:
        raise ValueError("reference_bar_required")
    return bars


def produce_owned_close(
    engine: Engine, *, owner: UUID, code: str, start: date, snapshot: BareGbbqSnapshot,
    complete_sha256: str | None = None,
) -> UUID | None:
    """Register a local observation, then read its committed event set before deriving."""
    with engine.begin() as conn:
        now = af._persisted_at(conn)
        anchor = now.astimezone(af.BEIJING).date()
        cutoff = _at(anchor, ANALYZE_AS_OF)
        af._require(start <= anchor and now < cutoff, "registration_outside_cutoff")
        licence = _scope_licence(conn, owner, code, anchor, now)
        registered = register_rights(conn, owner=owner, code=code, snapshot=snapshot,
                                     complete_sha256=complete_sha256, cutoff=cutoff)

    with engine.begin() as conn:
        lock_rights(conn, owner, code)
        now = af._persisted_at(conn)
        af._require(now < cutoff and _scope_licence(conn, owner, code, anchor, now) == licence,
                    "derivation_outside_scope")
        complete = latest_complete_observation(conn, owner, code)
        complete_id = complete.id if complete is not None else None
        af._require(complete_id == registered.complete_observation_id,
                    "complete_observation_changed_after_commit")
        heads = rights_heads(conn, owner, code)
        af._require({r.id for r in heads.values()} == registered.heads,
                    "event_set_changed_after_commit")
        active = [row for row in heads.values() if row.payload.get("retracted") is not True]
        days, selected = _window(conn, start, anchor, active)
        if not selected:
            return None
        af._require(all(r.data_date in registered.observed_dates for r in selected),
                    "replacement_snapshot_incomplete")
        required = {anchor}
        for row in selected:
            index = bisect_left(days, row.data_date)
            af._require(index > 0, "reference_calendar_missing")
            required.add(days[index - 1])
        bars = _bars(conn, code, licence, required, now)
        bar_ids = [register_reference_close(conn, owner=owner, licence=licence, code=code,
                                           bar=bars[day], now=now) for day in sorted(bars)]
        evidence = source_evidence(snapshot)
        version = af.produce_adjust_factors(
            conn, user_id=owner, licence_id=licence, code=code, trade_dates=days,
            ex_rights_version_ids=[cast(UUID, r.id) for r in selected],
            daily_bar_version_ids=bar_ids, transform_version=TRANSFORM,
            algo_audit={"calendar_source": "trading_calendar", "price_basis": "own_unadjusted"},
            integrity_audit={"evidence": evidence, "source_receipt": af.horizon_hash_v1(evidence)},
        )
        af._require(af._persisted_at(conn) < cutoff, "derivation_outside_cutoff")
        return version
