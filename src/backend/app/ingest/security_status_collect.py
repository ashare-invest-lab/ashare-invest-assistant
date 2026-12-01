"""One M5/M6 request using an already bound ingest core and shared egress lease."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, select

from app.db.tables.market import securities
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_lists import DailyHaltError
from app.ingest.security_status import StatusRequest
from app.ingest.security_status_store import record_status
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import active_licence_id
from app.master.daily_delivery import upstream_halted


@dataclass(frozen=True)
class StatusEgress:
    engine: Engine
    core: IngestCore
    lease: egress.EgressLease
    user_id: uuid.UUID
    licence_id: uuid.UUID
    clock: Callable[[], dt.datetime]
    stop: Path
    halt: Path


def collect_status(
    request: StatusRequest,
    live: StatusEgress,
    *,
    shared_budget_check: Callable[[], None],
    credential_loader: Callable[[Engine, uuid.UUID], str],
    sender: Callable[..., tuple[int, object]],
) -> int:
    """Run one bounded collection. The caller supplies the existing shared gate."""
    # U12: Beijing exchange endpoint coverage remains unverified.
    if request.code.endswith(".BJ"):
        raise DailyHaltError("security status provider coverage is unverified for this exchange")
    requested_at = live.clock()
    if requested_at.utcoffset() is None:
        raise ValueError("security status collection requires a time zone")
    if live.core.engine is not live.engine:
        raise egress.EgressDenied("core_unavailable")
    local = requested_at.astimezone(BEIJING)

    def before_send() -> None:
        if live.stop.exists() or live.halt.exists():
            raise egress.EgressDenied("halt_present")
        shared_budget_check()
        now = live.clock()
        stamp = now.astimezone(BEIJING)
        if (
            stamp.date() != local.date()
            or (request.end is not None and request.end > stamp.date())
            or (request.source == "mairui" and stamp.time() < dt.time(1))
        ):
            raise DailyHaltError("security status collection is outside its observation window")
        if any(
            live.core.scheduler.peek(licence, priority) is not None
            for licence in live.core.licences
            for priority in (Priority.P0, Priority.P1)
        ):
            raise egress.EgressDenied("core_denied")
        with live.engine.connect() as conn:
            if upstream_halted(conn):
                raise egress.EgressDenied("halt_present")
            if active_licence_id(conn, live.user_id, now) != live.licence_id:
                raise egress.EgressDenied("licence_unavailable")
            offering = conn.scalar(
                select(securities.c.code).where(
                    securities.c.code == request.code, securities.c.type == "stock"
                )
            )
            if offering is None:
                raise DailyHaltError("security status requires an exchange master security")

    before_send()
    try:
        credential = credential_loader(live.engine, live.licence_id)
    except Exception:  # noqa: BLE001 - the caller must not receive credential diagnostics
        raise DailyHaltError("security status credential unavailable") from None
    try:
        response = daily_lists.daily_bars_seam(
            egress.mairui_get,
            lease=live.lease,
            core=live.core,
            engine=live.engine,
            licence_id=live.licence_id,
            user_id=live.user_id,
            path=request.path,
            secret=credential,
            priority=Priority.P2,
            clock=live.clock,
            stop=live.stop,
            halt=live.halt,
            sender=sender,
            query=request.query,
            decimal=True,
            preflight=before_send,
            before_send=before_send,
        )
        if response.signal is not Signal.OK or response.status != 200:
            raise DailyHaltError("security status upstream did not return usable data")
        first_seen_at = live.clock()
        if first_seen_at.astimezone(BEIJING).date() != local.date():
            raise DailyHaltError("security status collection crossed its observation day")
        with live.engine.begin() as conn:
            return record_status(
                conn, request, response.body, first_seen_at=first_seen_at, credential=credential
            )
    finally:
        credential = ""
