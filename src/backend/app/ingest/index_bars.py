"""M4: collect a bounded index directory and day-bar window through shared egress.

The caller supplies the authorised earliest date and scheduling cadence. This
module has no worker, CLI, or automatic retry.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Literal

from sqlalchemy import Connection, Engine, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.bj_offline_volume import _trade_date
from app.db.tables.market import (
    index_daily_bar_versions,
    raw_payloads,
    securities,
    trading_calendar,
)
from app.db.tables.ops import ingest_request_log
from app.ingest import daily_lists, egress
from app.ingest.core import IngestCore
from app.ingest.daily_bars import history_query
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import DailyBar, upsert_index_daily_bars
from app.marketdata.index_bars import BEIJING, DATASET, ENDPOINT_KEY, SOURCE, final_at

BENCHMARK = "000300.SH"
_BENCHMARK_NAMES = frozenset({"沪深300", "沪深300指数"})

LIST_PATH = "/hsindex/list/"
HISTORY_PATH = "/hsindex/history/{code}/d/"
APPROVED = (BENCHMARK, "000001.SH", "399001.SZ", "000905.SH", "000852.SH", "399006.SZ", "000688.SH")
UNVERIFIED_BJ = "899050.BJ"
_DEFERRED = frozenset({
    "higher_priority_pending", "shared_pause", "shared_rate_limited", "shared_limiter_unavailable",
})
_CODE = re.compile(r"[0-9]{6}\.(SH|SZ)")
# Store only documented response fields and recognised identity fields, excluding
# free-form upstream errors and credentials. Decimal text preserves exact values.
_HISTORY_FIELDS = ("o", "h", "l", "c", "v", "a", "pc")
_IDENTITIES = ("dm", "code")
ReceiptBody = list[dict[str, str | None]]
Sender = Callable[..., tuple[int, object]]


def request_key(licence: uuid.UUID, cycle: str, path: str, query: str) -> str:
    return hashlib.sha256(f"{licence}:{cycle}:{path}:{query}".encode()).hexdigest()


def _body_hash(body: ReceiptBody) -> str:
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _number(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal, float)):
        raise ValueError("index_number_invalid")
    number = Decimal(str(value))
    if not number.is_finite() or abs(number) >= Decimal("1e16"):
        raise ValueError("index_number_out_of_bounds")
    return number


class _DirectoryRejectedError(ValueError):
    """A fixed local classification safe to keep without an upstream message."""


def _directory(body: object, secret: str, codes: tuple[str, ...]) -> ReceiptBody:
    if not isinstance(body, list):
        raise ValueError("index_directory_invalid")
    if not body:
        raise _DirectoryRejectedError("index_directory_empty")
    wanted = set(codes)
    rows: dict[str, dict[str, str | None]] = {}
    seen: set[str] = set()
    for item in body:
        if not isinstance(item, dict):
            continue
        code, exchange, name = (item.get(key) for key in ("dm", "jys", "mc"))
        if not isinstance(code, str):
            continue
        if not _CODE.fullmatch(code):
            if code.strip().upper() in wanted:
                raise _DirectoryRejectedError("index_directory_entry_invalid")
            continue
        market = code[-2:]
        valid = (
            exchange in (market, market.lower())
            and isinstance(name, str)
            and 1 <= len(name) <= 120
            and (code != BENCHMARK or name in _BENCHMARK_NAMES)
            and any(ch.isalnum() for ch in name)
            and all(ch.isalnum() or ch in " -_/．·（）()" for ch in name)
            and not any(secret in field for field in (code, exchange, name))
        )
        if code in seen or not valid:
            if code in wanted:
                raise _DirectoryRejectedError("index_directory_entry_invalid")
            # An ambiguous unrelated identity must not be recorded or used later.
            rows.pop(code, None)
        else:
            rows[code] = {"dm": code, "jys": market, "mc": name}
        seen.add(code)
    if wanted.isdisjoint(rows):
        raise _DirectoryRejectedError("index_directory_target_missing")
    return list(rows.values())


def _history(code: str, body: object, secret: str) -> ReceiptBody:
    if not isinstance(body, list):
        raise ValueError("index_history_invalid")
    rows: ReceiptBody = []
    seen: set[dt.date] = set()
    for item in body:
        if not isinstance(item, dict):
            raise ValueError("index_history_invalid")
        day = _trade_date(item.get("t"))
        if day in seen:
            raise ValueError("index_history_duplicate_session")
        seen.add(day)
        fields: dict[str, str | None] = {"t": str(item["t"])}
        for key in _IDENTITIES:
            if key not in item:
                continue
            identity = str(item[key])
            if identity not in {code, code[:6], code.replace(".", "")}:
                raise ValueError("index_history_identity_mismatch")
            fields[key] = identity
        for key in _HISTORY_FIELDS:
            if key not in item or item[key] is None:
                continue
            number = _number(item[key])
            fields[key] = str(number)
        if any(secret in value for value in fields.values() if value is not None):
            raise ValueError("index_response_contains_credential")
        rows.append(fields)
    return rows


def _bars(code: str, rows: ReceiptBody, open_days: set[dt.date]) -> list[DailyBar]:
    result: list[DailyBar] = []
    for item in rows:
        day = _trade_date(item["t"])
        if day not in open_days:
            continue
        open_, high, low, close = (_number(item.get(key)) for key in ("o", "h", "l", "c"))
        if not 0 < low <= min(open_, close) <= max(open_, close) <= high:
            raise ValueError("index_history_invalid_ohlc")
        # The source's share/currency scale for index turnover is unverified.
        result.append(DailyBar(code, day, "none", open_, high, low, close, None, None, None, False))
    return result


@dataclass(frozen=True)
class IndexWindow:
    start: dt.date
    end: dt.date
    kind: Literal["history", "daily", "weekly"]


def plan_window(
    engine: Engine,
    *,
    authorised_start: dt.date,
    through: dt.date,
    kind: Literal["history", "daily", "weekly"],
) -> IndexWindow | None:
    """Daily: one session. Weekly: the latest 20 authorised sessions."""
    if kind not in {"history", "daily", "weekly"} or authorised_start > through:
        raise ValueError("index_window_invalid")
    with engine.connect() as conn:
        calendar = trading_calendar.c
        if not conn.scalar(select(calendar.is_open).where(calendar.date == through)):
            return None
        if kind != "weekly":
            start = authorised_start if kind == "history" else through
            return IndexWindow(start, through, kind)
        days = list(conn.scalars(
            select(calendar.date).where(
                calendar.is_open.is_(True),
                calendar.date.between(authorised_start, through),
            ).order_by(calendar.date.desc()).limit(20)
        ))
        return IndexWindow(days[-1], through, kind)


@dataclass(frozen=True)
class IndexBatch:
    wire_calls: int
    projected: int
    revisions: int
    issues: tuple[str, ...]
    deferred_reason: str | None = None
    retry_at: dt.datetime | None = None


@dataclass(frozen=True)
class _Receipt:
    id: uuid.UUID
    at: dt.datetime
    body: ReceiptBody


class _BatchStoppedError(RuntimeError):
    pass


class IndexCollector:
    """Runs only when an authorised caller supplies the shared ingest context."""

    def __init__(
        self,
        engine: Engine,
        *,
        core: IngestCore,
        owner: uuid.UUID,
        licence_id: uuid.UUID,
        secret: str,
        clock: Callable[[], dt.datetime],
        stop: Path,
        halt: Path,
        sender: Sender | None = None,
        allow_reservation: Callable[[Connection, dt.datetime, str], bool] | None = None,
        wire_allowed: Callable[[], bool] | None = None,
        wire_deadline: dt.datetime | None = None,
        read_deadline: dt.datetime | None = None,
        benchmark_close_ready: Callable[[Connection, dt.datetime], bool] | None = None,
        requester: str = "ingest",
    ) -> None:
        if not secret:
            raise ValueError("index_credential_unavailable")
        if (wire_deadline is not None and wire_deadline.tzinfo is None) or (
            read_deadline is not None and read_deadline.tzinfo is None
        ):
            raise ValueError("index_deadline_must_be_aware")
        self.engine = engine
        self.core = core
        self.owner = owner
        self.licence_id = licence_id
        self.secret = secret
        self.clock = clock
        self.stop = stop
        self.halt = halt
        self.sender = sender
        self.allow_reservation = allow_reservation
        self.wire_allowed = wire_allowed
        self.wire_deadline = wire_deadline
        self.read_deadline = read_deadline
        self.benchmark_close_ready = benchmark_close_ready
        self.requester = requester

    def collect(
        self,
        window: IndexWindow,
        *,
        authorised_start: dt.date,
        codes: tuple[str, ...] = APPROVED,
        reuse_directory: bool = False,
    ) -> IndexBatch:
        if UNVERIFIED_BJ in codes:
            raise ValueError("bj_index_endpoint_unverified")
        # Explicit alternative identities exist solely for injected fictional fixtures.
        allowed = set(APPROVED if self.sender is None else codes)
        if (
            not codes
            or len(codes) > len(APPROVED)
            or len(codes) != len(set(codes))
            or any(code not in allowed or not _CODE.fullmatch(code) for code in codes)
        ):
            raise ValueError("index_selection_not_authorised")
        now = self.clock()
        if now.tzinfo is None:
            raise ValueError("index_clock_must_be_aware")
        today = now.astimezone(BEIJING).date()
        if (
            not authorised_start <= window.start <= window.end
            or window.end > today
            or window.kind not in {"history", "daily", "weekly"}
            or (window.kind == "daily" and window.start != window.end)
        ):
            raise ValueError("index_window_invalid")
        issues = ["bj_index_endpoint_unverified"]
        if now < final_at(window.end):
            return IndexBatch(0, 0, 0, (*issues, "index_daily_bar_not_yet_final"))
        with self.engine.connect() as conn:
            calendar = trading_calendar.c
            sessions = set(conn.scalars(
                select(calendar.date).where(
                    calendar.is_open.is_(True), calendar.date.between(window.start, window.end)
                )
            ))
        wire_calls = projected = revisions = 0
        if window.end not in sessions:
            return IndexBatch(0, 0, 0, (*issues, "index_calendar_uncovered_or_closed"))

        if window.kind == "weekly" and len(sessions) > 20:
            raise ValueError("index_weekly_window_exceeds_20_sessions")

        def count_send() -> None:
            nonlocal wire_calls
            wire_calls += 1

        priority = Priority.P1 if window.kind == "daily" and window.end == today else Priority.P2
        try:
            catalog = self._directory_receipt(now, codes) if reuse_directory else None
            if catalog is None:
                catalog = self._get(today, count_send, priority=priority, directory_codes=codes)
            if catalog is None:
                raise _BatchStoppedError("index_directory_receipt_unavailable")
            names = {row["dm"]: row for row in catalog.body}
            with self.engine.begin() as conn:
                for code in codes:
                    row = names.get(code)
                    if row is not None:
                        conn.execute(pg_insert(securities).values(
                            code=code, type="index", name=row["mc"], exchange=row["jys"],
                            master_source=SOURCE, master_as_of=catalog.at,
                        ).on_conflict_do_nothing(index_elements=[securities.c.code]))
                found = set(conn.scalars(select(securities.c.code).where(
                    securities.c.code.in_(codes), securities.c.type == "index"
                )))
            if any(code not in names or code not in found for code in codes):
                issues.append("index_directory_coverage_incomplete")
            for code in codes:
                if code not in names or code not in found:
                    continue
                self._observe_projection(code)
                packet = self._get(
                    today, count_send, code=code, query=history_query(window.start, window.end),
                    one_off=window.kind == "history",
                    priority=priority,
                )
                if packet is None:
                    continue
                try:
                    bars = _bars(code, packet.body, sessions)
                except (ValueError, ArithmeticError) as exc:
                    raise _BatchStoppedError("index_history_invalid_ohlc") from exc
                if not bars:
                    issues.append("index_history_no_valid_sessions")
                with self.engine.begin() as conn:
                    status = conn.scalar(
                        select(raw_payloads.c.status)
                        .where(raw_payloads.c.id == packet.id)
                        .with_for_update()
                    )
                    new_revisions = new_projected = 0
                    if status != "projected":
                        new_revisions, new_projected = upsert_index_daily_bars(
                            conn, bars, code=code, licence_id=self.licence_id,
                            receipt_id=packet.id, seen_at=packet.at,
                        )
                        conn.execute(update(raw_payloads).where(
                            raw_payloads.c.id == packet.id
                        ).values(status="projected"))
                if new_revisions or status == "projected":
                    self._observe_projection(code, packet.id)
                projected += new_projected
                revisions += new_revisions
        except egress.EgressDenied as exc:
            if exc.code in _DEFERRED:
                return IndexBatch(
                    wire_calls, projected, revisions, tuple(dict.fromkeys(issues)),
                    deferred_reason=exc.code, retry_at=exc.until,
                )
            issues.append(exc.code)
        except _BatchStoppedError as exc:
            issues.append(str(exc))
        return IndexBatch(wire_calls, projected, revisions, tuple(dict.fromkeys(issues)))

    def _observe_projection(self, code: str, receipt_id: uuid.UUID | None = None) -> None:
        """Record only projections visible in a separate, later database transaction."""
        raw = raw_payloads.c
        version = index_daily_bar_versions.c
        matching_version = select(version.raw_payload_id).where(
            version.code == code,
            version.licence_id == self.licence_id,
            version.raw_payload_id == raw.id,
            version.seen_at == raw.fetched_at,
        ).exists()
        receipt = update(raw_payloads).where(
            raw.endpoint == HISTORY_PATH,
            raw.status == "projected",
            raw.index_projected_at.is_(None),
            raw.fetched_at <= func.clock_timestamp(),
            matching_version,
        )
        if receipt_id is not None:
            receipt = receipt.where(raw.id == receipt_id)
        # The scoped pass on entry also recovers legacy or interrupted projections
        # from their committed receipts without another upstream request.
        with self.engine.begin() as conn:
            conn.execute(receipt.values(index_projected_at=func.clock_timestamp()))

    def _directory_receipt(self, now: dt.datetime, codes: tuple[str, ...]) -> _Receipt | None:
        """Reuse a verified directory, including older receipts from the same licence."""
        r, log = raw_payloads.c, ingest_request_log.c
        with self.engine.connect() as conn:
            link = (r.request_id == log.id) & (r.params_hash == log.dedup_key)
            found = conn.execute(select(r.id, r.fetched_at, r.body, r.body_hash).select_from(
                raw_payloads.join(ingest_request_log, link)
            ).where(
                r.endpoint == LIST_PATH, r.status == "ok", r.fetched_at <= now,
                log.licence_id == self.licence_id, log.endpoint_key == "index_bars.list",
                log.dataset == "index_directory", log.status == "done", log.http_status == 200,
                log.finished_at == r.fetched_at,
            ).order_by(r.fetched_at.desc(), r.id.desc()).limit(1)).one_or_none()
        if found is None:
            return None
        if found.body is None or found.body_hash != _body_hash(found.body):
            raise _BatchStoppedError("index_receipt_hash_conflict")
        try:
            verified = _directory(found.body, self.secret, codes)
        except ValueError:
            return None
        if not set(codes).issubset(item["dm"] for item in verified):
            return None
        return _Receipt(found.id, found.fetched_at, verified)

    def _get(
        self,
        today: dt.date,
        count_send: Callable[[], None],
        *,
        code: str | None = None,
        directory_codes: tuple[str, ...] = (),
        query: str = "",
        one_off: bool = False,
        priority: Priority = Priority.P1,
    ) -> _Receipt | None:
        # This lookup is inside the same cross-process lease that gates the wire.
        # Persist before send so a response/DB failure cannot trigger a second attempt.
        endpoint = LIST_PATH if code is None else HISTORY_PATH
        path = endpoint if code is None else endpoint.format(code=code)
        cycle = "initial" if one_off else today.isoformat()
        params = request_key(self.licence_id, cycle, path, query)
        raw = raw_payloads.c
        with egress.single_egress(self.engine) as lease:
            if lease is None:
                raise _BatchStoppedError("index_shared_egress_busy")
            with self.engine.connect() as conn:
                existing = conn.execute(
                    select(raw.id, raw.fetched_at, raw.status, raw.body, raw.body_hash)
                    .where(raw.endpoint == endpoint, raw.params_hash == params)
                ).one_or_none()
            if existing is not None:
                if existing.status == "projected":
                    return None
                if existing.status != "ok":
                    raise _BatchStoppedError("index_previous_attempt_unresolved")
                if existing.body is None or existing.body_hash != _body_hash(existing.body):
                    raise _BatchStoppedError("index_receipt_hash_conflict")
                body = existing.body
                if code is None:
                    try:
                        body = _directory(body, self.secret, directory_codes)
                    except ValueError as exc:
                        raise _BatchStoppedError("index_previous_attempt_unresolved") from exc
                return _Receipt(existing.id, existing.fetched_at, body)

            receipt_id = uuid.uuid4()
            request_id = uuid.uuid4()
            reserved = False

            def reserve() -> None:
                nonlocal reserved
                at = self.clock()
                if at.tzinfo is None or at.astimezone(BEIJING).date() != today:
                    raise _BatchStoppedError("index_capture_day_changed")
                with self.engine.begin() as conn:
                    key = ENDPOINT_KEY if code is not None else "index_bars.list"
                    if self.allow_reservation and not self.allow_reservation(conn, at, key):
                        raise _BatchStoppedError("index_reservation_denied")
                    conn.execute(insert(raw_payloads).values(
                        id=receipt_id, endpoint=endpoint, params_hash=params,
                        fetched_at=at, status="attempted", pinned=one_off, request_id=request_id,
                    ))
                    conn.execute(insert(ingest_request_log).values(
                        id=request_id, requester=self.requester, priority=priority.name,
                        dataset=DATASET if code is not None else "index_directory",
                        endpoint_key=key,
                        symbols_count=1, dedup_key=params, status="queued",
                        licence_id=self.licence_id, requested_at=at,
                    ))
                reserved = True

            operation = partial(
                egress.mairui_get,
                lease=lease, core=self.core, engine=self.engine,
                licence_id=self.licence_id, user_id=self.owner, path=path,
                secret=self.secret, priority=priority, clock=self.clock,
                stop=self.stop, halt=self.halt, query=query, decimal=True,
                before_send=reserve, persist_network_backoff=True,
                wire_allowed=self.wire_allowed,
                wire_deadline=self.wire_deadline,
                read_deadline=self.read_deadline,
                benchmark_close_ready=self.benchmark_close_ready,
            )
            try:
                response = (
                    operation() if self.sender is None
                    else daily_lists.daily_bars_seam(operation, sender=self.sender)
                )
            except egress.EgressDenied as exc:
                if reserved and (exc.code in _DEFERRED or exc.code == "wire_authorization_denied"):
                    # The exit confirmed it never reached the wire. Release only
                    # this call's provisional marker so the window remains retryable.
                    with self.engine.begin() as conn:
                        removed = conn.execute(delete(raw_payloads).where(
                            raw.id == receipt_id, raw.status == "attempted",
                        )).rowcount
                        if removed != 1:
                            raise _BatchStoppedError(
                                "index_unsent_reservation_not_released",
                            ) from exc
                        conn.execute(update(ingest_request_log).where(
                            ingest_request_log.c.id == request_id
                        ).values(status="dropped", finished_at=self.clock()))
                    reserved = False
                raise
            except daily_lists.DailyHaltError as exc:
                raise _BatchStoppedError(str(exc)) from exc
            finally:
                if reserved:
                    count_send()
            at = self.clock()
            if response.signal != Signal.OK:
                self._finish(receipt_id, request_id, at, response.signal.value, response.status)
                raise _BatchStoppedError("index_upstream_" + response.signal.value)
            try:
                body = (
                    _directory(response.body, self.secret, directory_codes) if code is None
                    else _history(code, response.body, self.secret)
                )
            except _DirectoryRejectedError as exc:
                self._finish(receipt_id, request_id, at, str(exc), response.status)
                raise _BatchStoppedError(str(exc)) from exc
            except (ValueError, ArithmeticError) as exc:
                self._finish(receipt_id, request_id, at, "invalid_payload", response.status)
                raise _BatchStoppedError("index_invalid_payload") from exc
            self._finish(receipt_id, request_id, at, "ok", response.status, body)
            return _Receipt(receipt_id, at, body)

    def _finish(
        self, receipt_id: uuid.UUID, request_id: uuid.UUID, at: dt.datetime,
        status: str, http_status: int, body: ReceiptBody | None = None,
    ) -> None:
        digest = None if body is None else _body_hash(body)
        with self.engine.begin() as conn:
            conn.execute(update(raw_payloads).where(raw_payloads.c.id == receipt_id).values(
                fetched_at=at, status=status, body=body, body_hash=digest,
            ))
            conn.execute(update(ingest_request_log).where(
                ingest_request_log.c.id == request_id
            ).values(
                status="done" if status == "ok" else "failed",
                http_status=http_status, finished_at=at,
            ))
