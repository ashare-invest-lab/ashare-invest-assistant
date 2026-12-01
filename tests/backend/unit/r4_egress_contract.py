"""Test-only contract adapter for the proposed readers."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine

from app.ingest import egress
from app.ingest.core import IngestCore
from app.ingest.state import Priority

Window = tuple[dt.date, dt.date]
_MONEYFLOW = "/hsstock/history/transaction/{code}/"
_INCOME = "/hsstock/financial/income/{code}/"


def _within_window(requested: Window | None, allowed: Window | None) -> bool:
    if requested is None or allowed is None:
        return requested is allowed
    return allowed[0] <= requested[0] <= requested[1] <= allowed[1]


@dataclass(frozen=True)
class Authorization:
    authorization_id: uuid.UUID
    kind: str
    licence_id: uuid.UUID
    user_id: uuid.UUID
    dataset: str
    endpoint_template: str
    subjects: frozenset[str]
    request_window: Window | None
    max_calls: int
    not_before: dt.datetime
    expires_at: dt.datetime


@dataclass
class CallLedger:
    calls: dict[uuid.UUID, int] = field(default_factory=dict)


@dataclass(frozen=True)
class StopPaths:
    stop: Path
    shared: Path
    domain: Path


@dataclass(frozen=True)
class Readers:
    engine: Engine
    core: IngestCore
    clock: Callable[[], dt.datetime]
    stops: StopPaths
    ledger: CallLedger
    wire_value: str
    transport: Callable[..., tuple[int, object]]
    on_response: Callable[[object], None]

    def moneyflow(
        self, grant: Authorization | None, *, code: str, window: Window | None,
        user_id: uuid.UUID, licence_id: uuid.UUID,
    ) -> egress.EgressResult:
        query = f"?st={window[0]:%Y%m%d}&et={window[1]:%Y%m%d}" if window else ""
        return self._read(
            grant, "moneyflow", _MONEYFLOW, code[:6], code, window, user_id, licence_id, query,
        )

    def income(
        self, grant: Authorization | None, *, code: str, window: Window | None,
        user_id: uuid.UUID, licence_id: uuid.UUID,
    ) -> egress.EgressResult:
        return self._read(
            grant, "income", _INCOME, code, code, window, user_id, licence_id, "",
        )

    def _read(
        self, grant: Authorization | None, dataset: str, template: str, path_code: str,
        subject: str, window: Window | None, user_id: uuid.UUID, licence_id: uuid.UUID,
        query: str,
    ) -> egress.EgressResult:
        if (
            grant is None
            or grant.kind != "r4_reader"
            or grant.licence_id != licence_id
            or grant.user_id != user_id
            or grant.dataset != dataset
            or grant.endpoint_template != template
            or subject not in grant.subjects
            or not _within_window(window, grant.request_window)
        ):
            raise egress.EgressDenied("licence_unavailable")

        def check_grant() -> None:
            if (
                not grant.not_before <= self.clock() < grant.expires_at
                or self.ledger.calls.get(grant.authorization_id, 0) >= grant.max_calls
            ):
                raise egress.EgressDenied("licence_unavailable")
            if self.stops.domain.exists():
                raise egress.EgressDenied("halt_present")

        def count_send() -> None:
            check_grant()
            calls = self.ledger.calls
            calls[grant.authorization_id] = calls.get(grant.authorization_id, 0) + 1

        check_grant()
        with egress.single_egress(self.engine) as lease:
            return egress.mairui_get(
                lease=lease, core=self.core, engine=self.engine, licence_id=licence_id,
                user_id=user_id, path=template.format(code=path_code), secret=self.wire_value,
                priority=Priority.P1, clock=self.clock, stop=self.stops.stop,
                halt=self.stops.shared, query=query, decimal=True, transport=self.transport,
                before_send=count_send, on_response=self.on_response,
            )
