"""Title-only announcement capture. One reservation per licence, stock and slot."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, insert, select, update

from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_bj import BjRefusedError, open_days
from app.ingest.fund_flow_raw import Scope, read_scope
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import _approved_owners
from app.marketdata.daily_snapshot import BEIJING, active_licence_id
from app.master.daily_delivery import upstream_halted

DATASET = "stock_announcements"
ENDPOINT = "/hsstock/announcement/{code}"
KEY = "mairui.stock_announcements"
KIND = "mairui_stock_announcements"
AUTHORIZATION = Path("/run/aia/receipts/mairui-stock-announcements.json")
HALT = Path("/run/aia/state/halt/mairui-announcements.HALTED")
LIMIT = 200
SLOTS = ("18:05", "20:30", "08:15")
Clock = Callable[[], dt.datetime]


def scope() -> Scope:
    return read_scope(AUTHORIZATION, KIND, calls_per_code=3)


def identity(
    owner: uuid.UUID, licence: uuid.UUID, code: str, day: dt.date, window: str, end: dt.date
) -> dict[str, str]:
    return {
        "owner": str(owner),
        "licence_id": str(licence),
        "code": code,
        "day": str(day),
        "window": window,
        "endpoint": ENDPOINT,
        "query": daily_bars.history_query(end - dt.timedelta(days=30), end) + f"&lt={LIMIT}",
    }


def digest(request: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()


def published(value: str) -> dt.date:
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return dt.date.fromisoformat(value)
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:[.][0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        raise ValueError("announcement_time_unknown")
    try:
        return dt.datetime.fromisoformat(value).astimezone(BEIJING)
    except OverflowError as exc:
        raise ValueError("announcement_time_range") from exc


def decode(raw: bytes, code: str, day: dt.date) -> list[dict[str, Any]]:
    try:
        rows = json.loads(raw)
        # Escaped lone surrogates survive json.loads, but break public UTF-8 output.
        json.dumps(rows, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (RecursionError, OverflowError, UnicodeError) as exc:
        raise ValueError("announcement_encoding") from exc
    if not isinstance(rows, list):
        raise ValueError("announcement_shape")
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("zq") not in (code, code[:6])
            or not isinstance(row.get("zt"), str)
            or not row["zt"].strip()
            or not isinstance(row.get("t"), str)
        ):
            raise ValueError("announcement_identity")
        for key in ("nr", "gs", "lx", "jb"):
            value = row.get(key)
            if value is None or isinstance(value, str):
                continue
            if key not in ("lx", "jb") or type(value) is not int:
                raise ValueError("announcement_field")
        stamp = published(row["t"])
        date = stamp.date() if isinstance(stamp, dt.datetime) else stamp
        if not day - dt.timedelta(days=30) <= date <= day:
            raise ValueError("announcement_range")
    return rows


def slot(conn: Connection, now: dt.datetime) -> tuple[dt.date, str]:
    local = now.astimezone(BEIJING)
    day = local.date()
    if dt.time(17, 10) <= local.time() < dt.time(17, 45):
        raise ValueError("protected_close")
    window = local.strftime("%H:%M")
    if window not in SLOTS or not conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
    ):
        raise ValueError("outside_announcement_window")
    if window == SLOTS[2]:
        cal = trading_calendar.c
        previous = conn.scalar(
            select(cal.date).where(cal.date < day, cal.is_open).order_by(cal.date.desc()).limit(1)
        )
        try:
            sessions = open_days(conn, previous, day) if previous is not None else ()
        except BjRefusedError as exc:
            raise ValueError("announcement_calendar") from exc
        if previous is None or sessions != (previous, day):
            raise ValueError("announcement_calendar")
        day = previous
    return day, window


def _eligible(conn: Connection, grant: Scope, request: dict[str, str], now: dt.datetime) -> bool:
    r, q = raw_payloads.c, ingest_request_log.c
    rows = conn.execute(
        select(
            r.body["scope_id"].astext.label("scope_id"),
            r.body["request"].label("request"),
            r.status.label("packet_status"), r.params_hash, q.dedup_key,
            q.dataset, q.endpoint_key, q.requester, q.finished_at,
            q.requested_at,
            q.status,
        )
        .join_from(raw_payloads, ingest_request_log, r.request_id == q.id)
        .where(r.endpoint == ENDPOINT, q.licence_id == grant.licence_id, q.status != "dropped")
    ).all()
    if sum(row.scope_id == str(grant.receipt_id) for row in rows) >= grant.max_calls:
        return False
    stock = [
        row for row in rows
        if isinstance(row.request, dict) and row.request.get("code") == request["code"]
    ]
    if (
        sum(
            row.requested_at.astimezone(BEIJING).date() == now.astimezone(BEIJING).date()
            for row in stock
        )
        >= 2
    ):
        return False
    window = request["window"]
    earlier: set[str] = set()
    for row in stock:
        if row.request.get("day") != request["day"]:
            continue
        if (
            row.status != "failed" or row.packet_status != "failed"
            or row.finished_at is None or not row.requested_at <= row.finished_at <= now
            or row.requested_at >= now or row.dataset != DATASET
            or row.endpoint_key != KEY or row.requester != KIND
        ):
            return False
        try:
            day, prior = slot(conn, row.requested_at)
        except ValueError:
            return False
        expected = identity(
            grant.user_id, grant.licence_id, request["code"], day, prior,
            row.requested_at.astimezone(BEIJING).date(),
        )
        if (
            row.request != expected or not row.params_hash == row.dedup_key == digest(expected)
            or prior in earlier or SLOTS.index(prior) >= SLOTS.index(window)
        ):
            return False
        earlier.add(prior)
    return window == SLOTS[0] or SLOTS[0] in earlier


def _capture(
    engine: Engine,
    core: IngestCore,
    grant: Scope,
    code: str,
    clock: Clock,
    target: tuple[dt.date, str],
) -> bool:
    local = clock().astimezone(BEIJING)
    end = local.date()
    deadline = min(
        grant.expires_at, local.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    )
    request = identity(grant.user_id, grant.licence_id, code, *target, end)
    key = digest(request)
    attempt = uuid.uuid4()
    details = {"request": request, "scope_id": str(grant.receipt_id), "request_id": str(attempt)}
    packets: list[tuple[bytes, dt.datetime]] = []

    def check(conn: Connection, now: dt.datetime) -> None:
        if HALT.parent.resolve() != HALT.parent.absolute() or any(
            os.path.lexists(p) for p in (HALT, daily_lists.HALT, daily_lists.STOP)
        ):
            raise ValueError("announcement_halted")
        egress.check_operator_pause()
        if (
            now.astimezone(BEIJING).date() != end
            or slot(conn, now) != target
            or scope() != grant
            or not grant.not_before <= now < grant.expires_at
            or not grant.start <= target[0] <= grant.end
            or code not in grant.codes
            or grant.user_id not in _approved_owners(conn)
            or active_licence_id(conn, grant.user_id, now) != grant.licence_id
            or upstream_halted(conn)
        ):
            raise ValueError("announcement_grant")
        sec = securities.c
        if conn.execute(
            select(sec.code, sec.exchange).where(
                sec.type == "stock", sec.code.in_((code[:6] + ".SH", code[:6] + ".SZ"))
            )
        ).all() != [(code, code[-2:])]:
            raise ValueError("announcement_stock")

    def ready() -> None:
        with engine.connect() as conn:
            check(conn, clock())

    def reserve() -> None:
        with engine.begin() as conn:
            now = clock()
            check(conn, now)
            if not _eligible(conn, grant, request, now):
                raise ValueError("announcement_limit")
            conn.execute(
                insert(ingest_request_log).values(
                    id=attempt,
                    requested_at=now,
                    requester=KIND,
                    licence_id=grant.licence_id,
                    priority="P2",
                    dataset=DATASET,
                    endpoint_key=KEY,
                    symbols_count=1,
                    dedup_key=key,
                    status="queued",
                )
            )
            conn.execute(
                insert(raw_payloads).values(
                    endpoint=ENDPOINT,
                    params_hash=key,
                    request_id=attempt,
                    status="attempted",
                    body=details,
                    fetched_at=now,
                    pinned=True,
                )
            )

    def finish(
        status: str, http: int | None = None, raw: bytes | None = None, *, uncertain: bool = False
    ) -> None:
        with engine.begin() as conn:
            conn.execute(
                update(ingest_request_log)
                .where(ingest_request_log.c.id == attempt)
                .values(status=status, http_status=http, finished_at=clock())
            )
            values: dict[str, Any] = {"status": "uncertain" if uncertain else status}
            if raw is not None:
                values.update(
                    status="ok",
                    fetched_at=packets[0][1],
                    body=details | {"content_base64": base64.b64encode(raw).decode()},
                    body_hash=hashlib.sha256(raw).hexdigest(),
                )
            conn.execute(
                update(raw_payloads).where(raw_payloads.c.request_id == attempt).values(**values)
            )

    def unanswered() -> None:
        try:
            finish("failed", uncertain=True)
        finally:
            if not daily_bars.persist_halt(HALT):
                raise daily_lists.DailyHaltError("announcement_halt_persist_failed") from None

    sent = False

    def wire() -> bool:
        nonlocal sent
        try:
            ready()
        except (ValueError, egress.EgressDenied):
            return False
        sent = True
        return True

    def dropped() -> None:
        nonlocal sent
        sent = False
        finish("dropped")

    with egress.single_egress(engine) as lease:
        if lease is None:
            return False
        with engine.connect() as conn:
            if not _eligible(conn, grant, request, clock()):
                return False
        ready()
        secret = daily_lists.credential(engine, grant.licence_id)
        try:
            response = egress.mairui_get(
                lease=lease,
                core=core,
                engine=engine,
                licence_id=grant.licence_id,
                user_id=grant.user_id,
                path=ENDPOINT.format(code=code[:6]) + "/",
                secret=secret,
                priority=Priority.P2,
                clock=clock,
                stop=daily_lists.STOP,
                halt=HALT,
                query=request["query"],
                preflight=ready,
                before_send=reserve,
                wire_allowed=wire,
                wire_deadline=deadline,
                on_pre_send_refusal=dropped,
                on_raw_response=lambda raw: packets.append((raw, clock())),
                persist_network_backoff=True,
            )
        except BaseException:
            if sent:
                if packets:
                    finish("failed")
                else:
                    unanswered()
            raise
        if not sent:
            return False
        if not response.status and not packets:
            unanswered()
            raise daily_lists.DailyHaltError("announcement_unanswered")
        if response.signal == Signal.OK and response.status == 200 and len(packets) == 1:
            raw = packets[0][0]
            try:
                rows = decode(raw, code, end)
                if secret.encode() not in raw and secret not in json.dumps(
                    rows, ensure_ascii=False
                ):
                    finish("done", 200, raw)
                    return True
            except ValueError:
                pass
        finish("failed", response.status)
        return False


def tick(engine: Engine, core: IngestCore, *, clock: Clock) -> int:
    try:
        grant = scope()
        with engine.connect() as conn:
            target = slot(conn, clock())
    except ValueError:
        return 0
    count = 0
    for code in grant.codes:
        try:
            count += _capture(engine, core, grant, code, clock, target)
        except (egress.EgressDenied, ValueError):
            continue
    return count
