"""Unique Mairui HTTP egress for the ingest process (T-A87 / M-1, api-contract §7.11.5).

Only this module may open a socket to Mairui. Callers pass a fake ``transport``
in tests; production uses :func:`_https_get`. HALT / ``upstream_halted`` are never
cleared here.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import http.client
import io
import json
import logging
import os
import secrets
import socket
import ssl
import sys
import threading
import time
import uuid
from collections.abc import Buffer, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NoReturn, cast
from urllib.parse import quote

import redis
from sqlalchemy import Engine, func, insert, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from app.common.errors import AppError
from app.config import ConfigError, get_settings
from app.config_files import DEFAULT_HISTORY_PER_MINUTE
from app.db.tables.licences import data_licence_events, user_data_licence_status, user_data_licences
from app.ingest import egress_limiter as pacing
from app.ingest import ip_limit as ipl
from app.ingest import netguard as ng
from app.ingest.core import Call, IngestCore
from app.ingest.daily_lists import HALT as SHARED_HALT
from app.ingest.daily_lists import DailyHaltError, response_signal
from app.ingest.mode import VERIFY_OFFLINE_REASON, verification_is_offline
from app.ingest.scheduler import Dispatch
from app.ingest.state import Priority, Transition
from app.ingest.upstream import Signal
from app.schemas.enums import DataLicenceStatus, DataLicenceTier

HOST = "api.mairuiapi.com"
EGRESS_DENIED_CODES = frozenset(
    {
        "halt_present",
        "single_egress_not_held",
        "core_unavailable",
        "licence_unavailable",
        "core_denied",
        VERIFY_OFFLINE_REASON,
        "shared_rate_limited",
        "shared_pause",
        "shared_limiter_unavailable",
        "higher_priority_pending",
        "wire_authorization_denied",
    }
)
ADMIT_BUDGET_S = 2.8
MAX_SLOT_WAIT_S = 1.0
WINDOW_RECHECK_BUDGET_S = 0.5  # T-A93: ⑦ lease re-check, independent of admit deadline
HALT_PERSIST_FAILED = b"licence_status_persist_failed"
HALT_HARD = b"upstream_hard_stop"
_FATAL_HALT_MESSAGE = "ingest 致命：证书状态与停机标志均无法持久化"


class EgressDenied(Exception):  # noqa: N818
    """Fail-closed refusal before any Mairui socket. ``code`` is a fixed token."""

    def __init__(self, code: str, *, until: dt.datetime | None = None) -> None:
        self.until = until
        if code not in EGRESS_DENIED_CODES:
            raise ValueError("invalid EgressDenied code")
        self.code = code
        super().__init__(code)


def install_guard() -> None:
    """Install the network guard for a standalone process using this egress."""
    ng.install()


# Release records only (T-A91: not the admit criterion). Issued nonces live in the
# HMAC closure below; stuffing these dicts must not admit a forged lease.
_ISSUED_LEASES: dict[str, EgressLease] = {}
_LEASE_LOCK_CONN: dict[str, object] = {}

# Terminal / admin-paused / expired — must not be downgraded to active (M-2).
_STRICT_STATUSES = frozenset(
    {
        DataLicenceStatus.INVALID,
        DataLicenceStatus.PAUSED_BY_ADMIN,
        DataLicenceStatus.EXPIRED,
    }
)


@dataclass(frozen=True)
class EgressLease:
    held: bool
    nonce: str = ""
    thread_id: int = 0
    lock_pid: int = 0
    mac: bytes = b""


@dataclass(frozen=True)
class EgressResult:
    status: int
    body: object
    signal: Signal
    transitions: list[Transition]


def _bind_lease_auth() -> tuple[
    Callable[[object, int, int], EgressLease],
    Callable[[EgressLease | None, float | None], bool],
    Callable[[str], None],
]:
    key = secrets.token_bytes(32)
    issued: dict[str, object] = {}

    def _mac(nonce: str, thread_id: int, lock_pid: int) -> bytes:
        payload = f"{nonce}\n{thread_id}\n{lock_pid}".encode("ascii")
        return hmac.new(key, payload, hashlib.sha256).digest()

    def issue(lock: object, lock_pid: int, thread_id: int) -> EgressLease:
        nonce = secrets.token_hex(16)
        mac = _mac(nonce, thread_id, lock_pid)
        lease = EgressLease(
            held=True, nonce=nonce, thread_id=thread_id, lock_pid=lock_pid, mac=mac
        )
        issued[nonce] = lock
        _ISSUED_LEASES[nonce] = lease
        _LEASE_LOCK_CONN[nonce] = lock
        return lease

    def valid(lease: EgressLease | None, deadline: float | None = None) -> bool:
        if lease is None or not getattr(lease, "held", False):
            return False
        nonce = getattr(lease, "nonce", "") or ""
        thread_id = getattr(lease, "thread_id", 0)
        lock_pid = getattr(lease, "lock_pid", 0)
        mac = getattr(lease, "mac", b"") or b""
        if not nonce or not mac:
            return False
        expected = _mac(str(nonce), int(thread_id), int(lock_pid))
        if not hmac.compare_digest(mac, expected):
            return False
        if threading.get_ident() != int(thread_id):
            return False
        # ③ nonce still unreleased in the closure record — not module-dict membership.
        if nonce not in issued:
            return False
        if deadline is not None and (deadline - time.monotonic()) < 0.2:
            return False
        conn = issued[nonce]
        return _conn_holds_single_egress(conn, deadline)

    def release(nonce: str) -> None:
        issued.pop(nonce, None)
        _ISSUED_LEASES.pop(nonce, None)
        _LEASE_LOCK_CONN.pop(nonce, None)

    return issue, valid, release


_issue_lease, _lease_is_valid, _release_lease = _bind_lease_auth()


def lease_is_valid(lease: EgressLease | None, deadline: float) -> bool:
    """Check that the current thread still holds the issued egress lease."""
    return _lease_is_valid(lease, deadline)


def _conn_holds_single_egress(conn: object, deadline: float | None = None) -> bool:
    """Session still holds ``ingest:single-egress`` (T-A91 M-a / T-A92 M-1).

    Short transaction: ``SET LOCAL statement_timeout`` from the remaining admit
    budget, query ``pg_locks``, then commit/rollback immediately so the lock
    session is not idle in transaction during HTTP.
    """
    execute = getattr(conn, "execute", None)
    if not callable(execute):
        return False
    commit = getattr(conn, "commit", None)
    rollback = getattr(conn, "rollback", None)
    # Admit path (②) passes the admit deadline. Window re-check (⑦) passes an
    # independent 0.5s deadline (T-A93); SET LOCAL uses the remaining budget.
    remain = ADMIT_BUDGET_S if deadline is None else deadline - time.monotonic()
    if remain < 0.2:
        return False
    remain_ms = max(1, int(remain * 1000))
    try:
        execute(text(f"SET LOCAL statement_timeout = '{remain_ms}ms'"))
        held = execute(
            text(
                "SELECT EXISTS ("
                "  SELECT 1 FROM pg_locks"
                "  WHERE locktype = 'advisory' AND granted"
                "    AND pid = pg_backend_pid()"
                "    AND objsubid = 1"
                "    AND classid = ((hashtext('ingest:single-egress')::bigint) >> 32)::oid"
                "    AND objid = ((hashtext('ingest:single-egress')::bigint)"
                "                 & x'ffffffff'::bigint)::oid"
                ")"
            )
        ).scalar()
        if callable(commit):
            commit()
        return bool(held)
    except Exception:  # noqa: BLE001 — unreadable/timeout conn is not a held lease
        if callable(rollback):
            with suppress(Exception):
                rollback()
        return False


@contextmanager
def single_egress(engine: Engine) -> Iterator[EgressLease | None]:
    """Non-blocking session advisory lock ``ingest:single-egress`` (outermost).

    Yields an HMAC-bound ``EgressLease``. Callers must not construct an equivalent
    lease; ``mairui_get`` rejects forgeries with ``single_egress_not_held``.
    """
    with engine.connect() as lock:
        locked = lock.execute(
            text("SELECT pg_try_advisory_lock(hashtext('ingest:single-egress'))")
        ).scalar_one()
        lock.commit()
        if not locked:
            yield None
            return
        lock_pid = int(lock.execute(text("SELECT pg_backend_pid()")).scalar_one())
        lock.commit()
        lease = _issue_lease(lock, lock_pid, threading.get_ident())
        try:
            yield lease
        finally:
            _release_lease(lease.nonce)
            lock.execute(text("SELECT pg_advisory_unlock(hashtext('ingest:single-egress'))"))
            lock.commit()


def answered_status(error: BaseException, status: int | None) -> BaseException:
    """An answer that arrived before a local failure keeps its HTTP status on the error.

    Callers tell "answered" from "unanswered" by that status, so an error raised after the
    upstream answered must carry it (plan QUOTES-FAIL-RULE-1210, 4.2). A status already on
    the error is kept.
    """
    if status is not None and getattr(error, "http_status", None) is None:
        error.__dict__["http_status"] = status
    return error


class WireNetworkError(DailyHaltError):
    """Transport failed with unknown delivery after admission to the shared exit."""


class IncompleteResponseError(WireNetworkError):
    """The 200 header arrived, but its body could not be read completely."""

    def __init__(self) -> None:
        super().__init__("transport_or_response_failed_no_retry")
        self.http_status = 200
        self.evidence_code = "incomplete_response"


class _BeforeRequestError(Exception):
    """Carry a pre-send gate refusal across the sanitizing transport boundary."""


def _reject_json_constant(_value: str) -> NoReturn:
    raise ValueError("non_finite_json_number")


class _DeadlineRawIO(io.RawIOBase):
    """RawIO adapter so HTTPResponse.fp routes every readinto through _DeadlineSocket."""

    def __init__(self, wrapped: _DeadlineSocket) -> None:
        self._w = wrapped
        self._released = False

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        return self._w.recv_into(b)

    def close(self) -> None:
        if not self._released:
            self._released = True
            self._w._decref_io()
        super().close()


class _DeadlineSocket:
    """Socket wrapper enforcing an absolute read deadline on every send/recv call."""

    def __init__(
        self, sock: socket.socket, read_remaining: Callable[[], float], cap: float = 20.0
    ) -> None:
        self._sock = sock
        self._read_remaining = read_remaining
        self._cap = cap
        self._io_refs = 0
        self._closed = False

    def _decref_io(self) -> None:
        self._io_refs -= 1
        if self._closed and self._io_refs <= 0:
            self._sock.close()

    def _prepare(self) -> None:
        rem = self._read_remaining()
        if rem <= 0:
            raise TimeoutError("read_deadline_exceeded")
        self._sock.settimeout(min(self._cap, rem))

    def _check_after(self) -> None:
        if self._read_remaining() <= 0:
            raise TimeoutError("read_deadline_exceeded")

    def sendall(self, data: Buffer, flags: int = 0) -> None:
        self._prepare()
        self._sock.sendall(data, flags) if flags else self._sock.sendall(data)
        self._check_after()

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        self._prepare()
        chunk = self._sock.recv(bufsize, flags) if flags else self._sock.recv(bufsize)
        self._check_after()
        return chunk

    def recv_into(self, buffer: bytearray | memoryview, nbytes: int = 0, flags: int = 0) -> int:
        self._prepare()
        args = (buffer, nbytes, flags) if flags else ((buffer, nbytes) if nbytes else (buffer,))
        count = self._sock.recv_into(*args)
        self._check_after()
        return count

    def makefile(self, mode: str = "rb", buffering: int = -1) -> io.BufferedReader:
        if "r" not in mode or "b" not in mode or "w" in mode or "+" in mode:
            raise ValueError("unsupported_deadline_makefile_mode")
        self._io_refs += 1
        raw = _DeadlineRawIO(self)
        try:
            return (
                io.BufferedReader(raw)
                if buffering < 0
                else io.BufferedReader(raw, buffer_size=buffering)
            )
        except Exception:
            raw.close()
            raise

    def close(self) -> None:
        self._closed = True
        if self._io_refs <= 0:
            self._sock.close()

    def __getattr__(self, name: str) -> object:
        return getattr(self._sock, name)


def _apply_read_timeout(sock: socket.socket, read_remaining: Callable[[], float]) -> None:
    rem = read_remaining()
    if rem <= 0:
        raise TimeoutError("read_deadline_exceeded")
    sock.settimeout(min(20.0, rem))


def _https_get(
    path: str, secret: str, query: str = "", decimal: bool = False,
    *, before_connect: Callable[[], None] | None = None,
    at_wire: Callable[[], None] | None = None,
    read_remaining: Callable[[], float] | None = None,
    on_response: Callable[[object], None] | None = None,
    on_raw_response: Callable[[bytes], None] | None = None,
) -> tuple[int, object]:
    """Real Mairui transport. Resolve HOST, register IPs, connect by IP with SNI."""
    from decimal import Decimal

    sending = False
    raw: socket.socket | None = None
    tls: ssl.SSLSocket | None = None
    response: http.client.HTTPResponse | None = None
    try:
        if before_connect is not None:
            before_connect()
        infos = socket.getaddrinfo(HOST, 443, type=socket.SOCK_STREAM)
        sockaddr: tuple[object, ...] | None = None
        family: int = socket.AF_INET
        typ: int = socket.SOCK_STREAM
        proto = 0
        for fam, kind, pr, _canon, addr in infos:
            ng.register_resolved_ip(addr[0])
            if sockaddr is None:
                family, typ, proto, sockaddr = fam, kind, pr, addr
        # DNS can finish after the wire cutoff even if the admission was in time.
        if before_connect is not None:
            before_connect()
        if sockaddr is None:
            return 0, None
        raw = socket.socket(family, typ, proto)
        if read_remaining is not None:
            _apply_read_timeout(raw, read_remaining)
        else:
            raw.settimeout(20)
        raw.connect(sockaddr)
        if read_remaining is not None:
            _apply_read_timeout(raw, read_remaining)
        ctx = ssl.create_default_context()
        tls = ctx.wrap_socket(raw, server_hostname=HOST)
        conn = http.client.HTTPSConnection(HOST, timeout=20)
        conn.sock = (
            cast(ssl.SSLSocket, _DeadlineSocket(tls, read_remaining))
            if read_remaining is not None
            else tls
        )
        if at_wire is not None:
            at_wire()
        sending = True
        conn.request("GET", path + quote(secret, safe="") + query)
        response = conn.getresponse()
        max_payload = 16 * 1024 * 1024
        try:
            payload = response.read(max_payload + 1)
            # A bounded HTTPResponse.read can return a short Content-Length body silently.
            remaining = getattr(response, "length", None)
            if len(payload) <= max_payload and isinstance(remaining, int) and remaining > 0:
                raise http.client.HTTPException("incomplete_response")
        except (OSError, http.client.HTTPException):
            if response.status != 200:
                return response.status, None
            raise IncompleteResponseError() from None
        if len(payload) > max_payload:
            if response.status != 200:
                return response.status, None
            raise DailyHaltError("response_too_large")
        if on_raw_response is not None:
            on_raw_response(payload)
        try:
            body = json.loads(
                payload, parse_float=Decimal if decimal else float,
                parse_constant=_reject_json_constant,
            )
        except (RecursionError, ValueError) as exc:
            message = payload.decode("utf-8", errors="replace")
            if on_response is not None:
                on_response(message)
            # An unreadable JSON container cannot supply a business code. Preserve its text
            # for the observer and use HTTP status for settlement.
            body = None
            if (
                isinstance(exc, ValueError)
                and not message.lstrip("\ufeff \t\r\n").startswith(("[", "{"))
                and response_signal(response.status, message)[0] != Signal.OK
            ):
                body = message
        else:
            if on_response is not None:
                on_response(body)
            if decimal and isinstance(body, dict):
                body = json.loads(payload)
        return response.status, body
    except (DailyHaltError, _BeforeRequestError, ng.EgressBlocked):
        raise
    except OSError:
        if not sending:
            return 0, None
        raise WireNetworkError("uncertain_network_result") from None
    except http.client.HTTPException:
        raise WireNetworkError("transport_or_response_failed_no_retry") from None
    except Exception:  # noqa: BLE001 - sanitize; never chain upstream/credential detail
        raise DailyHaltError("transport_or_response_failed_no_retry") from None
    finally:
        if response is not None:
            with suppress(Exception):
                response.close()
        if tls is not None:
            with suppress(Exception):
                tls.close()
        elif raw is not None:
            with suppress(Exception):
                raw.close()


def _write_halt(halt: Path, payload: bytes = HALT_HARD) -> bool:
    """O_EXCL 0600 fsync. FileExistsError counts as success. Returns False on I/O error."""
    try:
        fd = os.open(halt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        return True
    except FileExistsError:
        return True
    except Exception:  # noqa: BLE001
        return False


def _halt_or_die(halt: Path) -> None:
    if _write_halt(halt, HALT_PERSIST_FAILED):
        return
    print(_FATAL_HALT_MESSAGE, file=sys.stderr)
    os._exit(74)


def _persist_licence_status(
    engine: Engine,
    *,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    to_status: DataLicenceStatus,
    event: str,
    upstream_code: str | None,
    now: dt.datetime,
) -> None:
    """Write terminal/pause status to ``user_data_licences`` + event (T-A89 M-2).

    Uses existing columns/events only — no migration. Actor is ``ingest``.
    """
    with engine.begin() as conn:
        row = conn.execute(
            select(user_data_licences.c.id, user_data_licences.c.status).where(
                user_data_licences.c.id == licence_id,
                user_data_licences.c.user_id == user_id,
                user_data_licences.c.deleted_at.is_(None),
            )
        ).first()
        if row is None:
            raise RuntimeError("licence_row_missing")
        values: dict[str, object] = {
            "status": to_status.value,
            "status_changed_at": now,
            "updated_at": now,
        }
        if upstream_code is not None:
            values["last_error_code"] = upstream_code
            values["last_error_at"] = now
        conn.execute(
            update(user_data_licences)
            .where(user_data_licences.c.id == licence_id)
            .values(**values)
        )
        conn.execute(
            insert(data_licence_events).values(
                licence_id=licence_id,
                user_id=user_id,
                event=event,
                actor="ingest",
                from_status=row.status,
                to_status=to_status.value,
                upstream_code=upstream_code,
                at=now,
            )
        )


def _row_active_licence(
    conn: Connection,
    *,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    now: dt.datetime,
    verify: bool = False,
) -> tuple[DataLicenceTier, DataLicenceStatus, dt.date | None, int | None]:
    row = conn.execute(
        select(
            user_data_licence_status.c.tier,
            user_data_licence_status.c.per_minute_limit_override,
            user_data_licence_status.c.status,
            user_data_licence_status.c.expires_on,
            user_data_licence_status.c.paused_until,
            user_data_licence_status.c.deleted_at,
        ).where(
            user_data_licence_status.c.id == licence_id,
            user_data_licence_status.c.user_id == user_id,
        )
    ).first()
    if row is None or row.deleted_at is not None:
        raise EgressDenied("licence_unavailable")
    # T-B141: verify_licence may run while still pending_verification (or re-test
    # an already-active row). Non-verify callers still require active.
    allowed = {DataLicenceStatus.ACTIVE.value}
    if verify:
        allowed.add(DataLicenceStatus.PENDING_VERIFICATION.value)
    if row.status not in allowed:
        raise EgressDenied("licence_unavailable")
    if row.paused_until is not None and row.paused_until > now:
        raise EgressDenied("core_denied", until=row.paused_until)
    return (
        DataLicenceTier(row.tier), DataLicenceStatus(row.status), row.expires_on,
        row.per_minute_limit_override,
    )


def _load_active_licence(
    engine: Engine, *, licence_id: uuid.UUID, user_id: uuid.UUID, now: dt.datetime
) -> tuple[DataLicenceTier, DataLicenceStatus, dt.date | None]:
    """Legacy helper (non-admit paths). Admit uses ``_row_active_licence`` on its txn."""
    with engine.connect() as conn:
        tier, status, expires_on, _ = _row_active_licence(
            conn, licence_id=licence_id, user_id=user_id, now=now,
        )
        return tier, status, expires_on


def _mark_fail_closed(core: IngestCore, user_id: uuid.UUID, now: dt.datetime) -> None:
    mem = core._user_mem(user_id)
    mem.hits.clear()
    mem.escalated_until = ipl.later(
        mem.escalated_until,
        ipl.fail_closed_until(now, core.cfg.ip_limited_escalate.pause_s),
    )


def _admit(
    *,
    core: IngestCore,
    engine: Engine,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    now: dt.datetime,
    deadline: float,
    verify: bool = False,
) -> tuple[DataLicenceTier, DataLicenceStatus, dt.date | None]:
    """Single connection, single transaction, one lock (T-A91 M-b)."""
    remain = deadline - time.monotonic()
    if remain < 0.2:
        _mark_fail_closed(core, user_id, now)
        raise EgressDenied("core_denied")
    flush_ok = False
    flush_needed = False
    try:
        with engine.connect() as conn, conn.begin():
            remain = deadline - time.monotonic()
            if remain < 0.2:
                raise TimeoutError("admit_deadline")
            remain_ms = max(1, int(remain * 1000))
            lock_ms = min(1000, remain_ms)
            conn.execute(text(f"SET LOCAL lock_timeout = '{lock_ms}ms'"))
            conn.execute(text(f"SET LOCAL statement_timeout = '{remain_ms}ms'"))
            ipl.acquire_ip_limit_lock(conn, user_id)
            tier, status, expires_on, override = _row_active_licence(
                conn, licence_id=licence_id, user_id=user_id, now=now, verify=verify
            )
            core.upsert(
                licence_id,
                user_id=user_id,
                tier=tier,
                status=status,
                expires_on=expires_on,
                per_minute_override=override,
                now=now,
                hydrate=False,
            )
            flush_needed = core._user_mem(user_id).pending_escalation is not None
            flush_ok = core.rehydrate_locked(conn, user_id, now)
    except EgressDenied:
        raise
    except Exception:  # noqa: BLE001 — fail-closed
        _mark_fail_closed(core, user_id, now)
        raise EgressDenied("core_denied") from None
    if flush_ok:
        core._user_mem(user_id).pending_escalation = None
    elif flush_needed:
        # SAVEPOINT failed: pending kept, this call denies as escalated (M-b).
        _mark_fail_closed(core, user_id, now)
        raise EgressDenied("core_denied")
    return tier, status, expires_on


def _settle_failed_call(
    core: IngestCore, dispatched: Dispatch[Call], clock: Callable[[], dt.datetime], *, verify: bool
) -> None:
    """Transport failed: normal calls go through ``core.complete``; T-B141 verify calls only
    release the slot (no status transition)."""
    if verify:
        core.scheduler.release(dispatched.licence_id)
    else:
        core.complete(dispatched, Signal.NETWORK, clock())


def _persist_pause(
    engine: Engine, core: IngestCore, licence_id: uuid.UUID, user_id: uuid.UUID,
    signal: Signal, recognized: dt.datetime,
) -> None:
    state = core.state(licence_id)
    until = max(filter(None, (recognized + dt.timedelta(seconds=60), state.paused_until,
                              state.backoff_until)))
    if signal == Signal.QUOTA:
        from app.ingest.state import next_quota_resume

        until = max(until, next_quota_resume(recognized, core.cfg.quota_resume_at))
    try:
        with engine.begin() as conn:
            conn.execute(update(user_data_licences).where(
                user_data_licences.c.id == licence_id, user_data_licences.c.user_id == user_id,
            ).values(paused_until=func.greatest(user_data_licences.c.paused_until, until))
                         .returning(user_data_licences.c.id)).scalar_one()
    except Exception:  # noqa: BLE001 - a lost durable pause must fail closed
        raise DailyHaltError("backoff_persist_failed") from None


def _wait_for_slot(
    engine: Engine, licence_id: uuid.UUID, per_minute: int, path: str,
    check: Callable[[], None], *, shared_per_minute: int, history_full_per_minute: int,
    history_per_minute: int | None,
) -> pacing.Slot:
    deadline = time.monotonic() + MAX_SLOT_WAIT_S
    while True:
        check()
        try:
            slot = pacing.reserve(
                engine, licence_id, per_minute, path, shared_per_minute=shared_per_minute,
                history_full_per_minute=history_full_per_minute,
                history_per_minute=history_per_minute,
            )
        except SQLAlchemyError:
            raise EgressDenied("shared_limiter_unavailable") from None
        if isinstance(slot, pacing.Slot):
            return slot
        if slot.paused:
            raise EgressDenied("shared_pause", until=slot.until)
        seconds = (slot.until - slot.now).total_seconds()
        if seconds > deadline - time.monotonic():
            raise EgressDenied("shared_rate_limited", until=slot.until)
        time.sleep(seconds)


@lru_cache(maxsize=4)
def _operator_redis(url: str, timeout: float) -> redis.Redis:
    return redis.Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout)


def _check_operator_pause() -> None:
    settings = get_settings()
    if settings.redis_url is None:
        # PostgreSQL remains the shared limiter for callers without a Redis configuration.
        return
    client = _operator_redis(settings.redis_url, settings.health_check_timeout_s)
    if client.exists(settings.ingest_paused_key):
        raise EgressDenied("shared_pause")


def check_operator_pause() -> None:
    """Recheck the shared operator pause after an egress reservation."""
    _check_operator_pause()


def _history_yield(
    engine: Engine, now: dt.datetime, *,
    benchmark_close_ready: Callable[[Connection, dt.datetime], bool] | None = None,
) -> dt.datetime | None:
    """Leave active market windows and eligible close intents to higher priorities."""
    from app.ingest.daily_bars_plan import BEIJING
    from app.ingest.daily_bars_routine import routine_close_pending
    from app.ingest.daily_bars_schedule import benchmark_before_report, delayed_until
    from app.reports.service import covered

    local = now.astimezone(BEIJING)
    with engine.connect() as conn:
        if (until := delayed_until(conn, now, "backfill", 1)) and (
            benchmark_close_ready is None or not benchmark_before_report(now)
            or not benchmark_close_ready(conn, now)
        ):
            return until
        # The history schedule reopens before the realtime afternoon session ends.
        if dt.time(14, 57) <= local.time() < dt.time(15) and covered(conn, local.date()):
            return dt.datetime.combine(local.date(), dt.time(15), BEIJING)
        if routine_close_pending(conn, now):
            return now + dt.timedelta(seconds=1)
    return None


def mairui_get(
    *,
    lease: EgressLease | None,
    core: IngestCore | None,
    engine: Engine,
    licence_id: uuid.UUID,
    user_id: uuid.UUID,
    path: str,
    secret: str,
    priority: Priority,
    clock: Callable[[], dt.datetime],
    stop: Path,
    halt: Path,
    transport: Callable[..., tuple[int, object]] = _https_get,
    verify: bool = False,
    query: str = "",
    decimal: bool = False,
    before_send: Callable[[], None] | None = None,
    wire_allowed: Callable[[], bool] | None = None,
    wire_deadline: dt.datetime | None = None,
    read_deadline: dt.datetime | None = None,
    preflight: Callable[[], None] | None = None,
    on_response: Callable[[object], None] | None = None,
    on_transport: Callable[[str, dict[str, object]], None] | None = None,
    on_pre_send_refusal: Callable[[], None] | None = None,
    on_raw_response: Callable[[bytes], None] | None = None,
    persist_network_backoff: bool = False,
    benchmark_close_ready: Callable[[Connection, dt.datetime], bool] | None = None,
) -> EgressResult:
    """Hold the exclusive lease throughout pacing, admission, HTTP and settlement.

    An observer failure is isolated from settlement. A standalone caller can persist
    transport backoff so it remains visible after its in-memory core exits.
    """
    if benchmark_close_ready is not None:
        from app.ingest import benchmark_close
        from app.ingest.index_bars import BENCHMARK, HISTORY_PATH, LIST_PATH

        allowed_paths = {
            LIST_PATH,
            HISTORY_PATH.format(code=BENCHMARK),
            *(HISTORY_PATH.format(code=code) for code in benchmark_close.CODES),
        }
        if path not in allowed_paths:
            benchmark_close_ready = None

    def observe_transport(phase: str, data: dict[str, object]) -> None:
        if on_transport is not None:
            try:
                on_transport(phase, data)
            except Exception:  # noqa: BLE001 - evidence failure never changes delivery
                logging.getLogger(__name__).warning("Mairui transport observer failed")

    # Keep passive evidence separate from the full observer's post-charge gate checks.
    wire_started = False

    def observe_pre_send() -> None:
        observe_transport("pre_send", {"path": path, "reason": "rejected"})
        if on_pre_send_refusal is not None and not wire_started:
            try:
                on_pre_send_refusal()
            except Exception:  # noqa: BLE001 - evidence failure never changes delivery
                logging.getLogger(__name__).warning("Mairui pre-send observer failed")

    def observe_response(body: object) -> None:
        if on_response is not None:
            try:
                on_response(body)
            except Exception:  # noqa: BLE001 - observer failures must not change settlement
                logging.getLogger(__name__).warning("Mairui response observer failed")

    def observe_raw_response(raw: bytes) -> None:
        if on_raw_response is not None:
            try:
                on_raw_response(raw)
            except Exception:  # noqa: BLE001 - evidence failure never changes delivery
                logging.getLogger(__name__).warning("Mairui raw response observer failed")

    if verify and verification_is_offline():
        raise EgressDenied(VERIFY_OFFLINE_REASON)

    def check_gates() -> None:
        if stop.exists() or halt.exists() or halt.with_name(SHARED_HALT.name).exists():
            raise EgressDenied("halt_present")
        if not _lease_is_valid(lease, time.monotonic() + WINDOW_RECHECK_BUDGET_S):
            raise EgressDenied("single_egress_not_held")
        if core is None:
            raise EgressDenied("core_unavailable")

    def check_shared_state() -> None:
        try:
            if wait := pacing.pause(engine):
                raise EgressDenied("shared_pause", until=wait.until)
            _check_operator_pause()
            if priority == Priority.P2:
                until = _history_yield(engine, clock(), benchmark_close_ready=benchmark_close_ready)
                if until:
                    raise EgressDenied("higher_priority_pending", until=until)
        except (SQLAlchemyError, redis.RedisError, ConfigError, AppError):
            raise EgressDenied("shared_limiter_unavailable") from None

    check_gates()
    if preflight:
        preflight()
    assert core is not None  # noqa: S101 - check_gates rejects a missing core.
    _admit(
        core=core,
        engine=engine,
        licence_id=licence_id,
        user_id=user_id,
        now=clock(),
        deadline=time.monotonic() + ADMIT_BUDGET_S,
        verify=verify,
    )
    now = clock()
    try:
        check_gates()
        check_shared_state()
    except Exception:
        observe_pre_send()
        raise
    if preflight:
        preflight()
    mem_status = core.state(licence_id).status
    if mem_status in _STRICT_STATUSES:
        raise EgressDenied("licence_unavailable")

    call = Call(endpoint=path, verify=verify, shared_pacing=True)
    core.submit(licence_id, priority, call)
    dispatched = core.next_call(now)
    if (
        dispatched is None
        or dispatched.licence_id != licence_id
        or dispatched.item is not call
    ):
        core.scheduler.drop_licence(licence_id)
        state = core.state(licence_id)
        until = max(
            (
                v
                for v in (
                    core._user_mem(user_id).escalated_until,
                    state.backoff_until,
                    state.paused_until,
                )
                if v and v > now
            ),
            default=now + dt.timedelta(seconds=60),
        )
        raise EgressDenied("core_denied", until=until)

    if stop.exists() or halt.exists():
        core.scheduler.release(licence_id)
        core.scheduler.drop_licence(licence_id)
        raise EgressDenied("halt_present")

    slot: pacing.Slot | None = None

    def check_wire() -> None:
        check_gates()
        if verify and verification_is_offline():
            raise EgressDenied(VERIFY_OFFLINE_REASON)
        check_shared_state()

    charged_before_request = False

    def final_check() -> None:
        nonlocal charged_before_request
        try:
            check_wire()
            if before_send is not None:
                before_send()
            check_gates()
            _check_operator_pause()
            if slot is None:
                raise EgressDenied("shared_limiter_unavailable")
            pacing.mark_wire(engine, slot)
            charged_before_request = True
            check_gates()
        except (SQLAlchemyError, redis.RedisError, ConfigError):
            raise _BeforeRequestError from EgressDenied("shared_limiter_unavailable")
        except Exception as exc:
            raise _BeforeRequestError from exc

    authorization_refused = False
    wire_started_at: float | None = None
    # The HTTP status once the upstream has answered, set before any local wrap-up runs.
    answered: int | None = None
    try:
        limited = False
        try:
            with ng.egress_window(
                lease, lambda: _lease_is_valid(lease, time.monotonic() + WINDOW_RECHECK_BUDGET_S)
            ):
                try:
                    slot = _wait_for_slot(
                        engine, licence_id, core.licences[licence_id].bucket.per_minute,
                        path, check_wire, shared_per_minute=core.cfg.shared_per_minute,
                        history_full_per_minute=core.cfg.history_full_per_minute,
                        history_per_minute=(
                            getattr(core.cfg, "history_per_minute", DEFAULT_HISTORY_PER_MINUTE)
                            if priority == Priority.P2 else None
                        ),
                    )
                except Exception as exc:
                    raise _BeforeRequestError from exc
                def before_connect() -> None:
                    if wire_deadline is not None and clock() >= wire_deadline:
                        raise _BeforeRequestError from EgressDenied("wire_authorization_denied")

                def at_wire() -> None:
                    nonlocal wire_started, wire_started_at, authorization_refused
                    nonlocal charged_before_request
                    final_check()
                    if wire_allowed is not None:
                        try:
                            if not wire_allowed():
                                authorization_refused = True
                                raise EgressDenied("wire_authorization_denied")
                        except Exception as exc:
                            raise _BeforeRequestError from exc
                    wire_started = True
                    wire_started_at = time.monotonic()
                    observe_transport("wire", {"path": path, "http_status": None})
                    try:
                        if on_transport is not None:
                            check_gates()
                            check_shared_state()
                        # The queued receipt and shared gates may have blocked past expiry.
                        if wire_deadline is not None and clock() >= wire_deadline:
                            raise EgressDenied("wire_authorization_denied")
                    except Exception as exc:
                        observe_transport("wire_reject", {"path": path})
                        raise _BeforeRequestError from exc
                    charged_before_request = False

                if transport is _https_get:
                    deadline_options: dict[str, object] = {}
                    if wire_deadline is not None:
                        deadline_options["before_connect"] = before_connect
                    if read_deadline is not None:
                        read_limit = read_deadline
                        deadline_options["read_remaining"] = (
                            lambda: (read_limit - clock()).total_seconds()
                        )
                    status_code, body = transport(
                        path, secret, query, decimal=decimal, at_wire=at_wire,
                        **deadline_options,
                        on_response=None if on_response is None else observe_response,
                        on_raw_response=(
                            None if on_raw_response is None else observe_raw_response
                        ),
                    )
                    answered = status_code or None
                else:
                    at_wire()
                    if decimal:
                        status_code, body = transport(path, secret, query, decimal=True)
                    elif query:
                        status_code, body = transport(path, secret, query)
                    else:
                        status_code, body = transport(path, secret)
                    answered = status_code or None
                    if on_response is not None and status_code:
                        observe_response(body)
            pre_send_failed = status_code == 0 and not wire_started
            if pre_send_failed:
                observe_pre_send()
            signal, business_code = response_signal(status_code, body)
            if not pre_send_failed:
                observe_transport("response", {
                "path": path, "http_status": status_code or None,
                "mairui_code": business_code, "classification": signal.value,
                    "latency_ms": (
                        int((time.monotonic() - wire_started_at) * 1000)
                        if wire_started_at is not None else None
                    ),
                })
            limited = status_code in (103, 429) or signal == Signal.IP_LIMITED
        except _BeforeRequestError:
            # A continuation's shared gate may refuse before the deadline check runs.
            # Refund only a committed charge that never left the final send gate.
            if wire_deadline is not None and charged_before_request:
                wire_started = False
                authorization_refused = True
            raise
        finally:
            if slot is not None:
                pacing.settle(
                    engine, slot,
                    stop_for=dt.timedelta(seconds=core.cfg.ip_limited_pause_s) if limited else None,
                    authorization_refused=authorization_refused,
                )
    except _BeforeRequestError as exc:
        observe_pre_send()
        core.scheduler.release(licence_id)
        raise cast(BaseException, exc.__cause__) from None
    except ng.EgressBlocked:
        _settle_failed_call(core, dispatched, clock, verify=verify)
        raise DailyHaltError("transport_or_response_failed_no_retry") from None
    except BaseException as exc:
        # L-c: BaseException (KeyboardInterrupt / CancelledError) must complete too.
        if not wire_started:
            observe_pre_send()
        elif wire_started:
            observe_transport("error", {
                "path": path,
                "http_status": getattr(exc, "http_status", None),
                "token": getattr(
                    exc, "evidence_code",
                    str(exc) if isinstance(exc, WireNetworkError)
                    else "transport_or_egress_failed_no_retry",
                ),
            })
        _settle_failed_call(core, dispatched, clock, verify=verify)
        if persist_network_backoff and not verify and isinstance(
            exc, (WireNetworkError, OSError, http.client.HTTPException)
        ):
            _persist_pause(engine, core, licence_id, user_id, Signal.NETWORK, clock())
        # The error observation above is the egress's own evidence and stays as it was. From here
        # on the error goes to the caller: an answer that had arrived keeps its status on it.
        if isinstance(exc, DailyHaltError):
            answered_status(exc, answered)
            raise
        if isinstance(exc, (OSError, http.client.HTTPException)):
            raise answered_status(
                WireNetworkError("transport_or_response_failed_no_retry"), answered) from None
        if isinstance(exc, Exception):
            raise answered_status(
                DailyHaltError("transport_or_response_failed_no_retry"), answered) from None
        raise

    if status_code == 503 and signal == Signal.UNKNOWN_RESPONSE:
        signal = Signal.SERVER_ERROR
    recognized = clock()
    if signal != Signal.OK:
        logging.getLogger(__name__).info(
            "Mairui response http=%s business=%s classification=%s recognized_at=%s",
            status_code or None, business_code, signal.value, recognized.isoformat(),
        )
    # T-A89 M-2: 102 / INVALID — persist to DB BEFORE complete; write fail → M-c.
    if not verify and signal == Signal.INVALID:
        try:
            _persist_licence_status(
                engine,
                licence_id=licence_id,
                user_id=user_id,
                to_status=DataLicenceStatus.INVALID,
                event="invalid",
                upstream_code="102",
                now=clock(),
            )
        except Exception:  # noqa: BLE001 — event/row write failure → core_denied
            _halt_or_die(halt)
            core.complete(dispatched, Signal.INVALID, clock())
            raise EgressDenied("core_denied") from None

    if verify and signal != Signal.IP_LIMITED:
        core.scheduler.release(licence_id)
        transitions: list[Transition] = []
    else:
        transitions = core.complete(dispatched, signal, recognized,
                          upstream_code=business_code or str(status_code))
    if signal in {Signal.IP_LIMITED, Signal.RATE_LIMITED, Signal.SUSPECTED_LIMIT,
                  Signal.SERVER_ERROR, Signal.NETWORK, Signal.QUOTA}:
        _persist_pause(engine, core, licence_id, user_id, signal, recognized)
    if not pre_send_failed:
        observe_transport("settled", {"path": path})
    return EgressResult(status=status_code, body=body, signal=signal, transitions=transitions)
