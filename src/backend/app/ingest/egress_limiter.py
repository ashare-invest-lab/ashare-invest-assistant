"""Shared pacing and pause state for the sole Mairui wire path."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from typing import cast

from sqlalchemy import Connection, Engine, case, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db.tables.licences import mairui_egress_limits as limits

WINDOW = dt.timedelta(seconds=60)
WINDOW_US = 60_000_000
PROVIDER = "provider"
HISTORY = "history"
HISTORY_FULL_PREFIXES = (
    "/hsstock/history/full/",
    "/hsindex/history/full/",
    "/bj/history/full/",
)


@dataclass(frozen=True)
class Slot:
    token: uuid.UUID
    admitted_at: dt.datetime
    scopes: tuple[str, ...]
    quota_units: int = 1


@dataclass(frozen=True)
class Wait:
    now: dt.datetime
    until: dt.datetime
    paused: bool = False


def _clock(conn: Connection) -> dt.datetime:
    return cast(dt.datetime, conn.execute(select(func.clock_timestamp())).scalar_one())


def _gap(per_minute: int, previous_units: int, current_units: int) -> dt.timedelta:
    # Charging both ends of each gap (with one base unit shared) bounds every
    # rolling interval, including one beginning on a multi-unit request.
    units = previous_units + current_units - 1
    return dt.timedelta(microseconds=(WINDOW_US * units + per_minute - 1) // per_minute)


def _quota_policy(path: str) -> tuple[str | None, int]:
    # T003 capability report §6. Match an operation segment, not similarly named routes.
    family, separator, route = path.lstrip("/").partition("/")
    if family != "factor" or not separator:
        return None, 1
    operation = route.split("/", 1)[0]
    units = {
        "batch": 10, "screen": 10, "all": 5, "history": 5,
        "rank": 3, "top": 3, "percentile": 3,
    }.get(operation, 1)
    return (f"/factor/{operation}/" if units > 1 else None), units


def _pacing_rates(
    licence_id: uuid.UUID, per_minute: int, path: str, *,
    shared_per_minute: int, history_full_per_minute: int, history_per_minute: int | None,
) -> dict[str, int]:
    rates = {PROVIDER: shared_per_minute, f"licence:{licence_id}": per_minute}
    if history_per_minute is not None:
        rates[HISTORY] = history_per_minute
    for prefix in HISTORY_FULL_PREFIXES:
        if path.startswith(prefix):
            rates[prefix] = history_full_per_minute
            break
    return rates


def pause(engine: Engine) -> Wait | None:
    """Reject a durable pause before opening a socket."""
    c = limits.c
    with engine.connect() as conn:
        until = conn.scalar(select(c.paused_until).where(c.scope == PROVIDER))
        if until is not None and until > (now := _clock(conn)):
            return Wait(now, until, paused=True)
    return None


def reserve(
    engine: Engine, licence_id: uuid.UUID, per_minute: int, path: str, *,
    shared_per_minute: int, history_full_per_minute: int, history_per_minute: int | None = None,
) -> Slot | Wait:
    """Reserve immediately before the GET. Caller still holds the shared egress lease."""
    quota_scope, units = _quota_policy(path)
    rates = _pacing_rates(
        licence_id, per_minute, path, shared_per_minute=shared_per_minute,
        history_full_per_minute=history_full_per_minute, history_per_minute=history_per_minute,
    )
    scopes = (*rates, quota_scope) if quota_scope is not None else tuple(rates)
    c = limits.c
    with engine.begin() as conn:
        query = select(limits).where(c.scope.in_(scopes)).order_by(c.scope).with_for_update()
        rows = {row.scope: row for row in conn.execute(query)}
        if missing := set(scopes) - rows.keys():
            conn.execute(
                insert(limits).values([{"scope": scope} for scope in sorted(missing)])
                .on_conflict_do_nothing(index_elements=[c.scope])
            )
            rows = {row.scope: row for row in conn.execute(query)}
        now = _clock(conn)
        provider = rows[PROVIDER]
        if provider.token is not None:
            # A previous process vanished with an unresolved GET. Its lease is
            # gone, so wait a full window from the first observer of the crash.
            until = max(now + WINDOW, provider.paused_until or now)
            conn.execute(update(limits).where(c.scope == PROVIDER)
                         .values(token=None, wire_charged=False, paused_until=until))
            return Wait(now, until, paused=True)
        if provider.paused_until is not None and provider.paused_until > now:
            return Wait(now, provider.paused_until, paused=True)
        if any(units > rate for scope, rate in rates.items() if not scope.startswith("/")):
            return Wait(now, now + WINDOW)
        earliest = max(
            row.finished_at + _gap(
                rates[scope], row.last_quota_units, 1 if scope.startswith("/") else units,
            )
            if row.finished_at is not None else now
            for scope, row in rows.items()
            if scope in rates
        )
        if earliest > now:
            return Wait(now, earliest)
        token = uuid.uuid4()
        conn.execute(update(limits).where(c.scope == PROVIDER).values(token=token))
        return Slot(token, now, scopes, units)


def mark_wire(engine: Engine, slot: Slot) -> None:
    """Durably charge one attempted HTTP and its documented quota units before sending."""
    c = limits.c
    with engine.begin() as conn:
        token, charged = conn.execute(
            select(c.token, c.wire_charged).where(c.scope == PROVIDER).with_for_update()
        ).one()
        if token != slot.token or charged:
            raise RuntimeError("egress_wire_charge_not_owned")
        conn.execute(update(limits).where(c.scope.in_(slot.scopes)).values(
            http_attempts=c.http_attempts + 1,
            quota_units=c.quota_units + slot.quota_units,
            last_quota_units=case((c.scope.startswith("/"), 1), else_=slot.quota_units),
            wire_charged=(c.scope == PROVIDER),
        ))


def settle(
    engine: Engine, slot: Slot, *, stop_for: dt.timedelta | None = None,
    authorization_refused: bool = False,
) -> None:
    """Persist the next safe send time, or retain the unresolved marker on failure."""
    c = limits.c
    with engine.begin() as conn:
        owner = conn.scalar(select(c.token).where(c.scope == PROVIDER).with_for_update())
        if owner != slot.token:
            raise RuntimeError("egress_slot_ownership_lost")
        now = max(slot.admitted_at, _clock(conn))
        values: dict[str, object] = {"finished_at": now, "token": None, "wire_charged": False}
        if authorization_refused:
            # mark_wire committed under this slot, but transport was never entered.
            values.update(
                http_attempts=c.http_attempts - 1, quota_units=c.quota_units - slot.quota_units
            )
        if stop_for is not None:
            values["paused_until"] = case((c.scope == PROVIDER, now + stop_for))
        conn.execute(update(limits).where(c.scope.in_(slot.scopes)).values(**values))
