"""Receipt-only Saturday SW capture. The 12:00 slot is an unverified operating parameter."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, insert, select, update

from app.db.tables.market import raw_payloads, securities
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.fund_flow_raw import CODE
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata import sw_l1 as sw
from app.marketdata.daily_bars import _approved_owners, daily_universe
from app.marketdata.daily_snapshot import BEIJING, active_licence_id
from app.master.daily_delivery import upstream_halted

AUTHORIZATION = Path("/run/aia/receipts/mairui-sw-l1.json")
HALT = Path("/run/aia/state/halt/mairui-sw-l1.HALTED")
Clock = Callable[[], dt.datetime]


@dataclass(frozen=True)
class Grant:
    user: uuid.UUID
    licence: uuid.UUID
    receipt: uuid.UUID
    codes: tuple[str, ...]
    start: dt.datetime
    end: dt.datetime
    max_calls: int
    revision: int
    proof: str


def scope() -> Grant:
    if not daily_bars._receipt_permission_ok(AUTHORIZATION):
        raise ValueError("sw_l1_disabled")
    try:
        with os.fdopen(os.open(AUTHORIZATION, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            raw = stream.read(8193)
        data = json.loads(raw)
        if (
            len(raw) > 8192
            or set(data)
            != {
                "user_id",
                "licence_id",
                "receipt_id",
                "kind",
                "codes",
                "max_calls",
                "not_before",
                "expires_at",
                "revision",
                "v9_sha256",
                "v9_verified",
            }
            or data["kind"] != sw.KIND
            or data["v9_verified"] is not True
        ):
            raise ValueError
        g = Grant(
            uuid.UUID(data["user_id"]),
            uuid.UUID(data["licence_id"]),
            uuid.UUID(data["receipt_id"]),
            tuple(data["codes"]),
            dt.datetime.fromisoformat(data["not_before"]),
            dt.datetime.fromisoformat(data["expires_at"]),
            data["max_calls"],
            data["revision"],
            data["v9_sha256"],
        )
        if (
            not sw.HASH.fullmatch(g.proof)
            or type(g.max_calls) is not int
            or type(g.revision) is not int
            or not 1 <= g.revision <= 2**31 - 1
            or not isinstance(data["codes"], list)
            or not g.codes
            or len(set(g.codes)) != len(g.codes)
            or not all(CODE.fullmatch(c) for c in g.codes)
            or not 2 <= g.max_calls <= len(g.codes) + 1
            or g.start.utcoffset() is None
            or g.end.utcoffset() is None
            or g.start >= g.end
        ):
            raise ValueError
        return g
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("sw_l1_invalid_grant") from None


def _slot(now: dt.datetime) -> dt.date:
    local = now.astimezone(BEIJING)
    if dt.time(17, 10) <= local.time() < dt.time(17, 45):
        raise ValueError("protected_close")
    if local.weekday() != 5 or (local.hour, local.minute) != (12, 0):
        raise ValueError("outside_sw_l1_slot")
    return local.date()


def _check(conn: Connection, g: Grant, week: dt.date, now: dt.datetime) -> None:
    if HALT.parent.resolve() != HALT.parent.absolute() or any(
        os.path.lexists(path) for path in (HALT, daily_lists.HALT, daily_lists.STOP)
    ):
        raise ValueError("sw_l1_halted")
    egress.check_operator_pause()
    if (
        _slot(now) != week
        or scope() != g
        or not g.start <= now < g.end
        or g.user not in _approved_owners(conn)
        or active_licence_id(conn, g.user, now) != g.licence
        or upstream_halted(conn)
        or not set(g.codes).issubset(daily_universe(conn, g.user, week))
    ):
        raise ValueError("sw_l1_denied")
    codes = conn.scalars(
        select(securities.c.code).where(
            securities.c.code.in_([c[:6] + suffix for c in g.codes for suffix in (".SH", ".SZ")])
        )
    ).all()
    if set(codes) != set(g.codes):
        raise ValueError("sw_l1_ambiguous_stock")


def _capture(
    engine: Engine,
    core: IngestCore,
    clock: Clock,
    g: Grant,
    week: dt.date,
    batch: uuid.UUID,
    code: str,
) -> uuid.UUID | None:
    endpoint = sw.MEMBER if code else sw.TREE
    info = sw.request(g.user, g.licence, batch, g.revision, week, code, str(g.receipt), g.proof)
    key = sw.digest(info)
    attempt, raw_id = uuid.uuid4(), uuid.uuid4()
    details = {"request_id": str(attempt), "request": info}
    packets: list[tuple[bytes, dt.datetime]] = []
    sent = False
    q, r = ingest_request_log.c, raw_payloads.c

    def ready() -> None:
        with engine.connect() as conn:
            _check(conn, g, week, clock())

    def eligible(conn: Connection) -> bool:
        rows = conn.execute(
            select(q.dedup_key, r.body["request"]["receipt"].astext)
            .join_from(raw_payloads, ingest_request_log, r.request_id == q.id)
            .where(q.licence_id == g.licence, q.dataset == sw.DATASET, q.status != "dropped")
        ).all()
        return (
            all(k != key for k, _ in rows)
            and sum(receipt == str(g.receipt) for _, receipt in rows) < g.max_calls
        )

    def reserve() -> None:
        with engine.begin() as conn:
            now = clock()
            _check(conn, g, week, now)
            if not eligible(conn):
                raise ValueError("sw_l1_budget")
            conn.execute(
                insert(ingest_request_log).values(
                    id=attempt,
                    requested_at=now,
                    requester=sw.KIND,
                    licence_id=g.licence,
                    priority="P2",
                    dataset=sw.DATASET,
                    endpoint_key=sw.KEYS[endpoint],
                    symbols_count=int(bool(code)),
                    dedup_key=key,
                    status="queued",
                )
            )
            conn.execute(
                insert(raw_payloads).values(
                    id=raw_id,
                    endpoint=endpoint,
                    params_hash=key,
                    request_id=attempt,
                    batch_id=batch,
                    status="attempted",
                    body=details,
                    fetched_at=now,
                    pinned=True,
                )
            )

    def finish(status: str, http: int | None = None) -> None:
        values: dict[str, Any] = {"status": status}
        if status == "done":
            raw, stamp = packets[0]
            values.update(
                status="ok",
                fetched_at=stamp,
                body_hash=hashlib.sha256(raw).hexdigest(),
                body=details | {"content_base64": base64.b64encode(raw).decode()},
            )
        with engine.begin() as conn:
            conn.execute(
                update(ingest_request_log)
                .where(q.id == attempt)
                .values(
                    status=status,
                    http_status=http,
                    finished_at=clock(),
                )
            )
            conn.execute(update(raw_payloads).where(r.id == raw_id).values(**values))

    def wire() -> bool:
        nonlocal sent
        ready()
        sent = True
        return True

    def dropped() -> None:
        nonlocal sent
        sent = False
        finish("dropped")

    with egress.single_egress(engine) as lease:
        if lease is None:
            return None
        with engine.connect() as conn:
            if not eligible(conn):
                return None
        ready()
        secret = daily_lists.credential(engine, g.licence)
        try:
            response = egress.mairui_get(
                lease=lease,
                core=core,
                engine=engine,
                licence_id=g.licence,
                user_id=g.user,
                path=endpoint.format(code=code[:6]) + "/",
                secret=secret,
                priority=Priority.P2,
                clock=clock,
                stop=daily_lists.STOP,
                halt=HALT,
                preflight=ready,
                before_send=reserve,
                wire_allowed=wire,
                wire_deadline=min(
                    g.end,
                    dt.datetime.combine(
                        week,
                        dt.time(12, 1),
                        BEIJING,
                    ),
                ),
                on_pre_send_refusal=dropped,
                on_raw_response=lambda raw: packets.append((raw, clock())),
                persist_network_backoff=True,
            )
            if sent and not response.status and not packets:
                raise daily_lists.DailyHaltError("sw_l1_unanswered")
        except BaseException:
            if sent:
                try:
                    finish("failed")
                finally:
                    if not packets and not daily_bars.persist_halt(HALT):
                        raise daily_lists.DailyHaltError("sw_l1_halt_failed") from None
            raise
        if not sent:
            return None
        if response.signal == Signal.OK and response.status == 200 and len(packets) == 1:
            raw = packets[0][0]
            try:
                rows = sw.decode(raw, endpoint, code)
                if secret.encode() not in raw and secret not in json.dumps(
                    rows, ensure_ascii=False
                ):
                    finish("done", 200)
                    return raw_id
            except ValueError:
                pass
        finish("failed", response.status)
        return None


def tick(engine: Engine, core: IngestCore, *, clock: Clock) -> int:
    count = 0
    try:
        week = _slot(clock())
        g = scope()
        batch = uuid.uuid5(g.licence, f"{sw.KIND}:{week}")
        tree = _capture(engine, core, clock, g, week, batch, "")
        if tree is None:
            return 0
        for code in g.codes:
            member = _capture(engine, core, clock, g, week, batch, code)
            if member is not None:
                with engine.begin() as conn:
                    count += sw.append(
                        conn,
                        {
                            "user_id": g.user,
                            "source_licence_id": g.licence,
                            "code": code,
                            "batch_id": batch,
                            "revision": g.revision,
                            "tree_raw_payload_id": tree,
                            "member_raw_payload_id": member,
                        },
                        clock(),
                    )
    except (ValueError, egress.EgressDenied):
        return count
    return count
