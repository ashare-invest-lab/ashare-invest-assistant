"""Turn committed watchlist membership into owner-scoped multiday history work."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Literal

from sqlalchemy import Connection, Engine, Select, func, select, text
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.licences import mairui_egress_limits
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import securities, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.research import watchlist_items
from app.ingest import daily_bars as fetcher
from app.ingest import daily_bars_multiday as multi
from app.ingest.daily_bars_plan import BEIJING, DailyBarsPlanError, backfill_start_blocked
from app.ingest.daily_bars_routine import ITEMS
from app.ingest.daily_bars_schedule import delayed_until
from app.ingest.daily_lists import STOP as LISTS_STOP
from app.ingest.daily_lists import DailyHaltError, daily_bars_seam
from app.marketdata.daily_bars_outbox import GrantReader, batch_budget, valid_grant

WINDOW = 20
_TAG = "WL20-"
QUOTA_RECEIPT = fetcher.AUTHORIZATION.with_name("mairui-daily-quota.json")
PACKAGE_TERM = fetcher.AUTHORIZATION.with_name("mairui-package-term.json")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Quota:
    kind: Literal["unknown", "unlimited", "finite"]
    calls: int


def _controlled_proof(path: Path) -> dict[str, object]:
    if not fetcher._receipt_permission_ok(path):
        return {}
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
            raw = file.read(8193)
        proof = json.loads(raw) if len(raw) <= 8192 else None
        return proof if isinstance(proof, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _diamond_term(licence_id: uuid.UUID, now: dt.datetime) -> bool:
    """Ops attests the subscription term independently of the daily-bars grant."""
    proof = _controlled_proof(PACKAGE_TERM)
    if (
        proof.get("licence_id") != str(licence_id)
        or proof.get("tier") != "diamond"
        or not isinstance(reference := proof.get("reference"), str)
        or not reference.strip()
    ):
        return False
    try:
        start = dt.datetime.fromisoformat(str(proof["not_before"]))
        end = dt.datetime.fromisoformat(str(proof["expires_at"]))
        verified = dt.datetime.fromisoformat(str(proof["verified_at"]))
        return verified <= now and start <= now < end
    except (KeyError, ValueError, TypeError):
        return False


def _finite_remaining(
    conn: Connection,
    grant: fetcher.DailyBarsGrant,
    now: dt.datetime,
    tier: str,
) -> int | None:
    # Ops may supply a verified remaining balance and the shared ledger watermark at
    # that observation. Every later wire charge (also from another job) consumes it.
    proof = _controlled_proof(QUOTA_RECEIPT)
    try:
        observed = dt.datetime.fromisoformat(str(proof["observed_at"]))
        remaining, watermark = proof["remaining"], proof["quota_units"]
        if (
            observed.utcoffset() is None
            or observed > now
            or observed < grant.start
            or observed.astimezone(BEIJING).date() != now.astimezone(BEIJING).date()
            or proof["grant_digest"] != grant.digest
            or proof["tier"] != tier
            or not isinstance(reference := proof["reference"], str)
            or not reference.strip()
            or type(remaining) is not int
            or remaining < 0
            or type(watermark) is not int
            or watermark < 0
        ):
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    c = mairui_egress_limits.c
    used = conn.scalar(select(c.quota_units).where(c.scope == f"licence:{grant.licence_id}"))
    if used is None or used < watermark:
        return None
    return max(0, int(remaining) - (int(used) - int(watermark)))


def quota(conn: Connection, grant: fetcher.DailyBarsGrant, now: dt.datetime) -> Quota:
    cap = batch_budget("backfill").cap or 0
    v = licences.c
    row = conn.execute(
        select(v.tier).where(
            v.user_id == grant.user_id,
            v.id == grant.licence_id,
            v.provider == "mairui",
            v.status == "active",
            v.deleted_at.is_(None),
            v.last_verified_at <= now,
            v.expires_on.is_(None) | (v.expires_on >= now.astimezone(BEIJING).date()),
        )
    ).first()
    if row and row.tier == "diamond" and _diamond_term(grant.licence_id, now):
        # G-OPS-MAIRUI-FULLMKT-1201 §t808/t811: verified, unexpired diamond tier.
        return Quota("unlimited", cap)
    if row and (balance := _finite_remaining(conn, grant, now, row.tier)) is not None:
        return Quota("finite", min(cap, balance))
    return Quota("unknown", 0)


def sessions(conn: Connection, now: dt.datetime) -> tuple[dt.date, ...]:
    local = now.astimezone(BEIJING)
    last = local.date()
    if local.time() < dt.time(17, 45):
        last -= dt.timedelta(days=1)
    c = trading_calendar.c
    recent = conn.scalars(
        select(c.date)
        .where(c.date <= last, c.is_open.is_(True))
        .order_by(c.date.desc())
        .limit(WINDOW)
    ).all()
    if len(recent) != WINDOW:
        return ()
    # A hole in the calendar, including after the last known open day, is unknown.
    try:
        return multi.open_days(conn, recent[-1], last)
    except DailyBarsPlanError:
        return ()


def is_watchlist(item: RowMapping) -> bool:
    return ":watchlist:md=" in item["idempotency_key"]


def _members() -> Select[uuid.UUID, str]:
    """POST commits the demand in watchlist_items; deletion withdraws it."""
    w, s = watchlist_items.c, securities.c
    return (
        select(w.user_id, w.security_code)
        .join_from(
            watchlist_items,
            securities,
            s.code == w.security_code,
        )
        .where(
            w.removed_at.is_(None),
            s.type == "stock",
            s.listing_status == "listed",
            s.exchange.in_(("SH", "SZ")),
        )
    )


def allowed(conn: Connection, item: RowMapping, grant: object, now: dt.datetime) -> bool:
    from app.ingest.daily_bars_consumer import _authorized

    if not valid_grant(grant, item["user_id"], now) or not _authorized(conn, item, grant, now):
        return False
    codes = item["stats"].get("codes_filter")
    if not isinstance(codes, list) or len(codes) != 1:
        return False
    days = sessions(conn, now)
    try:
        first = dt.date.fromisoformat(item["stats"]["multiday"].rsplit(":", 1)[-1])
    except (AttributeError, KeyError, ValueError):
        return False
    if first not in days or item["trade_date"] not in days:
        return False
    w = watchlist_items.c
    member = conn.scalar(
        _members().where(w.user_id == item["user_id"], w.security_code == codes[0])
    )
    return member is not None and quota(conn, grant, now.astimezone(BEIJING)).calls > 0


def _blocked(
    conn: Connection,
    now: dt.datetime,
    *,
    stop: Path,
    halt: Path,
    paused: Callable[[], bool] | None,
) -> bool:
    from app.ingest.daily_bars_consumer import _halted

    return (
        stop.exists()
        or halt.exists()
        or backfill_start_blocked(now.astimezone(BEIJING))
        or multi.held(conn, now, halt, paused)
        or _halted(conn, True)
        or _halted(conn, False)
    )


def _is_isolated_watchlist(item: RowMapping) -> bool:
    stats = item["stats"]
    cap = stats.get("call_cap")
    return (
        item["kind"] == fetcher.KIND
        and item["batch_kind"] == "backfill"
        and item["status"] == "pending"
        and item["attempted_at"] is None
        and is_watchlist(item)
        and ":universe=multiday_history:" in item["idempotency_key"]
        and stats.get("universe") == "multiday_history"
        and "multiday" in stats
        and "recovery" not in stats
        and stats.get("auto_gapfill") is not True
        and isinstance(cap, dict)
        and isinstance(cap.get("tag"), str)
        and cap["tag"].startswith(_TAG)
    )


def scan(
    conn: Connection,
    now: dt.datetime,
    *,
    grant_reader: GrantReader | None,
    stop: Path,
    halt: Path,
    paused: Callable[[], bool] | None,
    owners: Collection[uuid.UUID] | None = None,
) -> int:
    if (owners is not None and not owners) or _blocked(
        conn, now, stop=stop, halt=halt, paused=paused
    ):
        return 0
    local = now.astimezone(BEIJING)
    days = sessions(conn, local)
    if not days:
        return 0
    w = watchlist_items.c
    members = _members()
    if owners is not None:
        members = members.where(w.user_id.in_(tuple(owners)))
    members = members.order_by(w.user_id, w.added_at.desc(), w.security_code)
    enqueued = 0
    for owner, rows in groupby(conn.execute(members), key=itemgetter(0)):
        grant = (
            grant_reader(owner)
            if grant_reader
            else fetcher.read_daily_bars_grant(now=now, user_id=owner)
        )
        if not valid_grant(grant, owner, now):
            continue

        def current_grant(
            _: uuid.UUID,
            bound: fetcher.DailyBarsGrant = grant,
        ) -> fetcher.DailyBarsGrant:
            return bound

        proof = quota(conn, grant, local)
        if not proof.calls:
            if proof.kind == "unknown":
                log.info("watchlist_history quota_unknown")
            continue
        # Serialize admission for this owner (including overlapping maintenance polls).
        conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtext('watchlist_history'), hashtext(:owner))"),
            {"owner": str(owner)},
        )
        c = outbox.c
        current_member = (
            select(w.id)
            .where(
                w.user_id == c.user_id,
                w.security_code == pipeline_runs.c.stats["codes_filter"][0].astext,
                w.removed_at.is_(None),
            )
            .correlate(outbox, pipeline_runs)
            .exists()
        )
        pending = (
            select(c.id)
            .join_from(outbox, pipeline_runs)
            .where(
                current_member,
                c.trade_date.between(days[0], days[-1]),
                func.right(pipeline_runs.c.stats["multiday"].astext, 10) >= days[0].isoformat(),
                c.source_licence_id == grant.licence_id,
                c.status.in_(("pending", "running")),
                c.attempted_at.is_(None),
                c.created_at >= local.replace(hour=0, minute=0, second=0, microsecond=0),
                c.idempotency_key.contains(":watchlist:md=", autoescape=True),
            )
        )
        slots = max(
            0,
            proof.calls
            - int(conn.scalar(select(func.count()).select_from(pending.subquery())) or 0),
        )
        for _, code in rows:
            if not slots:
                break
            identity = f"{owner}:{grant.licence_id}:{code}:{days[0]}:{days[-1]}"
            tag = _TAG + hashlib.sha256(identity.encode()).hexdigest()[:26].upper()
            if conn.scalar(pending.where(c.idempotency_key.endswith(":call_cap=" + tag))):
                continue
            # Lock the current membership until enqueue commits. A racing deletion wins
            # either here or at the subsequent consumer recheck.
            if not conn.scalar(
                _members()
                .where(w.user_id == owner, w.security_code == code)
                .with_for_update(of=watchlist_items)
            ):
                continue
            batch = multi.MultidayBatch(tag, min(WINDOW, batch_budget("backfill").cap or 0))
            try:
                planned = multi.schedule(
                    conn,
                    owner=owner,
                    codes=[code],
                    start=days[0],
                    end=days[-1],
                    batch=batch,
                    now=now,
                    apply=True,
                    grant_reader=current_grant,
                    watchlist_trigger=True,
                )
            except (DailyBarsPlanError, DailyHaltError):
                continue
            slots -= planned.enqueued
            enqueued += planned.enqueued
    return enqueued


def select_authorized(
    conn: Connection,
    now: dt.datetime,
    *,
    grant_reader: GrantReader | None = None,
    stop: Path = LISTS_STOP,
    halt: Path = fetcher.HALT,
    paused: Callable[[], bool] | None = None,
    owners: Collection[uuid.UUID] | None = None,
) -> RowMapping | None:
    """Select one unsent watchlist intent within the current authorized set.

    Legacy non-watchlist rows (unsent, frozen, expired, uncertain, halted) are never
    selected or mutated. Applicable STOP/HALT/DB latches still return None.
    """
    from app.ingest.daily_bars_consumer import _cutoff, _pause

    if now.utcoffset() is None:
        raise ValueError("watchlist clock must include timezone")
    if (
        (owners is not None and not owners)
        or batch_budget("backfill").kind == "unset"
        or _blocked(conn, now, stop=stop, halt=halt, paused=paused)
    ):
        return None
    query = (
        ITEMS.where(
            outbox.c.kind == fetcher.KIND,
            outbox.c.batch_kind == "backfill",
            outbox.c.status == "pending",
            outbox.c.attempted_at.is_(None),
            outbox.c.idempotency_key.contains(":watchlist:md=", autoescape=True),
            outbox.c.idempotency_key.contains(":universe=multiday_history:", autoescape=True),
        )
        .order_by(outbox.c.created_at, outbox.c.batch_seq, outbox.c.id)
    )
    if owners is not None:
        query = query.where(outbox.c.user_id.in_(tuple(owners)))
    today = now.astimezone(BEIJING).date()
    for item in conn.execute(query).mappings():
        if not _is_isolated_watchlist(item):
            continue
        if item["created_at"].astimezone(BEIJING).date() != today or now >= _cutoff(item):
            continue
        if _pause(conn, item, now) is not None or delayed_until(
            conn, now, item["batch_kind"], item["window_trading_days"]
        ):
            continue
        owner = item["user_id"]
        grant = (
            grant_reader(owner)
            if grant_reader
            else fetcher.read_daily_bars_grant(now=now, user_id=owner)
        )
        if allowed(conn, item, grant, now):
            return item
    return None


def tick(
    engine: Engine,
    *,
    transport: fetcher.Transport | None = None,
    grant_reader: GrantReader | None = None,
    clock: fetcher.Clock = lambda: dt.datetime.now(dt.UTC),
    stop: Path = LISTS_STOP,
    halt: Path = fetcher.HALT,
    paused_check: Callable[[], bool] | None = None,
    scan_watchlist: bool = False,
    owners: Collection[uuid.UUID] | None = None,
    yield_history: bool = True,
) -> int:
    """Discover and consume one authorized watchlist intent without touching legacy rows."""
    from app.ingest import daily_bars_consumer as consumer

    if (
        transport is None
        or not isinstance(transport, fetcher.MairuiDailyBarsSource)
        or paused_check is None
        or batch_budget("backfill").kind == "unset"
    ):
        return 0
    try:
        if scan_watchlist:
            with engine.begin() as conn:
                scan(
                    conn,
                    fetcher._stamp(clock),
                    grant_reader=grant_reader,
                    stop=stop,
                    halt=halt,
                    paused=paused_check,
                    owners=owners,
                )
        with engine.connect() as conn:
            item = select_authorized(
                conn,
                fetcher._stamp(clock),
                grant_reader=grant_reader,
                stop=stop,
                halt=halt,
                paused=paused_check,
                owners=owners,
            )
    except OSError:
        return 0
    if item is None:
        return 0
    result = daily_bars_seam(
        consumer.process,
        engine,
        item["id"],
        sender=transport,
        grant_reader=grant_reader,
        clock=clock,
        stop=stop,
        halt=halt,
        continue_batches=False,
        skip_blocked=True,
        yield_history=yield_history,
        paused_check=paused_check,
    )
    return int(result in {"done", "failed", "halted"})
