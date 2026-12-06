"""One page of personal M2 or M7 material under the existing rate-only grant and P2 exit."""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Connection, Engine, Text, cast, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB

from app.db.tables.licences import user_data_licence_status
from app.db.tables.market import daily_bars, raw_payloads, securities
from app.db.tables.ops import ingest_request_log as calls
from app.ingest import daily_bars as fetcher
from app.ingest import daily_lists, egress
from app.ingest.adjusted_events import record_jnfh_events
from app.ingest.adjusted_jnfh_package import (
    JNFH,
    encode_json,
    jnfh_params_hash,
    latest_verified_jnfh_package,
    parse_jnfh_package,
    sha256_hex,
)
from app.ingest.core import IngestCore
from app.ingest.daily_bars_bj import BjRefusedError, open_days
from app.ingest.daily_bars_multiday import MAX_PAGE_DAYS
from app.ingest.minute_bars_history import _sensitive_echo
from app.ingest.mode import verification_is_offline
from app.ingest.rate_grant import Grant, read_rate_grant
from app.ingest.sector_close import _owner_allowed
from app.ingest.state import Priority
from app.ingest.upstream import Signal
from app.marketdata.daily_bars import daily_universe, upsert_mairui_hfq_bar
from app.marketdata.daily_finality import BEIJING, final_daily_bar_clause, is_final_daily_bar

HFQ = "/hsstock/history/{code}/d/b/"
REQUESTER = "personal.adjusted.history"
SCOPE = f"{HFQ},{JNFH}"
RECEIPT = Path("/run/aia/receipts/personal-adjusted-history.json")


class RefusedError(ValueError):
    """Fixed diagnostics only."""


@dataclass(frozen=True)
class Page:
    code: str
    endpoint: str
    days: tuple[dt.date, ...]

    @property
    def path(self) -> str:
        return self.endpoint.format(code=self.code if self.days else self.code[:6])

    @property
    def query(self) -> str:
        return fetcher.history_query(self.days[0], self.days[-1]) if self.days else ""

    def key(self, grant: Grant) -> str:
        if self.endpoint == JNFH:
            return jnfh_params_hash(grant.licence, self.code)
        return sha256_hex(f"{grant.licence}|{self.path}|{self.query}")


def _grant(now: dt.datetime) -> Grant:
    if verification_is_offline():
        raise RefusedError("offline")
    grant = read_rate_grant(now, receipt=RECEIPT, requester=REQUESTER, endpoint=SCOPE)
    for gate in (daily_lists.STOP, daily_lists.HALT, fetcher.HALT, fetcher.ROUTINE_HALT):
        try:
            gate.lstat()
        except FileNotFoundError:
            continue
        raise RefusedError("halt_present")
    if grant is None or grant.expires_at is None:
        raise RefusedError("adjusted_scope_unavailable")
    return grant


def _page(
    conn: Connection, code: str, kind: str, start: dt.date | None, end: dt.date | None,
) -> Page:
    if not fetcher.SH_SZ_CODE.fullmatch(code):
        raise RefusedError("invalid_security")
    if kind == "jnfh" and start is None and end is None:
        return Page(code, JNFH, ())
    if kind != "hfq" or start is None or end is None or start > end:
        raise RefusedError("invalid_window")
    try:
        days = open_days(conn, start, end)
    except BjRefusedError:
        raise RefusedError("calendar_gap") from None
    if not days or (days[0], days[-1]) != (start, end) or len(days) > MAX_PAGE_DAYS:
        raise RefusedError("invalid_window")
    return Page(code, HFQ, days)


def _bound(conn: Connection, grant: Grant, page: Page, at: dt.datetime) -> None:
    today = at.astimezone(BEIJING).date()
    lic, sec = user_data_licence_status.c, securities.c
    if (
        _grant(at) != grant or not _owner_allowed(conn, grant, at)
        or conn.scalar(select(lic.tier).where(lic.id == grant.licence)) != "diamond"
        or page.code not in daily_universe(conn, grant.owner, today)
    ):
        raise RefusedError("adjusted_scope_changed")
    # M7 sends only six digits. Never choose between two possible stock identities.
    codes = (page.code[:6] + ".SH", page.code[:6] + ".SZ") if not page.days else (page.code,)
    match = conn.execute(
        select(sec.code, sec.exchange).where(sec.type == "stock", sec.code.in_(codes))
    ).all()
    if match != [(page.code, page.code[-2:])]:
        raise RefusedError("stock_identity_unconfirmed")
    b = daily_bars.c
    raw = select(b.trade_date).where(
        b.code == page.code, b.adj_type == "none", b.source == "mairui",
        b.source_licence_id == grant.licence, b.fetched_at <= at,
        final_daily_bar_clause(b.trade_date, b.fetched_at), b.is_suspended.is_(False), b.close > 0,
    )
    if page.days:
        if (
            not is_final_daily_bar(page.days[-1], at)
            or open_days(conn, page.days[0], page.days[-1]) != page.days
            or set(conn.scalars(raw.where(b.trade_date.in_(page.days)))) != set(page.days)
        ):
            raise RefusedError("final_raw_missing")
    elif conn.scalar(raw.limit(1)) is None:
        raise RefusedError("final_raw_missing")


def _available(conn: Connection, grant: Grant, page: Page, at: dt.datetime) -> None:
    _bound(conn, grant, page, at)
    start = dt.datetime.combine(at.astimezone(BEIJING).date(), dt.time(), BEIJING)
    r, c = raw_payloads.c, calls.c
    prior = select(r.id).where(r.endpoint == page.endpoint, r.params_hash == page.key(grant))
    if page.days:
        # A narrower overlapping request must not circumvent an unresolved page or
        # replace material already received by another request or another licence.
        b = daily_bars.c
        if conn.scalar(select(b.code).where(
            b.code == page.code, b.adj_type == "hfq", b.trade_date.in_(page.days),
        ).limit(1)) is not None:
            raise RefusedError("hfq_already_present")
        prior = select(r.id).where(r.endpoint == HFQ, or_(
            r.params_hash == page.key(grant),
            (r.body["licence"].astext == str(grant.licence))
            & (r.body["code"].astext == page.code)
            & (r.body["start"].astext <= page.days[-1].isoformat())
            & (r.body["end"].astext >= page.days[0].isoformat()),
        ))
    else:
        week = start - dt.timedelta(days=start.weekday())
        prior = prior.where(or_(r.status == "attempted", r.fetched_at >= week))
    if conn.scalar(prior.limit(1)) is not None:
        raise RefusedError("already_attempted")
    used = conn.scalar(select(func.count()).select_from(calls).where(
        c.requester == REQUESTER, c.licence_id == grant.licence, c.status != "dropped",
        c.requested_at >= start, c.requested_at < start + dt.timedelta(days=1),
    ))
    budget = fetcher.daily_bars_batch_budget(fetcher.DAILY_BARS_BACKFILL_BATCH_LIMIT, "backfill")
    if not budget.cap or used is None or used >= grant.cap:
        raise RefusedError("budget_exhausted")


def _project(
    conn: Connection, page: Page, grant: Grant, attempt: uuid.UUID, body: list[object],
    arrived: dt.datetime, now: dt.datetime,
) -> int:
    _bound(conn, grant, page, now)
    code, licence = page.code, grant.licence
    if page.days:
        parsed = fetcher.parse_history(code, page.days[0], page.days[-1], body)
        if (
            len(body) != len(page.days) or parsed.gaps
            or {bar.trade_date for bar in parsed.bars} != set(page.days)
        ):
            raise RefusedError("page_incomplete")
        for bar in parsed.bars:
            if bar.is_suspended or not is_final_daily_bar(bar.trade_date, arrived):
                raise RefusedError("bar_not_final")
            raw, hfq = upsert_mairui_hfq_bar(conn, bar, licence=licence, seen=arrived)
            if raw is None or raw <= 0 or hfq is None or hfq <= 0:
                raise RefusedError("bar_not_paired")
        return len(parsed.bars)

    # JSONB can normalize decimal tokens. Derive both event and package hashes from the
    # stored representation. The separately pinned marker preserves exact HTTP bytes.
    encoded = encode_json(body)
    stored = conn.scalar(select(cast(cast(cast(encoded, Text), JSONB), Text)))
    if not isinstance(stored, str):
        raise RefusedError("package_unverified")
    rows = json.loads(stored, parse_float=Decimal)
    digest, events = parse_jnfh_package(rows, code=code, licence_id=licence)
    if not events:
        raise RefusedError("no_implemented_events")
    receipt = uuid.uuid4()
    conn.execute(insert(raw_payloads).values(
        id=receipt, request_id=attempt, endpoint=JNFH, params_hash=page.key(grant),
        fetched_at=arrived, status="200:processed", pinned=True,
        body=cast(cast(stored, Text), JSONB), body_hash=sha256_hex(encode_json(rows)),
    ))
    record_jnfh_events(
        conn, rows, code=code, licence_id=licence, raw_payload_id=receipt, registered_at=now,
    )
    package = latest_verified_jnfh_package(conn, code=code, licence_id=licence, seen=now)
    if package is None or package.package_sha256 != digest:
        raise RefusedError("package_unverified")
    return len(package.events)


def capture(
    engine: Engine, core: IngestCore, code: str, kind: str,
    start: dt.date | None, end: dt.date | None, clock: Callable[[], dt.datetime],
) -> tuple[uuid.UUID, int, str]:
    """Issue at most one request. Only a proven pre-send rejection releases a claim."""
    now = clock()
    grant = _grant(now)
    with engine.connect() as conn:
        page = _page(conn, code, kind, start, end)
        _available(conn, grant, page, now)
    key = page.key(grant)
    marker, attempt = uuid.uuid4(), uuid.uuid4()
    details = {
        "code": code, "query": page.query, "scope": grant.digest, "licence": str(grant.licence),
    }
    if page.days:
        details.update(start=page.days[0].isoformat(), end=page.days[-1].isoformat())
    sent: dt.datetime | None = None
    packet: tuple[bytes, dt.datetime] | None = None
    unsent = False

    def reserve() -> bool:
        nonlocal sent
        at = clock()
        try:
            with engine.begin() as conn:
                _available(conn, grant, page, at)
                conn.execute(insert(calls).values(
                    id=attempt, requested_at=at, requester=REQUESTER, priority="P2",
                    dataset=kind, endpoint_key=page.endpoint, symbols_count=1, dedup_key=key,
                    licence_id=grant.licence, status="queued",
                ))
                details["requested_at"] = at.isoformat()
                conn.execute(insert(raw_payloads).values(
                    id=marker, endpoint=page.endpoint, params_hash=key, request_id=attempt,
                    fetched_at=at, status="attempted", pinned=True, body=details,
                ))
            sent = at
            return True
        except Exception:  # noqa: BLE001 - egress reverses the charge only on an explicit veto
            return False

    def received(raw: bytes) -> None:
        nonlocal packet
        packet = raw, clock()

    def activity(phase: str, data: dict[str, object]) -> None:
        nonlocal unsent
        if phase == "pre_send":
            unsent = True

    def preflight() -> None:
        with engine.connect() as conn:
            _available(conn, grant, page, clock())

    def recheck() -> None:
        # The current reservation already counts against the cap and overlaps this page.
        # Recheck eligibility after the last shared wait without reserving a second time.
        with engine.connect() as conn:
            _bound(conn, grant, page, clock())
        at = clock()
        if (
            sent is None or at < sent
            or at.astimezone(BEIJING).date() != sent.astimezone(BEIJING).date()
            or _grant(at) != grant
        ):
            raise RefusedError("adjusted_scope_changed")

    with egress.single_egress(engine) as lease:
        if lease is None:
            raise RefusedError("shared_egress_busy")
        preflight()
        secret = daily_lists.credential(engine, grant.licence)
        if not secret:
            raise RefusedError("credential_unavailable")
        try:
            reply = egress.mairui_get(
                lease=lease, core=core, engine=engine, licence_id=grant.licence,
                user_id=grant.owner, path=page.path, query=page.query, secret=secret,
                priority=Priority.P2, clock=clock, stop=daily_lists.STOP, halt=fetcher.HALT,
                decimal=True, preflight=preflight, wire_allowed=reserve, wire_recheck=recheck,
                wire_deadline=grant.expires_at, on_raw_response=received, on_transport=activity,
                persist_network_backoff=True,
            )
        except egress.WireNetworkError:
            raise RefusedError("result_unknown" if sent else "not_sent") from None
        finally:
            if sent is not None and unsent:
                with engine.begin() as conn:
                    conn.execute(raw_payloads.delete().where(raw_payloads.c.id == marker))
                    conn.execute(update(calls).where(calls.c.id == attempt).values(
                        status="dropped", finished_at=clock(),
                    ))
        if sent is None or unsent:
            raise RefusedError("not_sent")
        at = clock()
        digest = None
        failure = "response_unusable"
        rows = 0
        raw = b""
        if packet is not None and isinstance(reply.body, list):
            raw, at = packet
            text = raw.decode("utf-8", errors="strict")
            if _sensitive_echo(text, secret) == text:
                digest = hashlib.sha256(raw).hexdigest()
                details["content_base64"] = base64.b64encode(raw).decode("ascii")
        with engine.begin() as conn:
            if (
                digest and reply.status == 200 and reply.signal == Signal.OK
                and sent <= at <= clock()
            ):
                try:
                    with conn.begin_nested():
                        rows = _project(
                            conn, page, grant, attempt,
                            json.loads(raw, parse_float=Decimal), at, clock(),
                        )
                except RefusedError as exc:
                    failure = str(exc)
                except (ValueError, ArithmeticError, daily_lists.DailyHaltError, BjRefusedError):
                    failure = "invalid_payload"
            conn.execute(update(raw_payloads).where(raw_payloads.c.id == marker).values(
                status="ok" if rows else "failed", fetched_at=at, body=details, body_hash=digest,
            ))
            conn.execute(update(calls).where(calls.c.id == attempt).values(
                status="done" if rows else "failed", http_status=reply.status, finished_at=clock(),
                mairui_code=reply.signal.value,
            ))
        if not rows or digest is None:
            raise RefusedError(failure)
        return marker, rows, digest
