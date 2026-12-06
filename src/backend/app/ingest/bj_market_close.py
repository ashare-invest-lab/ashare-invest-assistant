"""Advance one BJ price from today's authorized regular market-close delivery."""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path

from sqlalchemy import Connection, Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.cli import daily_bars_bj as capture
from app.cli.bj_listed_prices import PricePlan
from app.config import Settings
from app.db.tables.market import daily_bars as bars
from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs as runs
from app.ingest import daily_bars, daily_lists, daily_market_close, egress
from app.ingest import daily_bars_bj as bj
from app.ingest.core import IngestCore
from app.ingest.daily_bars_consumer import _authorized
from app.ingest.daily_bars_plan import BACKFILL_LATEST_START, BEIJING
from app.marketdata.bj_price_write import BjPriceRefusedError, upsert_bj_capture_price
from app.marketdata.daily_bars_outbox import CallCap
from app.marketdata.daily_bars_recovery import BJ_HISTORY_STEP
from app.marketdata.daily_finality import final_at

STEP = "daily_bars.bj_listed_close"
CAPTURE_ROOT = Path("/run/aia/state")


def _recover(
    conn: Connection,
    grant: daily_bars.DailyBarsGrant,
    page: bj.Page,
    folder: Path,
    now: dt.datetime,
) -> bool:
    """Promote a unique settled original without another call."""
    stats = runs.c.stats
    ids = conn.scalars(
        select(runs.c.id).where(
            runs.c.step == BJ_HISTORY_STEP,
            runs.c.status == "partial",
            runs.c.finished_at.between(final_at(page.start), now),
            stats["licence"].astext == str(grant.licence_id),
            stats["code"].astext == page.code,
            stats["adjust"].astext == "n",
            stats["start"].astext == page.start.isoformat(),
            stats["end"].astext == page.end.isoformat(),
        )
    ).all()
    if len(ids) != 1:
        return False
    try:
        upsert_bj_capture_price(
            conn,
            ids[0],
            owner=grant.user_id,
            licence_id=grant.licence_id,
            code=page.code,
            day=page.start,
            capture_dir=folder,
            now=now,
        )
    except BjPriceRefusedError:
        return False
    return True


def advance(
    engine: Engine, settings: Settings, core: IngestCore, *, clock: daily_bars.Clock
) -> None:
    now = daily_bars._stamp(clock)
    local = now.astimezone(BEIJING)
    day = local.date()
    cutoff = day if local.time() >= BACKFILL_LATEST_START else day - dt.timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(
            update(runs)
            .where(runs.c.step == STEP, runs.c.status == "running", runs.c.run_date <= cutoff)
            .values(status="partial", finished_at=now, error="bj_listed_close_window_ended")
        )
    if (
        settings.daily_bars_source != "mairui"
        or not capture.FINAL_CUTOFF <= local.time() < BACKFILL_LATEST_START
    ):
        return
    key = uuid.uuid5(uuid.NAMESPACE_OID, f"{STEP}:{day}")
    tag = f"BJ-DCLS-{day:%Y%m%d}"
    stop = capture.StopPaths()
    try:
        stop.check()
    except bj.BjRefusedError:
        return

    with engine.begin() as conn:
        state = conn.scalar(select(runs.c.status).where(runs.c.id == key))
        if state is not None and state != "running":
            return
        if not conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == day)
        ):
            return
        # This parent is admitted only by the existing Beat -> worker -> original routine outbox.
        parent = conn.scalar(
            select(runs.c.stats).where(
                runs.c.id == daily_market_close._id(day),
                runs.c.step == daily_market_close.STEP,
                runs.c.run_date == day,
                runs.c.stats["bj"].astext == daily_market_close.BJ_PRICE_WORKFLOW,
            )
        )
        if parent is None:
            return
        owner = uuid.UUID(parent["owner"])
        grant = daily_bars.read_daily_bars_grant(now=now, user_id=owner)
        if grant is None or not _authorized(
            conn,
            {
                "user_id": owner,
                "source_licence_id": uuid.UUID(parent["licence"]),
                "receipt_id": grant.receipt_id,
                "receipt_digest": parent["receipt_digest"],
            },
            grant,
            now,
        ):
            return
        try:
            plan = PricePlan.listed(conn, day, grant, tag)
        except (bj.BjRefusedError, daily_lists.DailyHaltError):
            return
        batch_limit = min(daily_market_close.PAGE_LIMIT, daily_bars.DAILY_BARS_BACKFILL_BATCH_LIMIT)
        if batch_limit < 1:
            return
        if state is None:
            conn.execute(
                insert(runs)
                .values(
                    id=key,
                    step=STEP,
                    kind="daily_batch",
                    run_date=day,
                    started_at=now,
                    status="running",
                    stats={
                        "plan_digest": plan.digest,
                        "pool_sha256": plan.pool_digest,
                        "pool_size": len(plan.codes),
                        "cursor": 0,
                        "batch_limit": batch_limit,
                        "pilot": None,
                        "protected": 0,
                    },
                )
                .on_conflict_do_nothing(index_elements=[runs.c.id])
            )
    # Commit the frozen digest before any network I/O. Row locking serializes natural consumers.
    with engine.begin() as conn:
        stats = conn.scalar(
            select(runs.c.stats)
            .where(
                runs.c.id == key,
                runs.c.status == "running",
            )
            .with_for_update(skip_locked=True)
        )
        if stats is None:
            return
        save = update(runs).where(runs.c.id == key)
        if stats["plan_digest"] != plan.digest:
            conn.execute(save.values(error="bj_listed_plan_changed"))
            return
        cursor = stats["cursor"]
        limit = stats.get("batch_limit", batch_limit)
        offset = (cursor // limit) * limit
        cap: CallCap = {
            "tag": tag if len(plan.codes) <= limit else f"{tag}-{offset}",
            "max_calls": min(limit, len(plan.codes) - offset),
        }
        if cap["max_calls"] > batch_limit:
            conn.execute(save.values(error="bj_listed_batch_limit_changed"))
            return
        code = plan.codes[cursor]
        page = bj.Page(code, "n", (day,), day)
        folder = capture._private_capture_dir(CAPTURE_ROOT / f"bj-price-{day:%Y%m%d}")
        collector = capture._Capture(
            engine,
            settings,
            clock,
            stop,
            grant,
            core,
            cap,
            folder,
            write_price=True,
            price_plan=plan,
            until=dt.datetime.combine(day, BACKFILL_LATEST_START, BEIJING),
        )
        totals = capture.Totals()
        pilot = stats.get("pilot", plan.codes[0] if cursor else None)
        target = bars.c.code == code
        suspended = plan.projected(grant, now, suspended=True)
        try:
            collector.preflight(page)
            suspension = conn.scalar(suspended.where(target)) is not None
            if pilot and not suspension:
                plan.require_pilot(engine, grant, folder, now, pilot=pilot)
            attempted = recovered = False
            if not suspension and not conn.scalar(plan.priced(grant, now).where(target)):
                attempted = bj.previously_attempted(conn, page, grant.licence_id)
                if attempted:
                    recovered = _recover(conn, grant, page, folder, now)
                    if (
                        recovered
                        and not pilot
                        and conn.scalar(plan.priced(grant, now).where(target))
                    ):
                        # Commit the recovered pilot for the independent owned reader.
                        return
                else:
                    collector.collect(page, totals)
                    if totals.stop_reason or totals.deferred_reason:
                        conn.execute(
                            save.values(error=totals.stop_reason or totals.deferred_reason)
                        )
                        return
                    if not totals.settled:
                        return  # A manual request won the exit. Reconcile next tick.
            fresh = daily_bars._stamp(clock)
            if not suspension:
                visible = conn.scalar(plan.priced(grant, fresh).where(target))
                if not visible:
                    # The native writer preserves the first same-source projection.
                    # Keep the paid original and distinguish a missing final revision.
                    reason = (
                        "bj_listed_final_projection_missing"
                        if recovered or not attempted
                        else "bj_listed_prior_attempt_protected"
                    )
                    if not pilot:
                        raise bj.BjRefusedError(reason)
                    stats.setdefault("protected_reasons", {})[code] = reason
                    stats["protected"] += 1
                elif not pilot:
                    plan.require_pilot(engine, grant, folder, fresh, pilot=code)
                    stats["pilot"] = code
        except (bj.BjRefusedError, egress.EgressDenied) as exc:
            reason = exc.code if isinstance(exc, egress.EgressDenied) else str(exc)
            conn.execute(save.values(error=reason))
            return
        stats["cursor"] = cursor + 1
        if stats["cursor"] < len(plan.codes):
            conn.execute(save.values(stats=stats, error=None))
            return
        priced_count = conn.execute(
            select(func.count()).select_from(plan.priced(grant, fresh).subquery())
        ).scalar_one()
        suspended_count = conn.execute(
            select(func.count()).select_from(
                plan.projected(grant, fresh, suspended=True).subquery()
            )
        ).scalar_one()
        stats.update(priced=priced_count, suspended=suspended_count)
        complete = priced_count + suspended_count == len(plan.codes)
        conn.execute(
            save.values(
                stats=stats, status="ok" if complete else "partial", finished_at=fresh, error=None
            )
        )
