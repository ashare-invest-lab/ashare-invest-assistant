"""盘后按用户核对已有收盘，只将结果写入 pipeline_runs。"""

from __future__ import annotations

import datetime as dt
import logging
import uuid

from sqlalchemy import Connection, Engine, insert, select, text

from app.db.tables.market import trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.marketdata.close_recon_alert import STEP
from app.marketdata.daily_bars import _approved_owners, daily_universe
from app.marketdata.daily_finality import effective_daily_bars, final_at
from app.marketdata.daily_snapshot import BEIJING, active_licence_id

KIND = "daily_batch"
SLOTS = ("17:40", "19:00")
CLOSE_AFTER = dt.time(15)

log = logging.getLogger(__name__)


def _coverage(
    conn: Connection, codes: list[str], trade_date: dt.date, now: dt.datetime, licence: uuid.UUID
) -> tuple[set[str], set[str], set[str]]:
    early: set[str] = set()
    present: set[str] = set()
    suspended: set[str] = set()
    if not codes:
        return present, suspended, early
    daily_bars = effective_daily_bars(conn, now)
    bar = daily_bars.c
    cutoff = dt.datetime.combine(trade_date, CLOSE_AFTER, BEIJING)
    rows = conn.execute(
        select(daily_bars).where(
            bar.code.in_(codes), bar.trade_date == trade_date, bar.fetched_at <= now
        )
    )
    for row in rows:
        if (row.source != "mairui" or row.source_licence_id != licence
                or row.adj_type != "none"):
            continue
        if row.is_suspended is True:
            suspended.add(row.code)
        elif cutoff <= row.fetched_at < final_at(trade_date):
            early.add(row.code)
        elif row.is_suspended is False and row.fetched_at >= final_at(trade_date) and all(
            price is not None for price in (row.open, row.high, row.low, row.close)
        ):
            present.add(row.code)
    return present, suspended - present, early


def run_close_recon(engine: Engine, trade_date: dt.date, slot: str, now: dt.datetime) -> int:
    if slot not in SLOTS:
        raise ValueError("invalid close recon slot")

    with engine.connect() as conn:
        is_open = conn.scalar(
            select(trading_calendar.c.is_open).where(trading_calendar.c.date == trade_date)
        )
        if is_open is False:
            return 0
        owners = _approved_owners(conn)

    runs = pipeline_runs.c
    stamp = now.astimezone(dt.UTC)
    written = 0
    for owner in owners:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"close_recon:{owner}:{trade_date}:{slot}"},
            )
            identity = (
                runs.step == STEP,
                runs.run_date == trade_date,
                runs.stats["user_id"].astext == str(owner),
            )
            slot_column = runs.stats["slot"].astext
            if conn.scalar(select(runs.id).where(*identity, slot_column == slot).limit(1)):
                continue

            codes: list[str] = []
            early: set[str] = set()
            present: set[str] = set()
            suspended: set[str] = set()
            bj_gate: list[str] = []
            missing: list[str] = []
            unavailable = None
            if is_open is None:
                unavailable = "calendar_unknown"
            else:
                codes = daily_universe(conn, owner, trade_date)
                licence = active_licence_id(conn, owner, now)
                if licence is None:
                    unavailable = "licence_unavailable"
                else:
                    present, suspended, early = _coverage(conn, codes, trade_date, now, licence)
                    gaps = sorted(set(codes) - present - suspended)
                    bj_gate = [code for code in gaps if code.endswith(".BJ")]
                    missing = [code for code in gaps if not code.endswith(".BJ")]

            first_missing = None
            if slot == SLOTS[1]:
                first_missing = conn.scalar(
                    select(runs.stats["missing"]).where(*identity, slot_column == SLOTS[0]).limit(1)
                )
            status = "skipped" if unavailable else "partial" if missing else "ok"
            conn.execute(
                insert(pipeline_runs).values(
                    kind=KIND,
                    step=STEP,
                    run_date=trade_date,
                    status=status,
                    started_at=stamp,
                    finished_at=stamp,
                    error=unavailable,
                    stats={
                        "user_id": str(owner),
                        "slot": slot,
                        "checked_at": now.astimezone(BEIJING).isoformat(),
                        "expected": len(codes),
                        "present": len(present),
                        **({"early_not_final": sorted(early)} if early else {}),
                        "missing": missing,
                        "suspended": sorted(suspended),
                        "bj_gate": bj_gate,
                        "unavailable": unavailable,
                        "first_missing": first_missing,
                        "filled": sorted(present.intersection(first_missing or [])),
                        "still_missing": sorted(set(missing).intersection(first_missing or [])),
                    },
                )
            )
        written += 1
        if missing:
            log.warning(
                "daily_bars_close_recon_gap trade_date=%s slot=%s user=%s "
                "expected=%d present=%d missing=%d",
                trade_date,
                slot,
                str(owner)[:8],
                len(codes),
                len(present),
                len(missing),
            )
    return written
