"""One authorised stock/window per invocation. Preserve the HTTP entity without projecting F21."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, Engine, and_, delete, func, insert, select, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.sql.selectable import Join

from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars_bj import BjRefusedError, open_days
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import _approved_owners
from app.marketdata.daily_snapshot import BEIJING, active_licence_id
from app.marketdata.owned_fund_flows import (
    ENDPOINT,
    OPTIONAL_AMOUNT_KEYS,
    PRIMARY_AMOUNT_KEYS,
    format_bounded,
    parse_bounded_decimal,
    safe_add,
    safe_main_net_pct,
    safe_sub,
)

DATASET = "stock_fund_flow"
KEY = "mairui.stock_fund_flow.history"
KIND = "mairui_stock_fund_flow"
AUTHORIZATION = Path("/run/aia/receipts/mairui-stock-fund-flow.json")
HALT = Path("/run/aia/state/halt/mairui-fund-flow.HALTED")
CODE = re.compile(r"[0-9]{6}\.(SH|SZ)")
__all__ = [
    "ENDPOINT",
    "OPTIONAL_AMOUNT_KEYS",
    "PRIMARY_AMOUNT_KEYS",
    "format_bounded",
    "parse_bounded_decimal",
    "safe_add",
    "safe_main_net_pct",
    "safe_sub",
]


class FundFlowError(ValueError):
    """Fixed operator-safe reason."""


@dataclass(frozen=True)
class Scope:
    user_id: uuid.UUID
    licence_id: uuid.UUID
    receipt_id: uuid.UUID
    start: dt.date
    end: dt.date
    not_before: dt.datetime
    expires_at: dt.datetime
    codes: tuple[str, ...]
    max_calls: int


def scope() -> Scope:
    return read_scope(AUTHORIZATION, KIND, calls_per_code=1)


def read_scope(path: Path, kind: str, *, calls_per_code: int) -> Scope:
    if not daily_bars._receipt_permission_ok(path):
        raise FundFlowError("fund_flow_scope_missing")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(8193)
        d = json.loads(raw)
        if (
            len(raw) > 8192
            or set(d)
            != {
                "kind",
                "user_id",
                "licence_id",
                "receipt_id",
                "start",
                "end",
                "not_before",
                "expires_at",
                "codes",
                "max_calls",
            }
            or d["kind"] != kind
        ):
            raise ValueError
        s = Scope(
            uuid.UUID(d["user_id"]),
            uuid.UUID(d["licence_id"]),
            uuid.UUID(d["receipt_id"]),
            dt.date.fromisoformat(d["start"]),
            dt.date.fromisoformat(d["end"]),
            dt.datetime.fromisoformat(d["not_before"]),
            dt.datetime.fromisoformat(d["expires_at"]),
            tuple(d["codes"]),
            d["max_calls"],
        )
        if (
            not isinstance(d["codes"], list)
            or not all(CODE.fullmatch(c) for c in s.codes)
            or len(set(s.codes)) != len(s.codes)
            or type(s.max_calls) is not int
            or not 1 <= s.max_calls <= len(s.codes) * calls_per_code
            or s.end < s.start
            or (kind != KIND and (s.end - s.start).days >= 365)
            or s.not_before.tzinfo is None
            or s.expires_at.tzinfo is None
            or s.not_before >= s.expires_at
        ):
            raise ValueError
        return s
    except (OSError, ValueError, TypeError, AttributeError):
        raise FundFlowError("fund_flow_scope_invalid") from None


@dataclass(frozen=True)
class Receipt:
    id: uuid.UUID
    request: dict[str, str]
    requested_at: dt.datetime
    received_at: dt.datetime
    sha256: str
    raw: bytes


def _bound(conn: Connection, grant: Scope, code: str, now: dt.datetime) -> None:
    if (
        code not in grant.codes
        or grant.user_id not in _approved_owners(conn)
        or active_licence_id(conn, grant.user_id, now) != grant.licence_id
    ):
        raise FundFlowError("fund_flow_scope_or_licence_mismatch")


def _identity(
    owner: uuid.UUID, licence: uuid.UUID, code: str, start: dt.date, end: dt.date
) -> dict[str, str]:
    return {
        "source": "mairui",
        "dataset": DATASET,
        "endpoint": ENDPOINT,
        "owner": str(owner),
        "licence": str(licence),
        "code": code,
        "start": start.isoformat(),
        "end": end.isoformat(),
    }


def _key(identity: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def read_receipt(conn: Connection, grant: Scope, code: str, now: dt.datetime) -> Receipt | None:
    _bound(conn, grant, code, now)
    return read_window(conn, grant.user_id, grant.licence_id, code, grant.start, grant.end, now)


def _transport(licence: uuid.UUID, now: dt.datetime) -> Join:
    r, q = raw_payloads.c, ingest_request_log.c
    # Keep the raw marker visible if its transport evidence is absent or contradictory.
    return raw_payloads.outerjoin(
        ingest_request_log,
        and_(
            q.id == r.request_id,
            q.dedup_key == r.params_hash,
            q.licence_id == licence,
            q.dataset == DATASET,
            q.endpoint_key == KEY,
            q.requester == KIND,
            q.priority == "P2",
            q.symbols_count == 1,
            q.status == "done",
            q.http_status == 200,
            q.requested_at <= r.fetched_at,
            q.finished_at >= r.fetched_at,
            q.finished_at <= now,
        ),
    )


def read_window(
    conn: Connection, owner: uuid.UUID, licence: uuid.UUID, code: str, start: dt.date,
    end: dt.date, now: dt.datetime,
) -> Receipt | None:
    """Read one owner/licence window. Callers bind the authenticated report or installed scope."""
    identity = _identity(owner, licence, code, start, end)
    r, q = raw_payloads.c, ingest_request_log.c
    row = conn.execute(
        select(r.id, r.fetched_at, r.status, r.body, r.body_hash, q.requested_at)
        .select_from(_transport(licence, now))
        .where(r.endpoint == ENDPOINT, r.params_hash == _key(identity))
    ).one_or_none()
    if row is None:
        return None
    return _validate(conn, row._mapping, identity, code, start, end)


def _validate(
    conn: Connection, row: RowMapping, identity: dict[str, str],
    code: str, start: dt.date, end: dt.date,
    *, strict_numbers: bool = True,
) -> Receipt:
    if (
        row["status"] != "ok"
        or row["body"].get("request") != identity
        or row["requested_at"] is None
        or row["requested_at"] != dt.datetime.fromisoformat(row["body"]["requested_at"])
    ):
        raise FundFlowError("fund_flow_existing_attempt_requires_review")
    raw = base64.b64decode(row["body"]["content_base64"], validate=True)
    if hashlib.sha256(raw).hexdigest() != row["body_hash"]:
        raise FundFlowError("fund_flow_raw_hash_mismatch")
    days = open_days(conn, start, end)
    if not _window(days, start, end) or not _matches(
        json.loads(raw, parse_float=str), code, days, strict_numbers=strict_numbers,
    ):
        raise FundFlowError("fund_flow_raw_identity_mismatch")
    return Receipt(
        row["id"], row["body"]["request"], row["requested_at"],
        row["fetched_at"], row["body_hash"], raw
    )


def _window(days: tuple[dt.date, ...], start: dt.date, end: dt.date) -> bool:
    return 1 <= len(days) <= 250 and (days[0], days[-1]) == (start, end)


def owned_receipts(
    conn: Connection, owner: uuid.UUID, licence: uuid.UUID, code: str,
    start: dt.date, end: dt.date, cutoff: dt.datetime,
) -> list[Receipt]:
    """All overlapping, independently authenticated attempts, including identical windows."""
    r, q = raw_payloads.c, ingest_request_log.c
    req = r.body["request"]
    result = []
    for row in conn.execute(
        select(r.id, r.fetched_at, r.status, r.body, r.body_hash, r.params_hash, q.requested_at)
        .select_from(_transport(licence, cutoff))
        .where(
            r.endpoint == ENDPOINT, r.status == "ok", q.requested_at.is_not(None),
            req["owner"].astext == str(owner), req["licence"].astext == str(licence),
            req["code"].astext == code, req["start"].astext <= str(end),
            req["end"].astext >= str(start),
        )
    ):
        try:
            request = row.body["request"]
            lo = dt.date.fromisoformat(request["start"])
            hi = dt.date.fromisoformat(request["end"])
            identity = _identity(owner, licence, code, lo, hi)
            if row.params_hash == _key(identity):
                result.append(
                    _validate(conn, row._mapping, identity, code, lo, hi, strict_numbers=False)
                )
        except (BjRefusedError, KeyError, TypeError, ValueError, OverflowError, ArithmeticError):
            continue
    return result


def _check_wire(engine: Engine, now: dt.datetime) -> None:
    from app.ingest.benchmark_close import PROTECTED_END, PROTECTED_START

    _check_halt()
    egress.check_operator_pause()
    local = now.astimezone(BEIJING)
    if PROTECTED_START <= local.time() < PROTECTED_END:
        with engine.connect() as conn:
            cal = trading_calendar.c
            if conn.scalar(select(cal.is_open).where(cal.date == local.date())) is not False:
                raise FundFlowError("fund_flow_protected_close")


def _check_halt() -> None:
    # Retain #657's domain STOP/HALT check alongside the shared egress gate.
    for gate in (daily_lists.STOP, daily_lists.HALT, HALT):
        try:
            gate.lstat()
        except FileNotFoundError:
            continue
        raise FundFlowError("fund_flow_halted")


def _matches(
    body: object, code: str, days: tuple[dt.date, ...], *, strict_numbers: bool = True
) -> bool:
    if not isinstance(body, list):
        return False
    for row in body:
        if not isinstance(row, dict) or not isinstance(row.get("t"), str):
            return False
        try:
            t = dt.datetime.fromisoformat(row["t"])
        except ValueError:
            return False
        if not set(PRIMARY_AMOUNT_KEYS) <= row.keys():
            return False
        if strict_numbers and any(
            row[k] is not None and parse_bounded_decimal(row[k]) is None
            for k in (*PRIMARY_AMOUNT_KEYS, *OPTIONAL_AMOUNT_KEYS)
            if k in row
        ):
            return False
        if any(str(row[k]).upper() != code[-2:] for k in ("jys", "exchange") if k in row):
            return False
        day = t.date() if t.tzinfo is None else t.astimezone(BEIJING).date()
        if day not in days or any(
            str(row[k]).upper() not in (code, code[:6], code[:6] + code[-2:], code[-2:] + code[:6])
            for k in (
                "dm",
                "code",
                "stock_code",
                "symbol",
                "secu_code",
                "security",
                "security_code",
            )
            if k in row
        ):
            return False
    return True


def fetch_fund_flow(
    engine: Engine, core: IngestCore, code: str, clock: Callable[[], dt.datetime]
) -> Receipt:
    """#657's stock range and shared egress, with a durable attempt and exact-byte receipt."""
    grant = scope()
    with engine.connect() as conn:
        old = read_receipt(conn, grant, code, clock())
    if old is not None:
        return old
    _check_wire(engine, clock())
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise FundFlowError("fund_flow_shared_egress_busy")
        with engine.connect() as conn:
            old = read_receipt(conn, grant, code, clock())
            if old is not None:
                return old
            # The provider path drops the exchange. Bind that six-digit symbol to one stock.
            sec = securities.c
            matching = conn.execute(
                select(sec.code, sec.exchange).where(
                    sec.type == "stock", sec.code.in_((code[:6] + ".SH", code[:6] + ".SZ"))
                )
            ).all()
            if matching != [(code, code[-2:])]:
                raise FundFlowError("fund_flow_stock_identity_unconfirmed")
            days = open_days(conn, grant.start, grant.end)
        if not _window(days, grant.start, grant.end):
            raise FundFlowError("fund_flow_window_invalid")
        identity = _identity(grant.user_id, grant.licence_id, code, grant.start, grant.end)
        key = _key(identity)
        marker, attempt = uuid.uuid4(), uuid.uuid4()
        details = {"request": identity, "scope_id": str(grant.receipt_id)}
        reserved = False
        unsent = False
        packet: tuple[bytes, dt.datetime] | None = None

        def ready() -> None:
            now = clock()
            _check_wire(engine, now)
            if (
                scope() != grant
                or not grant.not_before <= now < grant.expires_at
                or grant.end > now.astimezone(BEIJING).date()
            ):
                raise FundFlowError("fund_flow_scope_changed_or_expired")

        def reserve() -> bool:
            nonlocal reserved
            ready()
            now = clock()
            with engine.begin() as conn:
                _bound(conn, grant, code, now)
                r = raw_payloads.c
                used = conn.scalar(
                    select(func.count())
                    .select_from(raw_payloads)
                    .where(
                        r.endpoint == ENDPOINT, r.body["scope_id"].astext == str(grant.receipt_id)
                    )
                )
                if used is None or used >= grant.max_calls:
                    raise FundFlowError("fund_flow_budget_exhausted")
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
                        id=marker,
                        endpoint=ENDPOINT,
                        params_hash=key,
                        request_id=attempt,
                        status="attempted",
                        body=details | {"requested_at": now.isoformat()},
                        fetched_at=now,
                        pinned=True,
                    )
                )
            reserved = True
            details["requested_at"] = now.isoformat()
            return True

        denied: FundFlowError | None = None

        def allowed() -> bool:
            # A false verdict triggers the shared limiter's pre-wire charge reversal.
            nonlocal denied
            try:
                return reserve()
            except FundFlowError as exc:
                denied = exc
            except Exception:  # noqa: BLE001 - no HTTP while authority or reservation is uncertain
                denied = FundFlowError("fund_flow_reservation_unavailable")
            return False

        def received(raw: bytes) -> None:
            nonlocal packet
            packet = raw, clock()

        def activity(phase: str, data: dict[str, object]) -> None:
            nonlocal unsent
            if phase == "pre_send":
                unsent = True

        ready()
        secret = daily_lists.credential(engine, grant.licence_id)
        try:
            reply = egress.mairui_get(
                lease=lease,
                core=core,
                engine=engine,
                licence_id=grant.licence_id,
                user_id=grant.user_id,
                path=ENDPOINT.format(code=code[:6]),
                secret=secret,
                priority=Priority.P2,
                clock=clock,
                stop=daily_lists.STOP,
                halt=daily_lists.HALT,
                query=daily_bars.history_query(grant.start, grant.end),
                decimal=True,
                preflight=ready,
                wire_allowed=allowed,
                on_raw_response=received,
                on_transport=activity,
                persist_network_backoff=True,
            )
        except egress.EgressDenied as exc:
            if denied is not None and exc.code == "wire_authorization_denied":
                raise denied from None
            raise
        finally:
            if reserved and unsent:
                with engine.begin() as conn:
                    conn.execute(delete(raw_payloads).where(raw_payloads.c.id == marker))
                    conn.execute(
                        update(ingest_request_log)
                        .where(ingest_request_log.c.id == attempt)
                        .values(status="dropped", finished_at=clock())
                    )
        if not reserved or unsent:
            raise FundFlowError("fund_flow_not_sent")
        at = clock()
        ok = False
        digest = None
        # Keep source-shaped raw bytes for audit even if transport or identity failed.
        # Unstructured upstream errors and reflected credentials are never exported.
        if (
            packet is not None
            and isinstance(reply.body, list)
            and secret.encode() not in packet[0]
            and secret not in json.dumps(reply.body, default=str, ensure_ascii=False)
        ):
            ok = (
                reply.signal == Signal.OK
                and reply.status == 200
                and _matches(reply.body, code, days)
            )
            raw, at = packet
            digest = hashlib.sha256(raw).hexdigest()
            details["content_base64"] = base64.b64encode(raw).decode("ascii")
        status = "ok" if ok else "failed"
        with engine.begin() as conn:
            conn.execute(
                update(raw_payloads)
                .where(raw_payloads.c.id == marker)
                .values(status=status, fetched_at=at, body=details, body_hash=digest)
            )
            conn.execute(
                update(ingest_request_log)
                .where(ingest_request_log.c.id == attempt)
                .values(
                    status="done" if ok else "failed", http_status=reply.status, finished_at=clock()
                )
            )
        if not ok:
            raise FundFlowError("fund_flow_response_unusable")
        with engine.connect() as conn:
            receipt = read_receipt(conn, grant, code, clock())
            if receipt is None:
                raise FundFlowError("fund_flow_receipt_missing")
            return receipt
