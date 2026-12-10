"""One settled routine history request may be checked after a later close observation."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence

from sqlalchemy import Connection, select

from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, quotes_snapshot
from app.db.tables.ops import ingest_request_log
from app.ingest.daily_bars_routine import BEIJING, ITEMS, routine
from app.marketdata.local_daily_reference import replaceable_local_day
from app.marketdata.realtime_close import SOURCE_KEY


def _later_close(
    conn: Connection,
    code: str,
    day: dt.date,
    licence: uuid.UUID,
    settled: dt.datetime,
    now: dt.datetime,
) -> bool:
    q, r, b = quotes_snapshot.c, ingest_request_log.c, daily_bars.c
    close = dt.datetime.combine(day, dt.time(15), BEIJING)
    midnight = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), BEIJING)
    existing = select(b.code).where(
        b.code == code, b.trade_date == day, b.adj_type == "none", ~replaceable_local_day()
    )
    return bool(
        conn.scalar(
            select(q.row_id)
            .join_from(
                quotes_snapshot,
                ingest_request_log,
                q.batch_id == r.id,
            )
            .where(
                q.code == code,
                q.source == "mairui",
                q.source_licence_id == licence,
                q.payload["endpoint"].astext == SOURCE_KEY,
                q.price > 0,
                q.volume > 0,
                q.amount > 0,
                q.ts >= close,
                q.ts < midnight,
                q.ts <= q.fetched_at,
                q.fetched_at < midnight,
                r.licence_id == licence,
                r.requester == "market.close",
                r.dataset == "quotes_snapshot",
                r.endpoint_key == SOURCE_KEY,
                r.status == "done",
                r.http_status == 200,
                r.requested_at > settled,
                r.requested_at <= q.fetched_at,
                q.fetched_at <= r.finished_at,
                r.finished_at <= now,
                ~existing.exists(),
            )
            .limit(1)
        )
    )


def settled_empty_parents(
    conn: Connection,
    owner: uuid.UUID,
    day: dt.date,
    licence: uuid.UUID,
    codes: Sequence[str],
    now: dt.datetime,
) -> dict[str, tuple[uuid.UUID, dt.datetime]]:
    """The routine batch that asked for each code-day and got an empty 200 answer.

    Returns that batch's outbox id and the moment its single request finished. Every check of
    ``confirmed_empty()`` is kept except the later-close observation, which the caller applies
    itself (``confirmed_empty()`` requires it; an explicit retry only records whether it exists).
    """
    parents: dict[str, tuple[uuid.UUID, dt.datetime]] = {}
    wanted = set(codes)
    rows = conn.execute(
        ITEMS.where(
            outbox.c.user_id == owner,
            outbox.c.trade_date == day,
            outbox.c.source_licence_id == licence,
            outbox.c.batch_kind == "daily",
            outbox.c.window_trading_days.is_(None),
            outbox.c.status == "done",
            outbox.c.attempted_at.is_not(None),
            outbox.c.finished_at <= now,
            outbox.c.error_code.is_(None),
        )
    ).mappings()
    for item in rows:
        stats = item["stats"]
        if not isinstance(stats, dict) or not routine(conn, item):
            continue
        plan, reserved = stats.get("plan"), stats.get("reserved")
        details = stats.get("target_results")
        if (
            not isinstance(plan, list)
            or type(reserved) is not int
            or reserved != len(plan)
            or type(stats.get("settled")) is not int
            or stats["settled"] != reserved
            or not isinstance(details, list)
            or stats.get("transport_evidence_write_failed")
        ):
            continue
        for detail in details:
            if not isinstance(detail, dict) or not isinstance(code := detail.get("code"), str):
                continue
            target = {"code": code, "trade_date": str(day), "missing_reason": "empty_response"}
            if (
                code not in wanted
                or detail != target
                or plan.count([code, str(day), str(day)]) != 1
                or sum(
                    isinstance(d, dict)
                    and d.get("code") == code
                    and d.get("trade_date") == str(day)
                    for d in details
                )
                != 1
            ):
                continue
            r = ingest_request_log.c
            prefix = f"transport:{item['id']}:{code}:{day}:{day}:"
            wire = conn.execute(
                select(
                    r.status,
                    r.http_status,
                    r.mairui_code,
                    r.finished_at,
                    r.requested_at,
                    r.requester,
                    r.priority,
                    r.symbols_count,
                    r.licence_id,
                    r.dedup_key,
                    r.id,
                ).where(
                    r.dataset == "daily_bars",
                    r.endpoint_key == "daily_bars.history",
                    r.requested_at >= item["created_at"],
                    r.dedup_key.startswith(prefix, autoescape=True),
                    ~r.dedup_key.endswith(":pre_send", autoescape=True),
                )
            ).all()
            if len(wire) != 1:
                continue
            receipt = wire[0]
            if (
                receipt.licence_id == licence
                and receipt.status == "done"
                and receipt.http_status == 200
                and receipt.requester == "ingest"
                and receipt.priority == "P1"
                and receipt.symbols_count == 1
                and receipt.mairui_code is None
                and receipt.id == uuid.uuid5(uuid.NAMESPACE_URL, receipt.dedup_key)
                and receipt.finished_at is not None
                and item["attempted_at"] <= receipt.requested_at <= receipt.finished_at
                and receipt.finished_at <= item["finished_at"]
            ):
                parents[code] = (item["id"], receipt.finished_at)
    return parents


def confirmed_empty(
    conn: Connection,
    owner: uuid.UUID,
    day: dt.date,
    licence: uuid.UUID,
    codes: Sequence[str],
    now: dt.datetime,
) -> dict[str, uuid.UUID]:
    """Only exempt the exact settled parent. Every other covering reservation still counts."""
    return {
        code: parent
        for code, (parent, settled) in settled_empty_parents(
            conn, owner, day, licence, codes, now
        ).items()
        if _later_close(conn, code, day, licence, settled, now)
    }
