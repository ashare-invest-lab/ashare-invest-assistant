"""One settled routine history request may be checked after a later close observation."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence

from sqlalchemy import Connection, func, or_, select
from sqlalchemy.engine import RowMapping

from app.db.tables.daily_bars import outbox
from app.db.tables.market import daily_bars, quotes_snapshot, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.ingest.daily_bars_routine import BEIJING, ITEMS, routine
from app.marketdata.local_daily_reference import replaceable_local_day
from app.marketdata.realtime_close import SOURCE_KEY

MAX_CODE_DAY_CALLS = 3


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
    *, initial_only: bool = False,
) -> dict[str, tuple[uuid.UUID, dt.datetime]]:
    """The routine batch that asked for each code-day and got an empty 200 answer.

    Returns that batch's outbox id and the moment its single request finished. Every check of
    ``confirmed_empty()`` is kept except the later-close observation, which the caller applies
    itself (``confirmed_empty()`` requires it; an explicit retry only records whether it exists).
    """
    if not codes:
        return {}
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
        if (initial_only and item["batch_seq"] != 0) or not isinstance(stats, dict):
            continue
        if not routine(conn, item):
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


def _covering_codes(item: RowMapping, wanted: set[str], day: dt.date) -> set[str]:
    """Only a known disjoint filter or plan can rule a candidate out of this intent."""
    stats = item["stats"]
    codes = stats.get("codes_filter")
    if isinstance(codes, list) and codes and all(isinstance(code, str) for code in codes):
        return wanted.intersection(codes)
    if item["status"] in {"pending", "running"}:
        return wanted
    pages = stats.get("plan", stats.get("remaining"))
    if not isinstance(pages, list) or not pages:
        return wanted
    covered = set()
    for page in pages:
        if (
            not isinstance(page, list) or len(page) != 3
            or not all(isinstance(part, str) for part in page)
        ):
            return wanted
        code, first, last = page
        try:
            start, end = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
        except ValueError:
            return wanted
        if start > end or end > item["trade_date"]:
            return wanted
        if code in wanted and start <= day <= end:
            covered.add(code)
    return covered


def _is_settled_empty(
    item: RowMapping, code: str, day: dt.date, licence: uuid.UUID, now: dt.datetime
) -> bool:
    stats = item["stats"]
    plan, reserved, settled = stats.get("plan"), stats.get("reserved"), stats.get("settled")
    target = {"code": code, "trade_date": str(day), "missing_reason": "empty_response"}
    details = stats.get("target_results")
    return (
        item["status"] in {"done", "failed"}
        and item["error_code"] in {None, "daily_bars_multiday_incomplete"}
        and item["source_licence_id"] == licence
        and item["trade_date"] == day and item["window_trading_days"] in (None, 1)
        and item["attempted_at"] is not None
        and item["finished_at"] is not None and item["finished_at"] <= now
        and not stats.get("transport_evidence_write_failed")
        and not stats.get("recovery_hard_halt")
        and not stats.get("response") and stats.get("network_result") != "uncertain_network_result"
        and isinstance(plan, list) and plan.count([code, str(day), str(day)]) == 1
        and type(reserved) is int and type(settled) is int and reserved == settled == len(plan)
        and isinstance(details, list)
        and [d for d in details if isinstance(d, dict) and d.get("code") == code] == [target]
    )


def proven_b1_attempts(
    conn: Connection,
    *,
    owner: uuid.UUID,
    licence: uuid.UUID,
    codes: Sequence[str],
    day: dt.date,
    now: dt.datetime,
    exclude_outbox_id: uuid.UUID | None = None,
) -> dict[str, frozenset[uuid.UUID]]:
    """Prove all covering attempts before allowing one more paid request under the lease."""
    from app.ingest.daily_bars_multiday import expired_unsent

    if not codes:
        return {}
    c, q, b, r = outbox.c, quotes_snapshot.c, daily_bars.c, ingest_request_log.c
    close = dt.datetime.combine(day, dt.time(15), BEIJING)
    midnight = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), BEIJING)
    evidence = set(conn.scalars(select(q.code).distinct().where(
        q.code.in_(codes), q.source == "mairui", q.source_licence_id == licence,
        q.price > 0, q.volume > 0, q.amount > 0, q.ts >= close, q.ts < midnight,
        q.ts <= q.fetched_at, q.fetched_at <= now,
        ~select(b.code).where(
            b.code == q.code, b.trade_date == day, b.adj_type == "none",
            ~replaceable_local_day(),
        ).exists(),
    )))
    parents = settled_empty_parents(
        conn, owner, day, licence, sorted(evidence), now, initial_only=True,
    )
    if not parents:
        return {}
    candidates: dict[str, set[uuid.UUID]] = {code: set() for code in parents}
    later_sessions = (
        select(func.count()).select_from(trading_calendar).where(
            trading_calendar.c.is_open.is_(True),
            trading_calendar.c.date > day, trading_calendar.c.date <= c.trade_date,
        ).correlate(outbox).scalar_subquery()
    )
    query = ITEMS.where(c.user_id == owner, or_(
        c.trade_date == day,
        (c.trade_date > day) & (c.window_trading_days > 1)
        & (c.window_trading_days > later_sessions),
    ))
    if exclude_outbox_id is not None:
        query = query.where(c.id != exclude_outbox_id)
    code_part = func.split_part(r.dedup_key, ":", 3)
    receipts: dict[str, list[RowMapping]] = {code: [] for code in parents}
    for row in conn.execute(select(ingest_request_log).where(
        r.licence_id == licence, r.endpoint_key == "daily_bars.history", r.status != "dropped",
        code_part.in_(parents), func.split_part(r.dedup_key, ":", 4) == str(day),
    )).mappings():
        receipts[row["dedup_key"].split(":")[2]].append(row)

    for item in conn.execute(query).mappings():
        if expired_unsent(item):
            continue
        for code in _covering_codes(item, set(candidates), day):
            matching = [
                row for row in receipts[code]
                if row["dedup_key"].startswith(f"transport:{item['id']}:{code}:{day}:{day}:")
            ]
            if (
                _is_settled_empty(item, code, day, licence, now)
                and len(matching) == 1 and _is_empty_receipt(matching[0], item)
            ):
                candidates[code].add(item["id"])
            else:
                del candidates[code]
    return {
        code: frozenset(ids)
        for code, ids in candidates.items()
        if parents[code][0] in ids
        and len(ids) == len(receipts[code]) < MAX_CODE_DAY_CALLS
    }


def _is_empty_receipt(receipt: RowMapping, item: RowMapping) -> bool:
    return (
        receipt["status"] == "done" and receipt["http_status"] == 200
        and receipt["mairui_code"] is None and receipt["dataset"] == "daily_bars"
        and receipt["requester"] == "ingest" and receipt["symbols_count"] == 1
        and receipt["id"] == uuid.uuid5(uuid.NAMESPACE_URL, receipt["dedup_key"])
        and receipt["finished_at"] is not None
        and item["attempted_at"] <= receipt["requested_at"] <= receipt["finished_at"]
        <= item["finished_at"]
    )
