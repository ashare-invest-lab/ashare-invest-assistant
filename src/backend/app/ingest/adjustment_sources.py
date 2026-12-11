"""Fetch Mairui adjustment evidence through the existing ingest authority and egress."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Engine

from app.ingest import daily_bars, daily_lists, egress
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


@dataclass(frozen=True)
class MairuiAdjustmentSource:
    engine: Engine
    core: IngestCore
    owner: UUID
    licence: UUID
    clock: Callable[[], dt.datetime]
    authorize: Callable[[], None]
    begin_attempt: Callable[[], None]
    receive: Callable[[bytes], None]
    deadline: dt.datetime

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
            with self.engine.connect() as conn:
                if _halted(conn, is_routine=True) or _halted(conn, is_routine=False):
                    raise egress.EgressDenied("halt_present")
                if active_licence_id(conn, self.owner, self.clock()) != self.licence:
                    raise egress.EgressDenied("licence_unavailable")
            self.authorize()

        def allowed() -> bool:
            preflight()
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
            # P2 applies the existing global and history limits, priority and operator pause.
            return egress.mairui_get(
                engine=self.engine,
                core=self.core,
                lease=lease,
                user_id=self.owner,
                licence_id=self.licence,
                path=path,
                secret=secret,
                query=query,
                priority=Priority.P2,
                clock=self.clock,
                stop=daily_lists.STOP,
                halt=daily_bars.HALT,
                decimal=True,
                preflight=preflight,
                wire_allowed=allowed,
                wire_deadline=self.deadline,
                on_raw_response=self.receive,
                persist_network_backoff=True,
            )
