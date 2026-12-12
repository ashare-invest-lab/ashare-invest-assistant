"""Capture authorised financial disclosures through the shared egress and receipt ledger.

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

A batch authorisation names its securities as ``codes`` and is captured by
``capture_income_statements``: one durable attempt per security, none started inside an open
day's closing protection window, and that window is read again from the first check to the
exit's own last gate. The single-security entry stays what #657 wrote and takes only an
authorisation that names one ``code``.

Balance, cashflow and capital use independent authorisations and halts. Both of their
entry points enforce the closing protection window and its absolute read deadline.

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
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from sqlalchemy import Connection, Engine, delete, func, insert, select, update

from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import raw_payloads, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_bars, daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata import financial_report_receipts
from app.marketdata.daily_bars import _approved_owners
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.financial_report_receipts import (
    DatasetKind,
    IncomeReceiptError,
    Recorded,
    record_financial_receipt,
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
#: The batch shape names at most this many securities, each requested at most once.
MAX_CODES: Final = 50
#: An open day's closing protection window; a batch never starts a request inside it.
PROTECTED_START: Final = dt.time(17, 10)
PROTECTED_END: Final = dt.time(17, 45)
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
#: The identity every authorisation names; the security comes as ``code`` or as ``codes``.
_BASE_FIELDS: Final[frozenset[str]] = IDENTITY_FIELDS - {"code"}
#: Refusals about the whole authorisation or the shared gates; a batch stops at them.
_FATAL: Final[frozenset[str]] = frozenset(
    {
        "income_statement_scope_missing",
        "income_statement_scope_invalid",
        "income_statement_scope_changed",
        "income_statement_scope_not_yet_valid",
        "income_statement_scope_expired",
        "income_statement_endpoint_mismatch",
        "income_statement_balance_unproven",
        "income_statement_halted",
        "income_statement_protected_window",
        "uncertain_network_result",
        "income_statement_halt_persist_failed",
    }
)


class IncomeStatementError(ValueError):
    """Fixed operator-safe reason, with the few times or counts that show the decision."""

    def __init__(self, reason: str, **shown: object) -> None:
        self.reason = reason
        self.shown = shown
        super().__init__(reason)


class BatchStoppedError(IncomeStatementError):
    """A refusal about the authorisation or the shared gates stopped the batch.

    What the batch had already captured stays reported: the outcomes are carried here.
    """

    def __init__(self, reason: str, outcomes: tuple[Outcome, ...], **shown: object) -> None:
        self.outcomes = outcomes
        super().__init__(reason, **shown)


@dataclass(frozen=True)
class Scope:
    user_id: uuid.UUID
    licence_id: uuid.UUID
    authorization_id: uuid.UUID
    endpoint: str
    codes: tuple[str, ...]
    not_before: dt.datetime
    expires_at: dt.datetime
    max_calls: int
    #: The installed file named its securities as a batch of ``codes``, not as one ``code``.
    batch: bool
    dataset_kind: DatasetKind = "income"


def _endpoint(dataset_kind: DatasetKind) -> str:
    if dataset_kind == "income":
        return ENDPOINT
    return financial_report_receipts.endpoint_template_for(dataset_kind) + "/"


def _kind(dataset_kind: DatasetKind) -> str:
    return KIND if dataset_kind == "income" else f"mairui_financial_{dataset_kind}"


def _halt_path(dataset_kind: DatasetKind) -> Path:
    if dataset_kind == "income":
        return HALT
    return HALT.parent / f"mairui-financial-{dataset_kind}.HALTED"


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


@dataclass(frozen=True)
class Outcome:
    """What one requested security left behind; a refusal names its fixed reason."""

    code: str
    captured: Captured | None
    refused: str | None
    shown: tuple[tuple[str, object], ...] = ()


def _uuid(value: str) -> uuid.UUID:
    return uuid.UUID(value)


def authorization_path(dataset_kind: DatasetKind = "income") -> Path:
    """Default mounted receipt path for each financial dataset."""
    if dataset_kind == "income":
        return AUTHORIZATION
    return AUTHORIZATION.parent / f"mairui-financial-{dataset_kind}.json"


def scope(dataset_kind: DatasetKind = "income") -> Scope:
    """The installed authorisation. Nothing is read outside it; the balance is proven or named."""
    path = authorization_path(dataset_kind)
    if not daily_bars._receipt_permission_ok(path):
        raise IncomeStatementError("income_statement_scope_missing", missing=MISSING_ITEMS)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(8193)
        d = json.loads(raw)
        if len(raw) > 8192 or not isinstance(d, dict):
            raise ValueError
        if not _BASE_FIELDS <= set(d) <= _BASE_FIELDS | {"code", "codes", "max_calls"}:
            raise ValueError
        if ("code" in d) == ("codes" in d):
            # The security comes as one ``code`` or as a list of ``codes``, never both.
            raise ValueError
        if d["kind"] != _kind(dataset_kind) or not all(
            isinstance(d[field], str) for field in _BASE_FIELDS - {"kind"}
        ):
            raise ValueError
        if "code" in d:
            if not isinstance(d["code"], str):
                raise ValueError
            codes: tuple[str, ...] = (d["code"],)
        else:
            listed = d["codes"]
            if not isinstance(listed, list) or not all(isinstance(item, str) for item in listed):
                raise ValueError
            codes = tuple(listed)
        grant = Scope(
            _uuid(d["user_id"]),
            _uuid(d["licence_id"]),
            _uuid(d["authorization_id"]),
            d["endpoint"],
            codes,
            dt.datetime.fromisoformat(d["not_before"]),
            dt.datetime.fromisoformat(d["expires_at"]),
            0,
            "codes" in d,
            dataset_kind,
        )
        if (
            any(not CODE.fullmatch(code) for code in grant.codes)
            or len(set(grant.codes)) != len(grant.codes)
            or not 1 <= len(grant.codes) <= MAX_CODES
            or grant.not_before.tzinfo is None
            or grant.expires_at.tzinfo is None
            or grant.not_before >= grant.expires_at
        ):
            raise ValueError
    except (OSError, ValueError, TypeError, AttributeError):
        raise IncomeStatementError("income_statement_scope_invalid") from None
    if grant.endpoint != _endpoint(dataset_kind):
        raise IncomeStatementError("income_statement_endpoint_mismatch")
    balance = d.get("max_calls")
    if type(balance) is not int or balance < 0:
        raise IncomeStatementError("income_statement_balance_unproven")
    if "codes" in d and balance > len(grant.codes):
        # A batch never holds more calls than the securities it names.
        raise IncomeStatementError("income_statement_scope_invalid")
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


def _check_halt(dataset_kind: DatasetKind) -> None:
    # Retain #657's domain STOP/HALT check alongside the shared egress gate.
    for gate in (daily_lists.STOP, daily_lists.HALT, _halt_path(dataset_kind)):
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
    if code not in grant.codes:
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
    if grant.dataset_kind != "income":
        licence = user_data_licence_status.c
        confirmed = conn.scalar(
            select(licence.last_verified_at).where(
                licence.id == grant.licence_id, licence.user_id == grant.user_id,
            )
        )
        if confirmed is None or confirmed > now:
            raise IncomeStatementError("income_statement_licence_unconfirmed")


def _identity(grant: Scope, code: str) -> dict[str, str]:
    return {
        "source": "mairui",
        "dataset": DATASET,
        "endpoint": grant.endpoint,
        "owner": str(grant.user_id),
        "licence": str(grant.licence_id),
        "code": code,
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
            raw_payloads.c.endpoint == grant.endpoint,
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


def _attempts_for(conn: Connection, grant: Scope, code: str) -> int:
    """Attempts the pre-send ledger holds for this authorisation and this security."""
    used = conn.scalar(
        select(func.count())
        .select_from(raw_payloads)
        .where(
            raw_payloads.c.endpoint == grant.endpoint,
            raw_payloads.c.body["scope_id"].astext == str(grant.authorization_id),
            raw_payloads.c.body["request"]["code"].astext == code,
        )
    )
    return int(used or 0)


def _batch_budget(grant: Scope, used: int, used_code: int) -> None:
    """Each authorised security is requested once, and never beyond the proven balance."""
    if used_code or used >= grant.max_calls:
        raise IncomeStatementError(
            "income_statement_budget_exhausted", used=used, max_calls=grant.max_calls
        )


def _spent_for(grant: Scope, code: str) -> Callable[[Connection], None]:
    """This security's own budget, read from the durable ledger before anything is sent."""

    def spent(conn: Connection) -> None:
        _batch_budget(grant, _attempts(conn, grant), _attempts_for(conn, grant, code))

    return spent


def _requested(codes: Sequence[str], grant: Scope) -> tuple[str, ...]:
    """What this run asks for: authorised securities, well formed, and each asked once."""
    requested = tuple(codes)
    if not 1 <= len(requested) <= MAX_CODES:
        raise IncomeStatementError("income_statement_codes_invalid", count=len(requested))
    if len(set(requested)) != len(requested):
        raise IncomeStatementError("income_statement_codes_duplicated")
    for code in requested:
        if not CODE.fullmatch(code):
            raise IncomeStatementError("income_statement_code_invalid")
        if code not in grant.codes:
            raise IncomeStatementError("income_statement_security_mismatch")
    return requested


def _refuse_protected_window(conn: Connection, now: dt.datetime) -> None:
    """An open day's closing protection window: no batch request starts inside it."""
    local = now.astimezone(BEIJING)
    if not PROTECTED_START <= local.time() < PROTECTED_END:
        return
    if not conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == local.date())
    ):
        return
    raise IncomeStatementError(
        "income_statement_protected_window",
        now=now.isoformat(),
        window=f"{PROTECTED_START.isoformat()}-{PROTECTED_END.isoformat()}",
    )


def _protected_deadline(conn: Connection, now: dt.datetime) -> dt.datetime | None:
    """The instant an open day's closing protection window opens, when it is still ahead.

    A protected capture hands this instant to the shared exit as its wire deadline, so the exit
    itself refuses a request whose bytes would leave inside the window.
    """
    local = now.astimezone(BEIJING)
    opening = dt.datetime.combine(local.date(), PROTECTED_START, BEIJING)
    if local >= opening:
        return None
    if not conn.scalar(
        select(trading_calendar.c.is_open).where(trading_calendar.c.date == local.date())
    ):
        return None
    return opening


def _reflects(secret: str, raw: bytes, body: object) -> bool:
    return secret.encode() in raw or secret in json.dumps(body, default=str, ensure_ascii=False)


def _capture(
    engine: Engine, core: IngestCore, grant: Scope, code: str,
    clock: Callable[[], dt.datetime], *, spent: Callable[[Connection], None],
    protected: bool = False,
) -> Captured:
    """#657's income statement request and the shared exit, with a durable attempt and receipt.

    A protected capture reads the open day's closing protection window from its first check to
    the exit's own last gate: before the reservation, again once the ledger rows exist, and as
    the wire deadline the exit itself enforces.
    """
    now = clock()
    _window(grant, now)
    _check_halt(grant.dataset_kind)
    new_dataset = grant.dataset_kind != "income"
    if new_dataset:
        egress.check_operator_pause()
    with engine.connect() as conn:
        if new_dataset:
            _refuse_protected_window(conn, now)
        # Said before any lease, pacing or admission: an authorisation never sends twice.
        spent(conn)
        _bound(conn, grant, code, now)
    with egress.single_egress(engine) as lease:
        if lease is None:
            raise IncomeStatementError("income_statement_shared_egress_busy")
        identity = _identity(grant, code)
        key = _key(identity)
        marker, attempt = uuid.uuid4(), uuid.uuid4()
        details: dict[str, object] = {"request": identity, "scope_id": str(grant.authorization_id)}
        reserved = False
        reserved_at = now
        unsent = False
        uncertain = False
        packet: tuple[bytes, dt.datetime] | None = None

        def ready() -> None:
            moment = clock()
            _check_halt(grant.dataset_kind)
            if new_dataset:
                egress.check_operator_pause()
            installed = scope(grant.dataset_kind) if new_dataset else scope()
            if installed != grant:
                raise IncomeStatementError("income_statement_scope_changed")
            _window(grant, moment)
            if protected:
                # The clock may have entered the closing window while the checks above ran.
                with engine.connect() as conn:
                    _refuse_protected_window(conn, clock())

        def reserve() -> bool:
            nonlocal reserved, reserved_at
            ready()
            moment = clock()
            with engine.begin() as conn:
                _bound(conn, grant, code, moment)
                # The ledger row is committed before the wire, under the same lease.
                spent(conn)
                conn.execute(
                    insert(ingest_request_log).values(
                        id=attempt,
                        requested_at=moment,
                        requester=_kind(grant.dataset_kind),
                        licence_id=grant.licence_id,
                        priority="P1",
                        dataset=DATASET,
                        endpoint_key=(
                            f"mairui.financial_report.{grant.dataset_kind}" if new_dataset else KEY
                        ),
                        symbols_count=1,
                        dedup_key=key,
                        status="queued",
                    )
                )
                conn.execute(
                    insert(raw_payloads).values(
                        id=marker,
                        endpoint=grant.endpoint,
                        params_hash=key,
                        request_id=attempt,
                        status="attempted",
                        body=details | {"requested_at": moment.isoformat()},
                        fetched_at=moment,
                        pinned=True,
                    )
                )
                if protected:
                    # Read again once the rows exist: a crossing rolls this reservation back.
                    _refuse_protected_window(conn, clock())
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
            nonlocal unsent, uncertain
            if phase == "pre_send":
                unsent = True
            if phase == "error" and data.get("token") == "uncertain_network_result":
                uncertain = True

        ready()
        deadline: dt.datetime | None = None
        if protected:
            with engine.connect() as conn:
                moment = clock()
                if new_dataset:
                    _refuse_protected_window(conn, moment)
                deadline = _protected_deadline(conn, moment)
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
                path=grant.endpoint.format(code=code),
                secret=secret,
                priority=Priority.P1,
                clock=clock,
                stop=daily_lists.STOP,
                halt=daily_lists.HALT,
                preflight=ready,
                wire_allowed=allowed,
                wire_deadline=deadline,
                read_deadline=(
                    deadline - dt.timedelta(seconds=10) if new_dataset and deadline else None
                ),
                on_raw_response=received,
                on_transport=activity,
                persist_network_backoff=True,
            )
        except egress.EgressDenied as exc:
            if denied is not None and exc.code == "wire_authorization_denied":
                raise denied from None
            if protected and exc.code == "wire_authorization_denied":
                # The exit's own last gate: the window opened after this capture's last look.
                with engine.connect() as conn:
                    _refuse_protected_window(conn, clock())
            raise
        except Exception as exc:  # noqa: BLE001 - keep upstream text off operator output
            if (
                new_dataset and reserved and not unsent
                and (
                    uncertain or (
                        isinstance(exc, egress.WireNetworkError)
                        and str(exc) == "uncertain_network_result"
                    )
                )
            ):
                if not daily_bars.persist_halt(
                    _halt_path(grant.dataset_kind), b"uncertain_network_result"
                ):
                    raise IncomeStatementError("income_statement_halt_persist_failed") from None
                raise IncomeStatementError("uncertain_network_result") from None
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
                        recorded = record_financial_receipt(
                            conn,
                            dataset_kind=grant.dataset_kind,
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


def capture_income_statement(
    engine: Engine,
    core: IngestCore,
    code: str,
    clock: Callable[[], dt.datetime],
    *,
    dataset_kind: DatasetKind = "income",
) -> Captured:
    """One authorised security, exactly as #657 wrote it: one request, one attempt.

    This is the entry an authorisation that names one ``code`` has always had. An
    authorisation that names a batch of ``codes`` is captured by
    :func:`capture_income_statements`, which carries the closing protection window; asking for
    it here sends nothing.
    """
    grant = scope() if dataset_kind == "income" else scope(dataset_kind)
    if grant.batch:
        raise IncomeStatementError(
            "income_statement_batch_shape_single_entry", codes=len(grant.codes)
        )
    if not CODE.fullmatch(code):
        raise IncomeStatementError("income_statement_code_invalid")
    return _capture(
        engine, core, grant, code, clock,
        spent=lambda conn: _budget(grant, _attempts(conn, grant)),
        protected=dataset_kind != "income",
    )


def capture_income_statements(
    engine: Engine,
    core: IngestCore,
    codes: Sequence[str],
    clock: Callable[[], dt.datetime],
    *,
    dataset_kind: DatasetKind = "income",
) -> tuple[Outcome, ...]:
    """Each authorised security once, outside an open day's closing protection window.

    Every security reserves its own durable attempt under the shared exit before its request,
    so a re-run spends nothing twice. A refusal that concerns this security alone is reported
    for it and the batch goes on; a refusal about the authorisation or the shared gates stops it
    as :class:`BatchStoppedError`, which still carries what was captured before the stop.
    """
    grant = scope() if dataset_kind == "income" else scope(dataset_kind)
    requested = _requested(codes, grant)
    _window(grant, clock())
    _check_halt(grant.dataset_kind)
    with engine.connect() as conn:
        _refuse_protected_window(conn, clock())
    outcomes: list[Outcome] = []
    for code in requested:
        try:
            with engine.connect() as conn:
                _refuse_protected_window(conn, clock())
            captured = _capture(
                engine, core, grant, code, clock, spent=_spent_for(grant, code), protected=True
            )
        except IncomeStatementError as exc:
            if exc.reason in _FATAL:
                raise BatchStoppedError(exc.reason, tuple(outcomes), **exc.shown) from None
            outcomes.append(Outcome(code, None, exc.reason, tuple(exc.shown.items())))
        except egress.EgressDenied as exc:
            outcomes.append(Outcome(code, None, exc.code))
        else:
            outcomes.append(Outcome(code, captured, None))
    return tuple(outcomes)
