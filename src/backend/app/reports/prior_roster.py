"""Verify the preceding session's ordinary first listing for the report only.

The exchange import intentionally omits the first null risk period. A later
missing period (including an invisible or rejected one) is not that case.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, String, any_, cast, select

from app.aggregates.market_limits import BEIJING, EXCHANGE_LIST
from app.db.tables.market import master_runs, master_snapshots, security_risk_flag_history
from app.master import roster_delivery, sources, sync


def _invalid_sse_names(parts: list[sources.Part]) -> set[str]:
    # Mirror parse_sse_list's field precedence, but don't let clean_name's
    # str() conversion turn a JSON container into an ordinary security name.
    invalid = set()
    for part in parts:
        for raw in sources._sse_result(part.body):
            name = raw.get("SEC_NAME_CN")
            if not sources.clean_name(name):
                name = raw.get("COMPANY_ABBR")
            if not isinstance(name, str) or not sources.clean_name(name):
                code = sources.clean_code(raw.get("A_STOCK_CODE"))
                invalid.add(code or sources.clean_code(raw.get("COMPANY_CODE")))
    return invalid


def _verified_list(
    conn: Connection, root: Path, prior: dt.date, cutoff: dt.datetime, source: str,
) -> tuple[dict[str, sources.ListRow], dict[str, Any]] | None:
    r, s = master_runs.c, master_snapshots.c
    meta = r.stats["sources"][source]
    # Pick the most recent visible delivery before checking its bindings. A
    # broken latest receipt must not make an older success eligible again.
    latest = (
        select(r.id)
        .where(
            r.stats["trade_date"].astext == str(prior), meta.is_not(None),
            r.finished_at <= cutoff,
        )
        .order_by(r.finished_at.desc(), r.id.desc()).limit(1).correlate(None).scalar_subquery()
    )
    row = conn.execute(
        select(
            r.id.label("run_id"), r.started_at, r.finished_at, meta.label("meta"), master_snapshots,
        )
        .select_from(master_runs.join(master_snapshots, s.id == any_(r.snapshot_ids)))
        .where(
            r.id == latest, r.status.in_(("ok", "partial")),
            # Bound every date before psycopg decodes it (including -infinity).
            s.trade_date >= dt.date.min, s.fetched_at >= dt.datetime.min.replace(tzinfo=dt.UTC),
            s.fetched_at <= r.started_at, r.started_at <= r.finished_at,
            meta["status"].astext == "ok", meta["receipt_sha256"].astext.is_not(None),
            meta["snapshot_id"].astext == cast(s.id, String),
            s.source == source, s.url == sources.SOURCES[source].url,
            s.parse_status == "ok", s.trade_date <= prior,
        )
    ).one_or_none()
    if row is None:
        return None
    try:
        delivery = roster_delivery.fetcher(root, prior, cutoff)(source)
        observed = delivery.observed_at
        if (
            not delivery.parts or observed is None or not delivery.receipt_sha256
            or not row.fetched_at <= observed <= row.started_at
            or row.fetched_at != dt.datetime.fromisoformat(row.meta["first_received_at"])
            or observed != dt.datetime.fromisoformat(row.meta["observed_at"])
            or row.meta["receipt_sha256"] != delivery.receipt_sha256
            or row.meta["sha256"] != row.sha256
        ):
            return None
        # A matching inbox alone cannot prove which snapshot the worker merged.
        # The same bytes may have been stored first on an earlier trading day.
        raw = sources.pack_parts(delivery.parts)
        relative = f"{source}/{row.trade_date:%Y%m%d}-{row.sha256[:16]}.json"
        if row.raw_path != relative or hashlib.sha256(raw).hexdigest() != row.sha256:
            return None
        with (root / relative).open("rb") as stream:
            if stream.read(len(raw) + 1) != raw:
                return None
        rows = sources.SOURCES[source].parse(delivery.parts)
        if len(rows) != row.row_count or row.meta["rows"] != row.row_count:
            return None
        # fetcher has already rejected duplicate codes, missing names and future listings.
        invalid = _invalid_sse_names(delivery.parts) if source == "sse_list" else set()
        listed = {
            sync.sec_code(item.code, item.exchange): item for item in rows
            if isinstance(item, sources.ListRow) and item.type == "stock"
            and item.code not in invalid and EXCHANGE_LIST.get(item.exchange) == source
            and sync.risk_flag(item.name) is None
        }
    except Exception:  # noqa: BLE001 - damaged optional local files must not abort an archive
        return None
    return listed, {
        "source": source, "trade_date": str(prior), "run_id": row.run_id,
        "snapshot_id": row.id, "sha256": row.sha256, "receipt_sha256": delivery.receipt_sha256,
        "observed_at": observed.isoformat(), "started_at": row.started_at.isoformat(),
        "finished_at": row.finished_at.isoformat(),
        "risk_flag": None,
    }


def initial_ordinary(
    conn: Connection, root: Path, stocks: list[dict[str, Any]], codes: set[str],
    day: dt.date, prior: dt.date, cutoff: dt.datetime,
) -> dict[str, dict[str, Any]]:
    """No carry-forward from an older success, no substitution of current master fields."""
    h = security_risk_flag_history.c
    # Check existence independently of the usual PIT join. An invisible period
    # must still prevent interpreting a missing row as the initial ordinary span.
    history = set(conn.scalars(select(h.code).where(h.code.in_(codes), h.valid_from <= day)))
    pending: dict[str, list[dict[str, Any]]] = {}
    for stock in stocks:
        code = stock["code"]
        source = EXCHANGE_LIST.get(stock["exchange"])
        stamp, fields = stock["master_as_of"], stock["field_sources"]
        if (
            code in codes and code not in history and source and stock["last_seen_on"] == prior
            and stock["master_source"] == "exchange" and stock["list_date_basis"] == "listing"
            and stock["listing_status"] == "listed" and stock["delist_date"] is None
            and stock["risk_flag"] is None and isinstance(fields, dict)
            and fields.get("risk_flag") in (None, "exchange")
            and fields.get("listing_status") in (None, "exchange")
            and fields.get("list_date") == "exchange"
            and stamp is not None and stamp.astimezone(BEIJING).date() < day
            and stamp <= stock["updated_at"] <= cutoff
        ):
            pending.setdefault(source, []).append(stock)

    result = {}
    for source, candidates in pending.items():
        verified = _verified_list(conn, root, prior, cutoff, source)
        if not verified:
            continue
        rows, proof = verified
        for stock in candidates:
            item = rows.get(stock["code"])
            if (
                item and item.board == stock["board"] and item.name == stock["name"]
                and item.list_date == stock["list_date"]
                and stock["master_as_of"] == dt.datetime.fromisoformat(proof["observed_at"])
            ):
                result[stock["code"]] = proof
    return result
