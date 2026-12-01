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


@dataclass(frozen=True)
class Wait:
    now: dt.datetime
    until: dt.datetime
    paused: bool = False


def _clock(conn: Connection) -> dt.datetime:
    return cast(dt.datetime, conn.execute(select(func.clock_timestamp())).scalar_one())


def _gap(per_minute: int) -> dt.timedelta:
    return dt.timedelta(microseconds=(WINDOW_US + per_minute - 1) // per_minute)


def _gaps(
    licence_id: uuid.UUID, per_minute: int, path: str, *,
    shared_per_minute: int, history_full_per_minute: int,
) -> dict[str, dt.timedelta]:
    gaps = {
        PROVIDER: _gap(shared_per_minute),
        f"licence:{licence_id}": _gap(min(per_minute, shared_per_minute)),
    }
    for prefix in HISTORY_FULL_PREFIXES:
        if path.startswith(prefix):
            gaps[prefix] = _gap(history_full_per_minute)
            break
    return gaps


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
    shared_per_minute: int, history_full_per_minute: int,
) -> Slot | Wait:
    """Reserve immediately before the GET. Caller still holds the shared egress lease."""
    gaps = _gaps(
        licence_id, per_minute, path, shared_per_minute=shared_per_minute,
        history_full_per_minute=history_full_per_minute,
    )
    c = limits.c
    with engine.begin() as conn:
        query = select(limits).where(c.scope.in_(gaps)).order_by(c.scope).with_for_update()
        rows = {row.scope: row for row in conn.execute(query)}
        if missing := gaps.keys() - rows.keys():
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
                         .values(token=None, paused_until=until))
            return Wait(now, until, paused=True)
        if provider.paused_until is not None and provider.paused_until > now:
            return Wait(now, provider.paused_until, paused=True)
        earliest = max(
            row.finished_at + gaps[scope] if row.finished_at is not None else now
            for scope, row in rows.items()
        )
        if earliest > now:
            return Wait(now, earliest)
        token = uuid.uuid4()
        conn.execute(update(limits).where(c.scope == PROVIDER).values(token=token))
        return Slot(token, now, tuple(gaps))


def settle(engine: Engine, slot: Slot, *, stop_for: dt.timedelta | None = None) -> None:
    """Persist the next safe send time, or retain the unresolved marker on failure."""
    c = limits.c
    with engine.begin() as conn:
        owner = conn.scalar(select(c.token).where(c.scope == PROVIDER).with_for_update())
        if owner != slot.token:
            raise RuntimeError("egress_slot_ownership_lost")
        now = max(slot.admitted_at, _clock(conn))
        values: dict[str, object] = {"finished_at": now, "token": None}
        if stop_for is not None:
            values["paused_until"] = case((c.scope == PROVIDER, now + stop_for))
        conn.execute(update(limits).where(c.scope.in_(slot.scopes)).values(**values))
