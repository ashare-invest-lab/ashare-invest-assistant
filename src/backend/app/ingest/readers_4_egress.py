"""Single-request Mairui egress for stock fund flow and income statements."""

from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.ingest import daily_lists, egress, runtime
from app.ingest.core import IngestCore
from app.ingest.state import Priority

FUND_FLOW_HALT = Path("/run/aia/state/halt/mairui-fund-flow.HALTED")
FINANCIAL_INCOME_HALT = Path("/run/aia/state/halt/mairui-financial-income.HALTED")

type Transport = Callable[..., tuple[int, object]]


class _TransportOptions(TypedDict, total=False):
    transport: Transport


def _require_sh_sz_code(code: str) -> None:
    if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}\.(SH|SZ)", code):
        raise ValueError("expected a six-digit SH or SZ code")


def _date_query(st: str | None, et: str | None) -> str:
    if st is None and et is None:
        return ""
    if (
        not isinstance(st, str)
        or not isinstance(et, str)
        or not re.fullmatch(r"[0-9]{8}", st)
        or not re.fullmatch(r"[0-9]{8}", et)
    ):
        raise ValueError("st and et must be provided together as YYYYMMDD")
    try:
        start, end = dt.date.fromisoformat(st), dt.date.fromisoformat(et)
    except ValueError:
        raise ValueError("st and et must be valid dates") from None
    if start > end:
        raise ValueError("st must be on or before et")
    return f"?st={st}&et={et}"


def _fetch(
    *,
    engine: Engine,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    clock: Callable[[], dt.datetime],
    core: IngestCore | None,
    transport: Transport | None,
    path: str,
    domain_halt: Path,
    query: str = "",
) -> egress.EgressResult:
    stop, halt = daily_lists.STOP, daily_lists.HALT

    def check_gates() -> None:
        for gate in (stop, halt, domain_halt):
            try:
                gate.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                # An unreadable gate cannot be treated as absent.
                pass
            raise egress.EgressDenied("halt_present")

    check_gates()
    if core is None:
        core = runtime.get_ingest_core()
    if core is None:
        raise egress.EgressDenied("core_unavailable")
    options: _TransportOptions = {}
    if transport is not None:
        options["transport"] = transport

    try:
        with egress.single_egress(engine) as lease:
            if lease is None:
                raise egress.EgressDenied("single_egress_not_held")
            check_gates()
            try:
                secret = daily_lists.credential(engine, licence_id)
            except Exception:  # noqa: BLE001 - suppress vault and database diagnostics
                raise daily_lists.DailyHaltError("credential_unavailable") from None
            return egress.mairui_get(
                lease=lease,
                core=core,
                engine=engine,
                licence_id=licence_id,
                user_id=user_id,
                path=path,
                secret=secret,
                priority=Priority.P1,
                clock=clock,
                stop=stop,
                halt=halt,
                query=query,
                preflight=check_gates,
                before_send=check_gates,
                **options,
            )
    except SQLAlchemyError:
        raise daily_lists.DailyHaltError("single_egress_failed_no_retry") from None
    finally:
        secret = ""


def fetch_fund_flow(
    code: str,
    *,
    engine: Engine,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    clock: Callable[[], dt.datetime],
    st: str | None = None,
    et: str | None = None,
    core: IngestCore | None = None,
    transport: Transport | None = None,
) -> egress.EgressResult:
    """Fetch one stock's fund flow, optionally for a YYYYMMDD date range."""
    _require_sh_sz_code(code)
    return _fetch(
        engine=engine,
        licence_id=licence_id,
        user_id=user_id,
        clock=clock,
        core=core,
        transport=transport,
        path=f"/hsstock/history/transaction/{code[:6]}/",
        domain_halt=FUND_FLOW_HALT,
        query=_date_query(st, et),
    )


def fetch_income_statement(
    code: str,
    *,
    engine: Engine,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    clock: Callable[[], dt.datetime],
    core: IngestCore | None = None,
    transport: Transport | None = None,
) -> egress.EgressResult:
    """Fetch one stock's income statements."""
    _require_sh_sz_code(code)
    return _fetch(
        engine=engine,
        licence_id=licence_id,
        user_id=user_id,
        clock=clock,
        core=core,
        transport=transport,
        path=f"/hsstock/financial/income/{code}/",
        domain_halt=FINANCIAL_INCOME_HALT,
    )
