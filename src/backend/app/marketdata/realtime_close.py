"""全市场盘中批与收盘观察。行情时点来自上游 t，交易终值仍由日线确认。"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation

from sqlalchemy import Connection, Engine, select, text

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
        return totals
    now = clock()
    day = now.astimezone(BEIJING).date()
    day_start = dt.datetime.combine(day, dt.time(), BEIJING)
    interval = max(60, settings.business.realtime.intervals.all_market_interval_s)
    with engine.begin() as conn:
        session = _session(conn, settings, now)
        if session is None or rt.STOP.exists() or rt.HALT.exists():
            return totals
        licence = active_licence_id(conn, owner, now)
        if licence is None or owner not in rt._approved_owners(conn):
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
            return totals
        intraday = session != "closed"
        slot = f"live:{int(now.timestamp()) // interval}" if intraday else f"close:{day}"
        requester = "market.intraday" if intraday else "market.close"
        attempt = uuid.uuid5(licence, f"{SOURCE_KEY}:{slot}")
        # The endpoint has one close per market day, including an unusable response.
        # Changing owners cannot bypass an unresolved attempt or retry a failed call.
        acquired = conn.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"), {"k": SOURCE_KEY}
        )
        if not acquired:
            return totals
        same_day = c.requested_at >= day_start
        # A partial 200 consumes its observation slot. A later snapshot has a new time.
        incomplete_intraday = (
            c.licence_id.is_not_distinct_from(licence)
            & c.requester.is_not_distinct_from("market.intraday")
            & c.http_status.is_not_distinct_from(200)
            & c.mairui_code.is_not_distinct_from("incomplete_response")
        )
        failed = (
            (c.status == "failed")
            & c.mairui_code.is_distinct_from("no_eligible_quote")
            & ~incomplete_intraday
        )
        consumed = (c.status != "dropped") & ((c.id == attempt) | (c.requester == "market.close"))
        unresolved = (c.status == "queued") | c.finished_at.is_(None)
        cooling = c.finished_at > now - dt.timedelta(seconds=interval)
        used = conn.scalar(
            select(c.id)
            .where(
                c.endpoint_key == SOURCE_KEY,
                unresolved | cooling | (same_day & (failed | consumed)),
            )
            .limit(1)
        )
        if used is not None:
            return totals
        codes = sorted({str(_row_value(row, "code")) for row in _stock_rows(conn, day)})
        if not codes:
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
    finish = calls.update().where(
        calls.c.id == attempt,
        calls.c.requested_at == now,
        calls.c.status == "queued",
    )
    status = None
    pre_send = False
    transport_seen = False

    def transport_evidence(phase: str, _details: dict[str, object]) -> None:
        nonlocal pre_send, transport_seen
        if phase == "pre_send":
            pre_send = True
        elif phase in {"wire", "wire_reject", "response", "error", "settled"}:
            transport_seen = True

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
            on_transport=transport_evidence,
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
        # Only a proven pre-wire rejection can release this slot. In particular,
        # never retry a timeout, a lost commit acknowledgement, or an HTTP error.
        reason = str(exc) if isinstance(exc, rt.RealtimeCollectionStoppedError) else None
        refused_early = status is None and reason in {
            "egress_lease_unavailable",
            "ingest_core_unavailable",
            "realtime_session_closed",
        }
        persistent_halt = reason in {"egress_halt_present", "STOP_or_halt_present"}
        dropped = not transport_seen and (
            refused_early or (pre_send and status in (None, 0) and not persistent_halt)
        )
        if dropped:
            status = None
        failure_code = "bulk_pre_send" if dropped else "bulk_unconfirmed"
        if isinstance(exc, IncompleteResponseError):
            status, failure_code = exc.http_status, exc.evidence_code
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
