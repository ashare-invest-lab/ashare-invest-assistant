"""Verify the settled transport behind a cleared single-day 503."""

import datetime as dt
import uuid
from typing import cast

from sqlalchemy import Connection, select

from app.db.tables.daily_bars import outbox
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars_routine import ITEMS


def cleared_503_parent(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    code: str,
    day: dt.date,
    now: dt.datetime,
) -> uuid.UUID | None:
    from app.ingest.daily_bars_consumer import HALT_CLEARED

    records = conn.execute(ITEMS.where(
        outbox.c.user_id == owner,
        outbox.c.source_licence_id == licence,
        outbox.c.trade_date == day,
        outbox.c.batch_kind == "backfill",
        outbox.c.window_trading_days == 1,
        outbox.c.status == "failed",
        outbox.c.error_code == HALT_CLEARED,
        outbox.c.attempted_at.is_not(None),
        outbox.c.finished_at <= now,
        pipeline_runs.c.stats["codes_filter"][0].astext == code,
    )).mappings().all()
    if len(records) != 1:
        return None
    parent, = records
    stats = parent["stats"]
    response = stats.get("response")
    if (
        stats.get("universe") != "multiday_history"
        or stats.get("codes_filter") != [code]
        or stats.get("plan") != [[code, day.isoformat(), day.isoformat()]]
        or type(stats.get("reserved")) is not int or stats["reserved"] != 1
        or type(stats.get("settled")) is not int or stats["settled"] != 1
        or stats.get("transport_evidence_write_failed")
        or "network_result" in stats
        or not isinstance(response, dict)
        or response.get("http_status") != 503
        or response.get("classification") != "unknown_response"
        or response.get("business_code") is not None
        or "network_result" in response
    ):
        return None
    r = ingest_request_log.c
    prefix = f"transport:{parent['id']}:{code}:{day}:{day}:"
    wires = conn.execute(select(
        r.id, r.dedup_key, r.licence_id, r.requester, r.priority, r.symbols_count, r.status,
        r.http_status, r.mairui_code, r.requested_at, r.finished_at,
    ).where(
        r.dataset == "daily_bars",
        r.endpoint_key == "daily_bars.history",
        r.requested_at >= parent["created_at"],
        r.dedup_key.startswith(prefix, autoescape=True),
        ~r.dedup_key.endswith(":pre_send", autoescape=True),
    ).limit(2)).all()
    if len(wires) != 1:
        return None
    wire, = wires
    if (
        wire.licence_id == licence and wire.requester == "ingest" and wire.priority == "P2"
        and wire.symbols_count == 1 and wire.status == "failed" and wire.http_status == 503
        and wire.mairui_code is None and wire.id == uuid.uuid5(uuid.NAMESPACE_URL, wire.dedup_key)
        and wire.finished_at is not None
        and parent["attempted_at"] <= wire.requested_at <= wire.finished_at <= parent["finished_at"]
    ):
        return cast(uuid.UUID, parent["id"])
    return None
