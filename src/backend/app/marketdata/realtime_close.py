"""全市场盘中批与收盘观察。行情时点来自上游 t，交易终值仍由日线确认。"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation

from sqlalchemy import Connection, Engine, func, select, text

from app.aggregates.market_overview import _row_value, _stock_rows
from app.config import Settings
from app.db.tables.ops import ingest_request_log as calls
from app.ingest.daily_lists import credential
from app.ingest.egress import IncompleteResponseError
from app.ingest.mode import verification_is_offline
from app.marketdata import realtime_collect as rt
from app.marketdata.daily_finality import BEIJING
from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.realtime_publish import publish_committed_batch

ENDPOINT = "/hsrl/ssjy/all/"
SOURCE_KEY = "mairui.ssjy_all"
# docs/plan.md §0A.6：收盘后五分钟一次。补跑只在当日收盘后、例行开始前。
START = dt.time(15, 5)
END = dt.time(17)
FIELDS = ("p", "o", "h", "l", "yc", "pc", "v", "cje")
log = logging.getLogger(__name__)
#: Reasons that keep the round away for long. They get one warning line each time one starts
#: and one info line when it ends. The other reasons are the normal rhythm between two sends
#: (cooling, the slot already used, the close already taken, outside the session): they are
#: only counted, so that a healthy day writes no lines at all.
_STALLS = frozenset({
    "halt_or_stop", "owner_not_allowed", "no_observation", "no_codes", "unresolved",
    "answered_failed", "daily_failed_cap",
})
#: The last reason each owner's round was not sent, and how often each reason was hit.
_last_skip: dict[uuid.UUID, str] = {}
_skip_counts: Counter[str] = Counter()


def _skip(owner: uuid.UUID, reason: str) -> None:
    """Name a silent return (plan 4.4): counted every time, logged only when a stall starts."""
    _skip_counts[reason] += 1
    previous = _last_skip.get(owner)
    if reason != previous:
        if reason in _STALLS:
            log.warning("market_round_skipped reason=%s", reason)
        elif previous in _STALLS:
            log.info("market_round_resumed after=%s", previous)
    _last_skip[owner] = reason


def _sent(owner: uuid.UUID) -> None:
    previous = _last_skip.pop(owner, None)
    if previous in _STALLS:
        log.info("market_round_resumed after=%s", previous)


def _unanswered_streak(rows: Iterable[tuple[str, int | None, str | None]]) -> int:
    """Today's consecutive unanswered failures, counted from the newest row back (plan 4.3).

    ``dropped`` rows are skipped; the first ``done`` row or row with an HTTP status ends the
    count: the upstream answered, so it is alive. Only ``failed`` rows without a status count,
    and ``no_eligible_quote`` never does.
    """
    streak = 0
    for status, http_status, mairui_code in rows:
        if status == "dropped":
            continue
        if status == "done" or http_status is not None:
            break
        if status == "failed" and mairui_code != "no_eligible_quote":
            streak += 1
    return streak


def _number(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, float, int, Decimal)):
        return None
    try:
        value_text = str(value)
        if len(value_text) > 40:
            return None
        result = Decimal(value_text)
    except InvalidOperation:
        return None
    if not result.is_finite() or result.copy_abs() >= Decimal("1E16"):
        return None
    if result.is_zero():
        return Decimal(0)
    return result if result.adjusted() >= -8 else None


def validated_rows(
    codes: Sequence[str],
    records: Iterable[Mapping[str, object]],
    licence: uuid.UUID,
    received: dt.datetime,
    *,
    intraday: bool = False,
) -> tuple[list[dict[str, object]], Counter[str]]:
    matched, counts = rt._match_response_rows(codes, records)
    totals = Counter(counts)
    day = received.astimezone(BEIJING).date()
    start = dt.datetime.combine(day, dt.time(9, 30) if intraday else dt.time(15), BEIJING)
    rows: list[dict[str, object]] = []
    for code, record in matched.items():
        try:
            stamp = rt._mapped_quote_timestamp(record)
        except rt.RealtimeCollectionStoppedError:
            totals["invalid_time"] += 1
            continue
        if not start <= stamp <= received:
            totals["outside_window"] += 1
            continue
        fields = {k: _number(record.get(k)) for k in FIELDS}
        price, low, high, amount, volume = (fields[k] for k in ("p", "l", "h", "cje", "v"))
        if price is None or price <= 0 or price != price.quantize(Decimal("0.0001")):
            totals["invalid_price"] += 1
            continue
        # 全量快照的成交额可能取整。只有量额与当日高低价吻合才归一为股。
        shares = None
        factor = None
        if (
            low is not None
            and high is not None
            and 0 < low <= price <= high
            and amount is not None
            and amount > 0
            and volume is not None
            and volume > 0
        ):
            matches = [
                f
                for f in (1, 100)
                if volume * f == (volume * f).to_integral_value()
                and low * volume * f - 100 <= amount <= high * volume * f + 100
            ]
            if len(matches) == 1:
                factor = matches[0]
                shares = volume * factor
                totals[f"volume_x{factor}"] += 1
        amount = amount if amount is not None and amount >= 0 else None
        payload = {k: str(value) for k, value in fields.items() if value is not None}
        payload.update(dm=code, t=stamp.isoformat(), endpoint=SOURCE_KEY)
        if factor is not None:
            payload["shares_per_unit"] = str(factor)
        if intraday:
            # 同一证券的 t 可能数轮不变。保留每个独立观察批的成员，t 仍是原行情时间。
            payload["observation_minute"] = received.isoformat(timespec="minutes")
        rows.append(
            {
                "code": code,
                "ts": stamp,
                "price": price,
                "pct_change": fields["pc"],
                "source": rt.SOURCE,
                "source_licence_id": licence,
                "fetched_at": received,
                "payload": payload,
                "amount": amount,
                "volume": shares,
                "is_suspended": None,
                "limit_up": None,
                "limit_down": None,
            }
        )
        totals[code[-2:]] += 1
    return rows, totals


def _session(conn: Connection, settings: Settings, now: dt.datetime) -> str | None:
    local = now.astimezone(BEIJING)
    market = rt._open_clock(conn, settings, now)
    if market is None or market.trade_date != local.date():
        return None
    session = market.session.value
    if session in rt.OPEN_SESSIONS:
        return session
    if session == "closed" and START <= local.time() < END:
        return session
    return None


def request_market(
    settings: Settings,
    engine: Engine,
    owner: uuid.UUID,
    *,
    clock: Callable[[], dt.datetime],
    upstream: rt.Transport | None = None,
    secret_loader: rt.SecretLoader = credential,
) -> Counter[str]:
    """Observe one licensed batch, sharing the realtime collector's single egress."""
    totals: Counter[str] = Counter()
    if settings.realtime_quotes_source != "mairui" or (verification_is_offline() and not upstream):
        _skip(owner, "source_disabled")
        return totals
    now = clock()
    day = now.astimezone(BEIJING).date()
    day_start = dt.datetime.combine(day, dt.time(), BEIJING)
    interval = max(60, settings.business.realtime.intervals.all_market_interval_s)
    with engine.begin() as conn:
        session = _session(conn, settings, now)
        if rt.STOP.exists() or rt.HALT.exists():
            _skip(owner, "halt_or_stop")
            return totals
        if session is None:
            _skip(owner, "outside_session")
            return totals
        licence = active_licence_id(conn, owner, now)
        if licence is None or owner not in rt._approved_owners(conn):
            _skip(owner, "owner_not_allowed")
            return totals
        # An active personal quote licence alone does not establish access to bulk.
        c = calls.c
        observed = conn.scalar(
            select(c.id)
            .where(
                c.licence_id == licence,
                c.endpoint_key == SOURCE_KEY,
                c.status == "done",
                c.requester.in_(("market.close", "market.intraday")),
                c.http_status == 200,
                c.requested_at >= now - dt.timedelta(days=30),
                c.finished_at <= now,
            )
            .limit(1)
        )
        if observed is None:
            _skip(owner, "no_observation")
            return totals
        intraday = session != "closed"
        slot = f"live:{int(now.timestamp()) // interval}" if intraday else f"close:{day}"
        requester = "market.intraday" if intraday else "market.close"
        attempt = uuid.uuid5(licence, f"{SOURCE_KEY}:{slot}")
        # The endpoint has one close per market day, including an unusable response. Changing
        # owners cannot bypass an unresolved attempt or the cooling after a failed call, and a
        # failure the upstream answered ends the day for every owner (plan 4.1).
        acquired = conn.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"), {"k": SOURCE_KEY}
        )
        if not acquired:
            _skip(owner, "lock_busy")
            return totals
        same_day = c.requested_at >= day_start
        # A partial 200 consumes its observation slot. A later snapshot has a new time.
        incomplete_intraday = (
            c.licence_id.is_not_distinct_from(licence)
            & c.requester.is_not_distinct_from("market.intraday")
            & c.http_status.is_not_distinct_from(200)
            & c.mairui_code.is_not_distinct_from("incomplete_response")
        )
        # A failure the upstream answered (any HTTP status) still ends the day. A failure
        # without one is counted toward the daily cap below instead (plan 4.2).
        answered_failed = (
            (c.status == "failed")
            & c.http_status.is_not(None)
            & c.mairui_code.is_distinct_from("no_eligible_quote")
            & ~incomplete_intraday
        )
        consumed = (c.status != "dropped") & ((c.id == attempt) | (c.requester == "market.close"))
        unresolved = (c.status == "queued") | c.finished_at.is_(None)
        cooling = c.finished_at > now - dt.timedelta(seconds=interval)
        # One query, one row: for each reason, whether any request of this endpoint meets it.
        # The reasons together are the one guard (plan 4.1); they are named so that a skipped
        # round can say why (plan 4.4).
        reasons = (
            ("unresolved", unresolved),
            ("cooling", cooling),
            ("same_slot_consumed", consumed & (c.id == attempt)),
            ("close_consumed", same_day & consumed & (c.requester == "market.close")),
            ("answered_failed", same_day & answered_failed),
        )
        flags = conn.execute(select(
            *(func.bool_or(condition).label(name) for name, condition in reasons)
        ).where(c.endpoint_key == SOURCE_KEY)).mappings().one()
        reason = next((name for name, condition in reasons if flags[name]), None)
        if reason is None and intraday:
            # Counted here, under the same lock and in the same transaction as the guard.
            streak = _unanswered_streak(conn.execute(
                select(c.status, c.http_status, c.mairui_code)
                .where(c.endpoint_key == SOURCE_KEY, same_day,
                       c.requester.in_(("market.intraday", "market.close")))
                .order_by(c.requested_at.desc(), c.id.desc())
            ).all())
            if streak >= settings.business.realtime.intervals.effective_daily_failed_cap:
                reason = "daily_failed_cap"
        if reason is not None:
            _skip(owner, reason)
            return totals
        codes = sorted({str(_row_value(row, "code")) for row in _stock_rows(conn, day)})
        if not codes:
            _skip(owner, "no_codes")
            return totals
        conn.execute(
            calls.insert().values(
                id=attempt,
                requested_at=now,
                licence_id=licence,
                priority="P0",
                requester=requester,
                endpoint_key=SOURCE_KEY,
                dataset="quotes_snapshot",
                symbols_count=len(codes),
                dedup_key=str(attempt),
                status="queued",
            )
        )
        _sent(owner)
    finish = calls.update().where(
        calls.c.id == attempt,
        calls.c.requested_at == now,
        calls.c.status == "queued",
    )
    status = None
    pre_send = False

    def record_pre_send_refusal() -> None:
        nonlocal pre_send
        pre_send = True

    def check() -> None:
        current = clock()
        with engine.connect() as conn:
            if (
                current.astimezone(BEIJING).date() != day
                or _session(conn, settings, current) != session
            ):
                raise rt.RealtimeCollectionStoppedError("realtime_session_closed")
            if active_licence_id(
                conn, owner, current
            ) != licence or owner not in rt._approved_owners(conn):
                raise rt.RealtimeCollectionStoppedError("realtime_licence_unavailable")

    try:
        check()
        status, body = rt._fetch_with_egress(
            engine,
            settings,
            owner=owner,
            licence_id=licence,
            now=now,
            path=ENDPOINT,
            upstream=upstream,
            secret_loader=secret_loader,
            stop=rt.STOP,
            halt=rt.HALT,
            before_send=check,
            on_pre_send_refusal=record_pre_send_refusal,
        )
        received = clock()
        records = rt._validate_response(status, body, halt=rt.HALT)
        if received.astimezone(BEIJING).date() != day:
            raise rt.RealtimeCollectionStoppedError("realtime_session_closed")
        rows, totals = validated_rows(codes, records, licence, received, intraday=intraday)
        totals["responses"] = 1
        totals["accepted"] = len(rows)
        # Stable code order across chunks also orders the per-row ownership locks.
        rows.sort(key=lambda row: str(row["code"]))
        with engine.begin() as conn:
            for start in range(0, len(rows), 200):
                totals["written"] += rt._write_rows(conn, rows[start : start + 200], attempt)
            if active_licence_id(
                conn, owner, clock()
            ) != licence or owner not in rt._approved_owners(conn):
                raise rt.RealtimeCollectionStoppedError("realtime_licence_unavailable")
            if rt.STOP.is_file() or rt.HALT.is_file():
                raise rt.RealtimeCollectionStoppedError("STOP_or_halt_present")
            personal = rt._owned_codes(conn, owner, day) if not intraday else []
            settled = conn.execute(
                finish.values(
                    status="done" if rows else "failed",
                    http_status=status,
                    finished_at=clock(),
                    mairui_code=None if rows else "no_eligible_quote",
                )
            )
            if settled.rowcount != 1:
                raise rt.RealtimeCollectionStoppedError("bulk_receipt_missing")
    except Exception as exc:
        # Only a proven pre-wire rejection can release this slot. An HTTP error, or a
        # rejection after an answer, is never retried the same day. A timeout or a lost commit
        # acknowledgement is retried in later slots until the daily cap: a deliberate change for
        # this endpoint only (plan QUOTES-FAIL-RULE-1210, 4.1-4.3).
        reason = str(exc) if isinstance(exc, rt.RealtimeCollectionStoppedError) else None
        refused_early = status is None and reason in {
            "egress_lease_unavailable",
            "ingest_core_unavailable",
            "realtime_session_closed",
        }
        persistent_halt = reason in {"egress_halt_present", "STOP_or_halt_present"}
        dropped = refused_early or (pre_send and status in (None, 0) and not persistent_halt)
        if dropped:
            status = None
        failure_code = "bulk_pre_send" if dropped else "bulk_unconfirmed"
        if isinstance(exc, IncompleteResponseError):
            status, failure_code = exc.http_status, exc.evidence_code
        elif not dropped and status is None:
            # An answer received before a local rejection: the egress attached its status.
            status = getattr(exc, "http_status", None)
        with engine.begin() as conn:
            conn.execute(
                finish.values(
                    status="dropped" if dropped else "failed",
                    http_status=status,
                    finished_at=clock(),
                    mairui_code=failure_code,
                )
            )
        raise
    if totals["written"] and personal and upstream is None:
        publish_committed_batch(
            engine, settings, owner=owner, batch_id=attempt, codes=tuple(personal), clock=clock,
            closing_observation=True,
        )
    return totals
