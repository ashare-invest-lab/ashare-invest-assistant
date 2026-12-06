"""One authorised security per invocation: keep the income statement bytes as they came back.

``capture_income_statement`` is the income-statement request of G-BE-R4-EGRESS (#657@63730de4)
behind the controlled authorisation file, the pre-send ledger and the shared exit that the
funding range already uses. It sends at most one request, and only when the file names this
owner, this licence, this endpoint, this security and a window that contains the clock. The
request itself is as #657 wrote it: the shared STOP, the shared halt and this chain's own domain
halt, priority P1.

The allowance is not a command argument. It is one request when the authorisation proves a
balance of at least one call and the pre-send ledger holds no attempt for that authorisation
yet; a later entry under the same authorisation sends nothing, whatever came back. Without an
authorisation nothing is sent and the missing items are named.

The bytes that come back are given unchanged to ``record_income_receipt`` under the same
licence, in one transaction with the ledger settlement. A response that is not a complete
success, and a request whose result is unknown, stay in the ledger as they were left.

Nothing calls this on a schedule. Installing an authorisation and any real request stay with
the user's own approval.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from sqlalchemy import Connection, Engine, delete, func, insert, select, update

from app.db.tables.market import raw_payloads, securities
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata import financial_report_receipts
from app.marketdata.daily_bars import _approved_owners
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.financial_report_receipts import (
    IncomeReceiptError,
    Recorded,
    record_income_receipt,
)

#: The request as #657 wrote it. The receipt ledger names the same endpoint without the slash.
ENDPOINT = "/hsstock/financial/income/{code}/"
DATASET: Final = financial_report_receipts.DATASET
KEY = "mairui.financial_report.income"
KIND = "mairui_financial_income"
AUTHORIZATION = Path("/run/aia/receipts/mairui-financial-income.json")
HALT = Path("/run/aia/state/halt/mairui-financial-income.HALTED")
CODE = re.compile(r"[0-9]{6}\.(SH|SZ)")
CALLS_PER_RUN: Final = 1
#: What the authorisation has to name; the balance is judged apart so that its absence is said.
IDENTITY_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "kind",
        "user_id",
        "licence_id",
        "authorization_id",
        "endpoint",
        "code",
        "not_before",
        "expires_at",
    }
)
MISSING_ITEMS: Final = "owner,licence,endpoint,security,not_before,expires_at,max_calls"


class IncomeStatementError(ValueError):
    """Fixed operator-safe reason, with the few times or counts that show the decision."""

    def __init__(self, reason: str, **shown: object) -> None:
        self.reason = reason
        self.shown = shown
        super().__init__(reason)


@dataclass(frozen=True)
class Scope:
    user_id: uuid.UUID
    licence_id: uuid.UUID
    authorization_id: uuid.UUID
    endpoint: str
    code: str
    not_before: dt.datetime
    expires_at: dt.datetime
    max_calls: int


@dataclass(frozen=True)
class Captured:
    """What one capture left behind; both ids are None when no period was disclosed."""

    code: str
    batch_id: uuid.UUID | None
    receipt_id: uuid.UUID | None
    inserted: int
    revised: int
    unchanged: int
    requested_at: dt.datetime
    received_at: dt.datetime
    sha256: str


def _uuid(value: str) -> uuid.UUID:
    return uuid.UUID(value)


def scope() -> Scope:
    """The installed authorisation. Nothing is read outside it; the balance is proven or named."""
    path = AUTHORIZATION
    if not daily_bars._receipt_permission_ok(path):
        raise IncomeStatementError("income_statement_scope_missing", missing=MISSING_ITEMS)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(8193)
        d = json.loads(raw)
        if len(raw) > 8192 or not isinstance(d, dict):
            raise ValueError
        if not IDENTITY_FIELDS <= set(d) <= IDENTITY_FIELDS | {"max_calls"}:
            raise ValueError
        if d["kind"] != KIND or not all(
            isinstance(d[field], str) for field in IDENTITY_FIELDS - {"kind"}
        ):
            raise ValueError
        grant = Scope(
            _uuid(d["user_id"]),
            _uuid(d["licence_id"]),
            _uuid(d["authorization_id"]),
            d["endpoint"],
            d["code"],
            dt.datetime.fromisoformat(d["not_before"]),
            dt.datetime.fromisoformat(d["expires_at"]),
            0,
        )
        if (
            not CODE.fullmatch(grant.code)
            or grant.not_before.tzinfo is None
            or grant.expires_at.tzinfo is None
            or grant.not_before >= grant.expires_at
        ):
            raise ValueError
    except (OSError, ValueError, TypeError, AttributeError):
        raise IncomeStatementError("income_statement_scope_invalid") from None
    if grant.endpoint != ENDPOINT:
        raise IncomeStatementError("income_statement_endpoint_mismatch")
    balance = d.get("max_calls")
    if type(balance) is not int or balance < 0:
        raise IncomeStatementError("income_statement_balance_unproven")
    return replace(grant, max_calls=balance)


def _window(grant: Scope, now: dt.datetime) -> None:
    if now < grant.not_before:
        raise IncomeStatementError(
            "income_statement_scope_not_yet_valid",
            now=now.isoformat(), not_before=grant.not_before.isoformat(),
        )
    if now >= grant.expires_at:
        raise IncomeStatementError(
            "income_statement_scope_expired",
            now=now.isoformat(), expires_at=grant.expires_at.isoformat(),
        )


def _check_halt() -> None:
    # Retain #657's domain STOP/HALT check alongside the shared egress gate.
    for gate in (daily_lists.STOP, daily_lists.HALT, HALT):
        try:
            gate.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            # An unreadable gate cannot be treated as absent.
            pass
        raise IncomeStatementError("income_statement_halted")


def _bound(conn: Connection, grant: Scope, code: str, now: dt.datetime) -> None:
    """The security is the authorised one; the owner is approved and holds that licence now."""
    if code != grant.code:
        raise IncomeStatementError("income_statement_security_mismatch")
    stock = conn.execute(
        select(securities.c.code).where(securities.c.code == code, securities.c.type == "stock")
    ).first()
    if stock is None:
        raise IncomeStatementError("income_statement_security_unknown")
    if grant.user_id not in _approved_owners(conn):
        raise IncomeStatementError("income_statement_owner_mismatch")
    if active_licence_id(conn, grant.user_id, now) != grant.licence_id:
        raise IncomeStatementError("income_statement_licence_mismatch")


def _identity(grant: Scope) -> dict[str, str]:
    return {
        "source": "mairui",
        "dataset": DATASET,
        "endpoint": ENDPOINT,
        "owner": str(grant.user_id),
        "licence": str(grant.licence_id),
        "code": grant.code,
        "authorization": str(grant.authorization_id),
    }


def _key(identity: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _attempts(conn: Connection, grant: Scope) -> int:
    """Attempts the pre-send ledger holds for this authorisation, whatever came back."""
    used = conn.scalar(
        select(func.count())
        .select_from(raw_payloads)
        .where(
            raw_payloads.c.endpoint == ENDPOINT,
            raw_payloads.c.body["scope_id"].astext == str(grant.authorization_id),
        )
    )
    return int(used or 0)


def _budget(grant: Scope, used: int) -> None:
    """One request per run, and only from an authorisation whose proven balance is untouched."""
    if grant.max_calls < CALLS_PER_RUN or used:
        raise IncomeStatementError(
            "income_statement_budget_exhausted", used=used, max_calls=grant.max_calls
        )


def _reflects(secret: str, raw: bytes, body: object) -> bool:
    return secret.encode() in raw or secret in json.dumps(body, default=str, ensure_ascii=False)


def capture_income_statement(
    engine: Engine, core: IngestCore, code: str, clock: Callable[[], dt.datetime]
) -> Captured:
    """#657's income statement request and the shared exit, with a durable attempt and receipt."""
    grant = scope()
    if not CODE.fullmatch(code):
        raise IncomeStatementError("income_statement_code_invalid")
    now = clock()
    _window(grant, now)
    _check_halt()
    with engine.connect() as conn:
        # Said before any lease, pacing or admission: an authorisation never sends twice.
        _budget(grant, _attempts(conn, grant))
        _bound(conn, grant, code, now)
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise IncomeStatementError("income_statement_shared_egress_busy")
        identity = _identity(grant)
        key = _key(identity)
        marker, attempt = uuid.uuid4(), uuid.uuid4()
        details: dict[str, object] = {"request": identity, "scope_id": str(grant.authorization_id)}
        reserved = False
        reserved_at = now
        unsent = False
        packet: tuple[bytes, dt.datetime] | None = None

        def ready() -> None:
            current = scope()
            _check_halt()
            if current != grant:
                raise IncomeStatementError("income_statement_scope_changed")
            _window(grant, clock())

        def recheck() -> None:
            # The committed marker already consumes the budget. Recheck only eligibility.
            with engine.connect() as conn:
                _bound(conn, grant, code, clock())
            ready()

        def reserve() -> bool:
            nonlocal reserved, reserved_at
            ready()
            moment = clock()
            with engine.begin() as conn:
                _bound(conn, grant, code, moment)
                # The ledger row is committed before the wire, under the same lease.
                _budget(grant, _attempts(conn, grant))
                conn.execute(
                    insert(ingest_request_log).values(
                        id=attempt,
                        requested_at=moment,
                        requester=KIND,
                        licence_id=grant.licence_id,
                        priority="P1",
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
                        body=details | {"requested_at": moment.isoformat()},
                        fetched_at=moment,
                        pinned=True,
                    )
                )
            reserved = True
            reserved_at = moment
            details["requested_at"] = moment.isoformat()
            return True

        denied: IncomeStatementError | None = None

        def allowed() -> bool:
            # A false verdict triggers the shared limiter's pre-wire charge reversal.
            nonlocal denied
            try:
                return reserve()
            except IncomeStatementError as exc:
                denied = exc
            except Exception:  # noqa: BLE001 - no HTTP while authority or reservation is uncertain
                denied = IncomeStatementError("income_statement_reservation_unavailable")
            return False

        def received(raw: bytes) -> None:
            nonlocal packet
            packet = raw, clock()

        def activity(phase: str, data: dict[str, object]) -> None:
            nonlocal unsent
            if phase == "pre_send":
                unsent = True

        ready()
        try:
            secret = daily_lists.credential(engine, grant.licence_id)
        except Exception:  # noqa: BLE001 - suppress vault and database diagnostics
            raise IncomeStatementError("income_statement_credential_unavailable") from None
        if not secret:
            raise IncomeStatementError("income_statement_credential_unavailable")
        try:
            reply = egress.mairui_get(
                lease=lease,
                core=core,
                engine=engine,
                licence_id=grant.licence_id,
                user_id=grant.user_id,
                path=ENDPOINT.format(code=code),
                secret=secret,
                priority=Priority.P1,
                clock=clock,
                stop=daily_lists.STOP,
                halt=daily_lists.HALT,
                preflight=ready,
                wire_allowed=allowed,
                wire_recheck=recheck,
                wire_deadline=grant.expires_at,
                on_raw_response=received,
                on_transport=activity,
                persist_network_backoff=True,
            )
        except IncomeStatementError:
            raise
        except egress.EgressDenied as exc:
            if denied is not None and exc.code == "wire_authorization_denied":
                raise denied from None
            raise
        except Exception:  # noqa: BLE001 - keep vault, DB, and upstream text off operator output
            if reserved and not unsent:
                # The request left and its result is unknown: the attempt stays as it is.
                raise IncomeStatementError("income_statement_result_unknown") from None
            raise IncomeStatementError("income_statement_not_sent") from None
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
            raise IncomeStatementError("income_statement_not_sent")
        # Keep source-shaped raw bytes for audit even if the response failed. Unstructured
        # upstream errors and reflected credentials are never kept.
        arrived = clock()
        body = b""
        digest: str | None = None
        usable = False
        if packet is not None and isinstance(reply.body, list) and not _reflects(
            secret, packet[0], reply.body
        ):
            body, arrived = packet
            details["content_base64"] = base64.b64encode(body).decode("ascii")
            digest = hashlib.sha256(body).hexdigest()
            usable = reply.signal == Signal.OK and reply.status == 200
        recorded: Recorded = Recorded(None, None, 0, 0, 0)
        receipt_refused: str | None = None
        with engine.begin() as conn:
            if usable:
                try:
                    # One savepoint around the write: released here, or rolled back with it.
                    with conn.begin_nested():
                        recorded = record_income_receipt(
                            conn,
                            licence_id=grant.licence_id,
                            code=code,
                            body=body,
                            requested_at=reserved_at,
                            received_at=arrived,
                            ingested_at=clock(),
                        )
                except IncomeReceiptError as exc:
                    # The bytes are kept; the refusal is the receipt ledger's own fixed reason.
                    receipt_refused = str(exc)
            settled = "ok" if usable and receipt_refused is None else "failed"
            conn.execute(
                update(raw_payloads)
                .where(raw_payloads.c.id == marker)
                .values(status=settled, fetched_at=arrived, body=details, body_hash=digest)
            )
            conn.execute(
                update(ingest_request_log)
                .where(ingest_request_log.c.id == attempt)
                .values(
                    status="done" if settled == "ok" else "failed",
                    http_status=reply.status,
                    finished_at=clock(),
                )
            )
        if not usable or digest is None:
            raise IncomeStatementError("income_statement_response_unusable")
        if receipt_refused is not None:
            raise IncomeStatementError("income_statement_receipt_refused", receipt=receipt_refused)
        return Captured(
            code,
            recorded.batch_id,
            recorded.receipt_id,
            recorded.inserted,
            recorded.revised,
            recorded.unchanged,
            reserved_at,
            arrived,
            digest,
        )
