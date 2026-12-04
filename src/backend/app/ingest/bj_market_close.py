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
    if settings.daily_bars_source != "mairui" or local.time() < capture.FINAL_CUTOFF:
        return
    day = local.date()
    key = uuid.uuid5(uuid.NAMESPACE_OID, f"{STEP}:{day}")
    if local.time() >= BACKFILL_LATEST_START:
        with engine.begin() as conn:
            conn.execute(
                update(runs)
                .where(runs.c.id == key, runs.c.status == "running")
                .values(status="partial", finished_at=now, error="bj_listed_close_window_ended")
            )
        return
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
        if len(plan.codes) > daily_bars.DAILY_BARS_BACKFILL_BATCH_LIMIT:
            return
        cap: CallCap = {"tag": tag, "max_calls": len(plan.codes)}
        if state is None:
            # An outage through the deadline may leave a previous day's intent unfinished.
            conn.execute(
                update(runs)
                .where(runs.c.step == STEP, runs.c.status == "running", runs.c.run_date < day)
                .values(status="partial", finished_at=now, error="bj_listed_close_window_ended")
            )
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
        priced = plan.priced(grant, now).where(bars.c.fetched_at >= final_at(day))
        try:
            collector.preflight(page)
            if cursor:
                plan.require_pilot(engine, grant, folder, now)
            if not conn.scalar(priced.where(bars.c.code == code)):
                if bj.previously_attempted(conn, page, grant.licence_id):
                    if _recover(conn, grant, page, folder, now):
                        if not cursor:
                            # Make a recovered pilot visible to the independent owned reader.
                            return
                    else:
                        if not cursor:
                            raise bj.BjRefusedError("price_plan_pilot_not_verified")
                        stats["protected"] += 1
                else:
                    collector.collect(page, totals)
                    if totals.stop_reason or totals.deferred_reason:
                        conn.execute(
                            save.values(error=totals.stop_reason or totals.deferred_reason)
                        )
                        return
                    if not totals.settled:
                        # A manual race won the exit. Reconcile its durable result next tick.
                        return
            fresh = daily_bars._stamp(clock)
            if not cursor:
                plan.require_pilot(engine, grant, folder, fresh)
        except (bj.BjRefusedError, egress.EgressDenied) as exc:
            reason = exc.code if isinstance(exc, egress.EgressDenied) else str(exc)
            conn.execute(save.values(error=reason))
            return
        stats["cursor"] = cursor + 1
        if stats["cursor"] < len(plan.codes):
            conn.execute(save.values(stats=stats, error=None))
            return
        priced_count = conn.scalar(
            select(func.count()).select_from(
                plan.priced(grant, fresh).where(bars.c.fetched_at >= final_at(day)).subquery()
            )
        )
        stats["priced"] = priced_count
        conn.execute(
            save.values(
                stats=stats,
                status="ok" if priced_count == len(plan.codes) else "partial",
                finished_at=fresh,
                error=None,
            )
        )
