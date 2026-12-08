"""Production evidence providers for the opt-in personal daily-bar gapfill.

This module only reads the database and the existing SE1 metadata directory. It
never owns a scheduler or a transport: ``daily_bars_consumer.tick`` remains the
single consumer, and every send still passes through ``single_egress``.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterable, Set
from pathlib import Path
from typing import Any

from redis import Redis
from sqlalchemy import Connection, select
from sqlalchemy.engine import RowMapping

from app.config import Settings
from app.db.tables.daily_bars import outbox
from app.db.tables.licences import user_data_licence_status as licences
from app.db.tables.market import daily_bars, trading_calendar
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest.daily_bars_gapfill import DailyGap, GapfillInputs, Observation, QuotaEvidence
from app.ingest.daily_bars_plan import BEIJING
from app.marketdata import daily_bars_recovery as recovery
from app.marketdata.daily_bars import daily_universe
from app.marketdata.daily_bars_recovery import prior_attempts
from app.marketdata.daily_finality import final_at
from app.marketdata.daily_snapshot import active_licence_id

# A bounded N1 window. The consumer already rechecks the exact cell before send.
SCAN_OPEN_DAYS = 5
SE1_RECEIPT_DIR = Path("/run/aia/state/daily-bars-se1")


def _stamp(now: dt.datetime) -> dt.datetime | None:
    if now.tzinfo is None or now.utcoffset() is None:
        return None
    return now.astimezone(BEIJING)


def _open_days(conn: Connection, now: dt.datetime) -> list[dt.date]:
    local = now.astimezone(BEIJING)
    return list(
        conn.scalars(
            select(trading_calendar.c.date)
            .where(trading_calendar.c.is_open.is_(True), trading_calendar.c.date <= local.date())
            .order_by(trading_calendar.c.date.desc())
            .limit(SCAN_OPEN_DAYS)
        )
    )


def _owners(conn: Connection, now: dt.datetime) -> list[uuid.UUID]:
    return list(
        conn.scalars(
            select(users.c.id).where(
                users.c.status == "approved",
                users.c.deleted_at.is_(None),
                users.c.created_at <= now,
            )
        )
    )


def _daily_evidence(
    conn: Connection, codes: list[str], day: dt.date, licence: uuid.UUID
) -> dict[str, list[RowMapping]]:
    if not codes:
        return {}
    # Full rows are required: readable finality depends on OHLC and suspension,
    # not merely on the existence of a same-licence row.
    rows = conn.execute(
        select(daily_bars).where(
            daily_bars.c.trade_date == day,
            daily_bars.c.adj_type == "none",
            daily_bars.c.code.in_(codes),
        )
    ).mappings()
    result: dict[str, list[RowMapping]] = {}
    for row in rows:
        result.setdefault(row["code"], []).append(row)
    return result


def scan_n1(conn: Connection, now: dt.datetime) -> Iterable[Observation] | None:
    """Rebuild actionable N1 cells from the database, not from close_recon.

    A cell is actionable only when the day is final and there is no readable
    final row for the owner's currently active licence. A row from another
    licence is ``undetermined``; an early row is ``early_not_final``. Any query
    or shape error returns ``None`` so the caller remains fail-closed.
    """
    try:
        local = _stamp(now)
        if local is None:
            return None
        observations: list[Observation] = []
        for day in _open_days(conn, local):
            if final_at(day) > local:
                continue
            for owner in _owners(conn, local):
                licence = active_licence_id(conn, owner, local)
                if licence is None:
                    continue
                codes = daily_universe(conn, owner, day)
                evidence = _daily_evidence(conn, codes, day, licence)
                for code in codes:
                    rows = evidence.get(code, [])
                    if not rows:
                        observations.append(
                            Observation(
                                DailyGap(owner, day, code, licence),
                                "missing",
                                "daily_bar_missing",
                            )
                        )
                        continue
                    if len(rows) != 1:
                        # The daily_bars primary key makes this an unknown shape.
                        return None
                    row = rows[0]
                    if row["source"] == "mairui" and row["source_licence_id"] == licence:
                        status = recovery.bar_status(
                            conn, row, owner, str(licence), day, local
                        )
                        if status == "suspended_verified":
                            continue
                        if (
                            status == "readable"
                            and row["fetched_at"] is not None
                            and row["fetched_at"] >= final_at(day)
                        ):
                            continue
                        if (
                            row["fetched_at"] is not None
                            and row["fetched_at"] < final_at(day)
                        ):
                            observations.append(Observation(
                                DailyGap(owner, day, code, licence),
                                "early_not_final",
                                "daily_row_unreadable",
                            ))
                            continue
                        # Null OHLC, suspension unverified, wrong source-licence
                        # binding or any other unreadable shape is not "已齐".
                        observations.append(Observation(
                            DailyGap(owner, day, code, licence),
                            "undetermined",
                            "daily_row_unreadable",
                        ))
                    else:
                        # A final row owned by another licence cannot satisfy the
                        # current binding; leave it undetermined and do not send.
                        observations.append(Observation(
                            DailyGap(owner, day, code, licence),
                            "undetermined",
                            "daily_row_unreadable",
                        ))
        return observations
    except Exception:  # noqa: BLE001 - no provider exception may escape into a send decision.
        return None


def _valid_page(page: object) -> bool:
    return (
        isinstance(page, list)
        and len(page) == 3
        and all(isinstance(value, str) and value for value in page)
    )


def _se1_codes(owner: uuid.UUID, day: dt.date) -> Set[str] | None:
    """Read only the non-secret SE1 metadata, never response bodies or credentials.

    The SE1 marker is a pre-outbox reservation. If a marker exists without a
    parseable metadata file we return ``None`` (unknown), which stops auto work.
    """
    if not SE1_RECEIPT_DIR.exists():
        return set()
    sent = SE1_RECEIPT_DIR / "sent"
    meta_path = SE1_RECEIPT_DIR / "response-meta.json"
    if not sent.exists() and not meta_path.exists():
        return set()
    if not meta_path.is_file() or meta_path.is_symlink():
        return None
    try:
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(metadata, dict):
        return None
    code, date = metadata.get("code"), metadata.get("trade_date")
    if not isinstance(code, str) or not isinstance(date, str):
        return None
    try:
        return {code} if dt.date.fromisoformat(date) == day else set()
    except ValueError:
        return None


def requested_codes(conn: Connection, owner: uuid.UUID, day: dt.date) -> Set[str] | None:
    """Union of durable old work that may already own a business cell.

    Covers every persisted outbox plan/page (manual, SE1 and continuation),
    every daily-bar row belonging to any of the owner's licences (including
    pre-outbox old licences), and legacy attempted pages. Malformed evidence is
    unknown (``None``), not an empty set.
    """
    try:
        codes: set[str] = set()
        rows = conn.execute(
            select(
                outbox.c.trade_date,
                outbox.c.window_trading_days,
                outbox.c.status,
                pipeline_runs.c.stats,
            )
            .join_from(outbox, pipeline_runs)
            .where(outbox.c.kind == "mairui_daily_bars", outbox.c.user_id == owner)
        ).mappings()
        for row in rows:
            stats: Any = row["stats"]
            if not isinstance(stats, dict):
                return None
            pages = stats.get("plan", stats.get("remaining"))
            if pages is not None:
                if not isinstance(pages, list):
                    return None
                for page in pages:
                    if not _valid_page(page):
                        return None
                    code, start, end = page
                    try:
                        first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
                    except ValueError:
                        return None
                    if first <= day <= last:
                        codes.add(code)
                continue
            filtered = stats.get("codes_filter")
            if filtered is not None:
                if not isinstance(filtered, list) or not all(
                    isinstance(code, str) for code in filtered
                ):
                    return None
                if row["window_trading_days"] == 1 and row["trade_date"] == day:
                    codes.update(filtered)
        licence_ids = list(
            conn.scalars(select(licences.c.id).where(licences.c.user_id == owner))
        )
        if licence_ids:
            old_rows = conn.execute(
                select(daily_bars.c.code).where(
                    daily_bars.c.trade_date == day,
                    daily_bars.c.adj_type == "none",
                    daily_bars.c.source == "mairui",
                    daily_bars.c.source_licence_id.in_(licence_ids),
                )
            ).scalars()
            codes.update(old_rows)
        attempted = prior_attempts(conn, owner, day)
        if attempted is None:
            return None
        codes.update(attempted)
        se1 = _se1_codes(owner, day)
        if se1 is None:
            return None
        codes.update(se1)
        return codes
    except Exception:  # noqa: BLE001 - provider failure means unknown.
        return None


def quota_evidence(
    conn: Connection, cell: DailyGap, now: dt.datetime
) -> QuotaEvidence | None:
    """Return None until a trusted N0 entitlement source exists.

    Repository inspection (schema tables, migrations, rate_grant) found no
    persisted, per-licence, per-billing-day entitlement with an explicit rule
    reference and history-route permission.  active/expires_on/paused_until are
    only availability/cooldown state; has_quant_pro/tier do not prove daily
    history rights.  Do not derive a synthetic rate_only proof from licence id.
    """
    return None


def build_gapfill_inputs(*, settings: Settings, redis_client: Redis) -> GapfillInputs | None:
    """Build the opt-in production wiring; disabled/misconfigured means no input."""
    if not bool(getattr(settings, "daily_bars_gapfill_enabled", False)):
        return None
    if getattr(settings, "daily_bars_source", "off") != "mairui":
        return None

    def paused() -> bool:
        return bool(redis_client.exists(settings.ingest_paused_key))

    return GapfillInputs(
        scan=scan_n1,
        requested=requested_codes,
        paused=paused,
        quota=quota_evidence,
    )


def startup_self_check(settings: Settings) -> str | None:
    """Fixed startup diagnostic; no DB or transport is opened here."""
    if not bool(getattr(settings, "daily_bars_gapfill_enabled", False)):
        return None
    if getattr(settings, "daily_bars_source", "off") != "mairui":
        return "daily_bars_gapfill_source_invalid"
    return None
