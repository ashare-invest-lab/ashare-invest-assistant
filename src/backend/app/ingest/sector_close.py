"""Collect one authorized post-close sector receipt per idle maintenance pass."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from redis import RedisError
from sqlalchemy import Connection, Engine, RowMapping, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.common.errors import AppError
from app.config import ConfigError
from app.db.tables.market import raw_payloads, sector_fund_flows, trading_calendar
from app.db.tables.ops import ingest_request_log as calls
from app.db.tables.users import users
from app.ingest import daily_lists, egress
from app.ingest.benchmark_close import PROTECTED_END as COLLECT_AFTER
from app.ingest.core import IngestCore
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant, read_rate_grant
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.sector_fund_flows import (
    ENDPOINTS,
    VENDOR_UPDATE_TIME,
    close_observation,
    parse_receipt,
    record_sector_fund_flows,
)
from app.master.daily_delivery import upstream_halted
from app.schemas.enums import SectorKind

RECEIPT = Path("/run/aia/receipts/sector-close.json")
REQUESTER = "sector.close"
SCOPE = "/hibk/zjhhy,/hibk/gnbk"
FUND_FIELDS = ("inflow", "outflow", "net_inflow", "net_inflow_pct")


def _grant(now: dt.datetime) -> Grant | None:
    return read_rate_grant(now, receipt=RECEIPT, requester=REQUESTER, endpoint=SCOPE)


def _owner_allowed(conn: Connection, grant: Grant, now: dt.datetime) -> bool:
    return bool(
        conn.scalar(
            select(users.c.id).where(
                users.c.id == grant.owner,
                users.c.deleted_at.is_(None),
                users.c.status == "approved",
            )
        )
        and active_licence_id(conn, grant.owner, now) == grant.licence
        and not upstream_halted(conn)
    )


def _allowed(conn: Connection, grant: Grant, day: dt.date, now: dt.datetime) -> bool:
    local = now.astimezone(BEIJING)
    return bool(
        local.date() == day
        and local.time() >= COLLECT_AFTER
        and conn.scalar(select(trading_calendar.c.is_open).where(trading_calendar.c.date == day))
        and _owner_allowed(conn, grant, now)
    )


def _key(grant: Grant, day: dt.date, kind: SectorKind) -> uuid.UUID:
    return uuid.uuid5(grant.licence, f"{REQUESTER}:{day}:{ENDPOINTS[kind]}")


def _attempts(conn: Connection, grant: Grant, day: dt.date) -> dict[uuid.UUID, RowMapping]:
    start = dt.datetime.combine(day, dt.time(), BEIJING)
    c = calls.c
    rows = conn.execute(
        select(
            c.id, c.dedup_key, c.status, c.requested_at,
            c.http_status, c.endpoint_key, c.mairui_code,
        ).where(
            c.requester == REQUESTER,
            c.licence_id == grant.licence,
            c.requested_at >= start,
            c.requested_at < start + dt.timedelta(days=1),
            c.status != "dropped",
        )
    ).mappings()
    attempts = {}
    for row in rows:
        key = row["id"]
        if row["dedup_key"]:
            # Keep the original ID for older rows without a usable attempt key.
            with suppress(ValueError):
                key = uuid.UUID(row["dedup_key"])
        attempts[key] = row
    return attempts


def _present(
    conn: Connection, grant: Grant, day: dt.date, kind: SectorKind, now: dt.datetime
) -> bool:
    f = sector_fund_flows.c
    return bool(
        conn.scalar(
            select(
                select(f.sector_code)
                .where(
                    f.kind == kind.value,
                    f.source == "mairui",
                    f.source_licence_id == grant.licence,
                    f.trade_date == day,
                    f.fetched_at <= now,
                    or_(*(f[field].is_not(None) for field in FUND_FIELDS)),
                )
                .exists()
            )
        )
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _finish(
    conn: Connection,
    request_id: uuid.UUID,
    started: dt.datetime,
    state: str,
    reason: str,
    finished: dt.datetime,
    http_status: int | None,
) -> None:
    conn.execute(
        calls.update()
        .where(
            calls.c.id == request_id,
            calls.c.requested_at == started,
            calls.c.status == "queued",
        )
        .values(status=state, http_status=http_status, mairui_code=reason, finished_at=finished)
    )


def _project(
    conn: Connection,
    grant: Grant,
    day: dt.date,
    kind: SectorKind,
    row: RowMapping,
    now: dt.datetime,
) -> str:
    """Only a matching received HTTP 200 may be projected; queued alone proves no response."""
    key = _key(grant, day, kind)
    r = raw_payloads.c
    stored = conn.execute(
        select(r.fetched_at, r.body, r.body_hash).where(
            r.id == key,
            r.request_id == row["id"],
            r.endpoint == ENDPOINTS[kind],
            r.params_hash == _digest(str(key)),
            r.status == "200",
        )
    ).one_or_none()
    if row["http_status"] != 200 or row["endpoint_key"] != ENDPOINTS[kind] or stored is None:
        return "unresolved"
    body = stored.body
    if (
        not isinstance(body, str)
        or _digest(body) != stored.body_hash
        or row["requested_at"] < dt.datetime.combine(day, VENDOR_UPDATE_TIME, BEIJING)
        or not row["requested_at"] <= stored.fetched_at <= now
    ):
        return "unresolved"
    if row["status"] == "failed":
        f = sector_fund_flows.c
        if conn.scalar(select(select(f.sector_code).where(
            f.kind == kind.value, f.source == "mairui", f.source_licence_id == grant.licence,
            f.trade_date == day, f.fetched_at > stored.fetched_at,
        ).exists())):
            return "newer_projection_exists"
    try:
        parsed = parse_receipt(body)
    except (ValueError, OverflowError):
        reason = "invalid_receipt"
    else:
        if not parsed:
            reason = "empty"
        elif not any(row.values[field] is not None for row in parsed for field in FUND_FIELDS):
            reason = "no_fund_fields"
        elif conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        ) and all(
            close_observation(entry.vendor_updated_at, day, stored.fetched_at) for entry in parsed
        ):
            record_sector_fund_flows(
                conn, kind=kind, licence_id=grant.licence, fetched_at=stored.fetched_at,
                body=body, close_day=day,
            )
            reason = "recorded"
        else:
            reason = "wrong_trade_time"
    if row["status"] == "failed":
        if reason == "recorded":
            conn.execute(
                calls.update().where(
                    calls.c.id == row["id"], calls.c.requested_at == row["requested_at"],
                    calls.c.status == "failed", calls.c.mairui_code == "wrong_trade_time",
                    calls.c.http_status == 200,
                ).values(status="done", mairui_code="recorded_after_wrong_trade_time")
            )
        return reason
    _finish(
        conn,
        row["id"],
        row["requested_at"],
        "done" if reason == "recorded" else "failed",
        reason,
        now,
        200,
    )
    return reason


def tick(engine: Engine, core: IngestCore, *, clock: Callable[[], dt.datetime]) -> str:
    now = clock().astimezone(BEIJING)
    if now.time() < COLLECT_AFTER or verification_is_offline():
        return "inactive"
    grant = _grant(now)
    if grant is None or grant.cap > len(ENDPOINTS):
        return "inactive"
    day = now.date()
    with egress.single_egress(engine) as lease:
        if lease is None:
            return "busy"
        with engine.begin() as conn:
            if not _allowed(conn, grant, day, now):
                return "ineligible"
            attempts = _attempts(conn, grant, day)
            previous = "no_work"
            for kind in ENDPOINTS:
                old = attempts.get(_key(grant, day, kind))
                if old is not None and old["status"] == "queued" and old["http_status"] == 200:
                    state = _project(conn, grant, day, kind, old, now)
                    if state != "unresolved":
                        return state
            for kind in ENDPOINTS:
                attempt = _key(grant, day, kind)
                old = attempts.get(attempt)
                if old is not None:
                    if old["status"] == "queued":
                        previous = "unresolved"
                    elif old["status"] != "done" and previous == "no_work":
                        previous = "already_attempted"
                    continue
                if not _present(conn, grant, day, kind, now):
                    break
            else:
                return previous
        if len(attempts) >= grant.cap:
            return "budget_used"
        if core.scheduler.has_pending_before(Priority.P1):
            return "busy"

        def check() -> None:
            at = clock()
            if daily_lists.HALT.exists() or daily_lists.STOP.exists():
                raise egress.EgressDenied("halt_present")
            try:
                egress.check_operator_pause()
            except (SQLAlchemyError, RedisError, ConfigError, AppError):
                raise egress.EgressDenied("shared_limiter_unavailable") from None
            if _grant(at) != grant or verification_is_offline():
                raise daily_lists.DailyHaltError("sector_scope_changed")
            with engine.connect() as conn:
                if not _allowed(conn, grant, day, at):
                    raise daily_lists.DailyHaltError("sector_scope_changed")

        claim: tuple[uuid.UUID, dt.datetime] | None = None

        def reserve() -> None:
            nonlocal claim
            check()
            at = clock()
            with engine.begin() as conn:
                used = _attempts(conn, grant, day)
                if (
                    len(used) >= grant.cap
                    or attempt in used
                    or _present(conn, grant, day, kind, at)
                    or not _allowed(conn, grant, day, at)
                ):
                    raise daily_lists.DailyHaltError("sector_claim_changed")
                request_id = uuid.uuid4()
                conn.execute(
                    calls.insert().values(
                        id=request_id,
                        requested_at=at,
                        requester=REQUESTER,
                        priority="P1",
                        dataset="sector_fund_flows",
                        endpoint_key=ENDPOINTS[kind],
                        licence_id=grant.licence,
                        dedup_key=str(attempt),
                        status="queued",
                    )
                )
            claim = request_id, at  # A committed claim survives an ambiguous transport result.

        received: dt.datetime | None = None
        pre_wire_refused = False

        def arrival(_body: object) -> None:
            nonlocal received
            received = clock()

        def mark_pre_wire_refusal() -> None:
            nonlocal pre_wire_refused
            pre_wire_refused = True

        check()
        try:
            response = egress.mairui_get(
                engine=engine,
                lease=lease,
                core=core,
                user_id=grant.owner,
                licence_id=grant.licence,
                path=ENDPOINTS[kind] + "/",
                secret=daily_lists.credential(engine, grant.licence),
                priority=Priority.P1,
                clock=clock,
                stop=daily_lists.STOP,
                halt=daily_lists.HALT,
                decimal=True,
                preflight=check,
                before_send=reserve,
                on_response=arrival,
                on_pre_send_refusal=mark_pre_wire_refusal,
                persist_network_backoff=True,
            )
        except egress.EgressDenied as exc:
            if claim is not None and pre_wire_refused:
                request_id, started = claim
                with engine.begin() as conn:
                    _finish(conn, request_id, started, "dropped", exc.code, clock(), None)
            raise
        if claim is None or not response.status or received is None:
            return "unresolved"
        request_id, started = claim
        if (
            response.status != 200
            or response.signal is not Signal.OK
            or not isinstance(response.body, list)
        ):
            reason = (
                response.signal.value if response.signal is not Signal.OK else "invalid_response"
            )
            with engine.begin() as conn:
                _finish(conn, request_id, started, "failed", reason, received, response.status)
            return reason
        # Canonical decoded JSON, preserving upstream decimal precision. Never store an error body.
        body = json.dumps(response.body, default=str, ensure_ascii=False, allow_nan=False)
        with engine.begin() as conn:
            at = clock()
            if (
                _grant(at) != grant
                or not _owner_allowed(conn, grant, at)
                or received < started
                or received > at
            ):
                _finish(conn, request_id, started, "failed", "scope_changed", received, 200)
                return "scope_changed"
            conn.execute(
                raw_payloads.insert().values(
                    id=attempt,
                    request_id=request_id,
                    endpoint=ENDPOINTS[kind],
                    params_hash=_digest(str(attempt)),
                    fetched_at=received,
                    status="200",
                    body=body,
                    body_hash=_digest(body),
                )
            )
            conn.execute(
                calls.update()
                .where(calls.c.id == request_id, calls.c.requested_at == started)
                .values(http_status=200)
            )
        with engine.begin() as conn:
            at = clock()
            if _grant(at) != grant or not _owner_allowed(conn, grant, at):
                return "scope_changed"
            return _project(conn, grant, day, kind, _attempts(conn, grant, day)[attempt], at)


def replay_received(engine: Engine, day: dt.date, now: dt.datetime) -> dict[str, str]:
    """Recover an older committed receipt. No credential lookup or network path."""
    grant = _grant(now)
    if grant is None or day > now.astimezone(BEIJING).date():
        raise daily_lists.DailyHaltError("sector_replay_scope_unavailable")
    with engine.begin() as conn:
        if not _owner_allowed(conn, grant, now):
            raise daily_lists.DailyHaltError("sector_replay_scope_unavailable")
        attempts = _attempts(conn, grant, day)
        result = {}
        for kind in ENDPOINTS:
            old = attempts.get(_key(grant, day, kind))
            if old is not None and (
                old["status"] == "queued"
                or (old["status"] == "failed" and old["http_status"] == 200
                    and old["mairui_code"] == "wrong_trade_time")
            ):
                result[kind.value] = _project(conn, grant, day, kind, old, now)
            else:
                result[kind.value] = old["status"] if old is not None else "no_receipt"
        return result
