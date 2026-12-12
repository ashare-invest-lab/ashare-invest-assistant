"""Fetch Mairui adjustment evidence through the existing ingest authority and egress."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from redis import RedisError
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from app.common.errors import AppError
from app.config import ConfigError
from app.ingest import daily_bars, daily_lists, egress, egress_limiter
from app.ingest.adjusted_jnfh_package import JNFH
from app.ingest.core import IngestCore
from app.ingest.daily_bars_consumer import _halted
from app.ingest.state import Priority
from app.marketdata.daily_snapshot import active_licence_id

SH_SZ_CODE = daily_bars.SH_SZ_CODE
HISTORY_DB = "/hsstock/history/{code}/d/b/"


def check_stop() -> None:
    if any(
        path.exists()
        for path in (
            daily_lists.STOP,
            daily_lists.HALT,
            daily_bars.HALT,
            daily_bars.ROUTINE_HALT,
        )
    ):
        raise egress.EgressDenied("halt_present")


def require_wire_licence(conn: Connection, owner: UUID, licence: UUID, now: dt.datetime) -> None:
    if active_licence_id(conn, owner, now) == licence:
        return
    if active_licence_id(conn, owner, now, include_paused=True) == licence:
        raise egress.EgressDenied("shared_pause")
    raise egress.EgressDenied("licence_unavailable")


@dataclass(frozen=True)
class MairuiAdjustmentSource:
    engine: Engine
    core: IngestCore | None
    owner: UUID
    licence: UUID
    clock: Callable[[], dt.datetime]
    authorize: Callable[[], None]
    begin_attempt: Callable[[], None]
    receive: Callable[[bytes], None]
    deadline: dt.datetime
    priority: Priority = Priority.P2
    read_deadline: dt.datetime | None = None
    reserve: Callable[[], None] | None = None
    cancel: Callable[[], None] | None = None
    observe: Callable[[str, dict[str, object]], None] | None = None

    def jnfh(self, code: str) -> egress.EgressResult:
        self._check_code(code)
        return self._get(JNFH.format(code=code[:6]))

    def hs_history_db(self, code: str, st: dt.date, et: dt.date) -> egress.EgressResult:
        self._check_code(code)
        if st > et:
            raise ValueError("invalid_history_window")
        return self._get(HISTORY_DB.format(code=code), daily_bars.history_query(st, et))

    @staticmethod
    def _check_code(code: str) -> None:
        if SH_SZ_CODE.fullmatch(code) is None:
            raise ValueError("invalid_adjustment_identity")

    def _get(self, path: str, query: str = "") -> egress.EgressResult:
        def preflight() -> None:
            check_stop()
            if self.core is None:
                raise egress.EgressDenied("core_unavailable")
            if self.priority == Priority.P1 and self.core.scheduler.has_pending_before(Priority.P1):
                raise egress.EgressDenied("higher_priority_pending")
            self.authorize()
            with self.engine.connect() as conn:
                if _halted(conn, is_routine=True) or _halted(conn, is_routine=False):
                    raise egress.EgressDenied("halt_present")
                require_wire_licence(conn, self.owner, self.licence, self.clock())

        def reserve() -> None:
            preflight()
            if self.reserve is not None:
                self.reserve()

        def allowed() -> bool:
            preflight()
            # The limiter charge is already durable here. An intervening pause refunds it.
            try:
                if wait := egress_limiter.pause(self.engine):
                    raise egress.EgressDenied("shared_pause", until=wait.until)
                egress.check_operator_pause()
            except (SQLAlchemyError, RedisError, ConfigError, AppError):
                raise egress.EgressDenied("shared_limiter_unavailable") from None
            return True

        preflight()
        with egress.single_egress(self.engine) as lease:
            if lease is None:
                raise egress.EgressDenied("single_egress_not_held")
            preflight()
            try:
                secret = daily_lists.credential(self.engine, self.licence)
            except Exception:  # noqa: BLE001 - credential storage errors can include private details
                raise egress.EgressDenied("licence_unavailable") from None
            if not secret:
                raise egress.EgressDenied("licence_unavailable")
            self.begin_attempt()
            # CLI and prefetch default to P2. Both priorities use the shared and licence limits.
            result = egress.mairui_get(
                engine=self.engine,
                core=self.core,
                lease=lease,
                user_id=self.owner,
                licence_id=self.licence,
                path=path,
                secret=secret,
                query=query,
                priority=self.priority,
                clock=self.clock,
                stop=daily_lists.STOP,
                halt=daily_bars.HALT,
                decimal=True,
                preflight=preflight,
                wire_allowed=allowed,
                before_send=reserve if self.reserve is not None else None,
                on_pre_send_refusal=self.cancel,
                on_transport=self.observe,
                wire_deadline=self.deadline,
                read_deadline=self.read_deadline,
                on_raw_response=self.receive,
                persist_network_backoff=True,
            )
            if self.read_deadline is not None and self.clock() >= self.read_deadline:
                raise TimeoutError("read_deadline_exceeded")
            return result
