"""Read target-day listing eligibility from exchange coverage and status intervals."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass
from typing import Literal, TypedDict, cast

from sqlalchemy import Connection, and_, literal, or_, select, union

from app.db.tables.market import (
    master_runs,
    master_snapshots,
    securities,
    security_listing_status_history,
)
from app.master.sources import Exchange
from app.master.sync import BSE_OPENED

type PendingReason = Literal[
    "snapshot_uncovered",
    "listing_status_uncovered",
    "list_date_unknown",
    "bse_listing_date_unverified",
]

_LIST_SOURCES: dict[Exchange, str] = {
    "SH": "sse_list",
    "SZ": "szse_list",
    "BJ": "bse_list",
}


@dataclass(frozen=True)
class ListingPool:
    snapshot_covered: bool
    listed: tuple[str, ...]
    pending: dict[str, PendingReason]


class PoolCounts(TypedDict):
    snapshot_covered: bool
    listed: int
    pending: int
    pending_reasons: dict[PendingReason, int]


class ListingPreview(TypedDict):
    trade_date: str
    exchanges: dict[Exchange, PoolCounts]


def _covered_sources(conn: Connection, trade_date: dt.date) -> set[str]:
    snapshots = master_snapshots.c
    runs = master_runs.c
    sources = _LIST_SOURCES.values()
    snapshot_sources = select(snapshots.source).where(
        snapshots.trade_date == trade_date,
        snapshots.parse_status == "ok",
        snapshots.source.in_(sources),
    )
    # Same-payload snapshots may be reused across days. A completed source entry
    # in the run ledger keeps the earlier date's coverage explicit.
    run_sources = [
        select(literal(source)).where(
            select(runs.id)
            .where(
                runs.finished_at.is_not(None),
                runs.status.in_(("ok", "partial")),
                runs.stats["trade_date"].astext == trade_date.isoformat(),
                runs.stats["sources"][source]["status"].astext == "ok",
            )
            .exists()
        )
        for source in sources
    ]
    return set(conn.scalars(union(snapshot_sources, *run_sources)))


def read_listing_pools(conn: Connection, trade_date: dt.date) -> dict[Exchange, ListingPool]:
    """Return independent SH, SZ and BJ pools; unknown evidence stays pending."""
    covered = _covered_sources(conn, trade_date)
    active: dict[Exchange, list[str]] = {exchange: [] for exchange in _LIST_SOURCES}
    pending: dict[Exchange, dict[str, PendingReason]] = {exchange: {} for exchange in _LIST_SOURCES}
    security = securities.c
    history = security_listing_status_history.c
    rows = conn.execute(
        select(
            security.code,
            security.exchange,
            security.list_date,
            security.delist_date,
            history.listing_status,
        )
        .select_from(
            securities.outerjoin(
                security_listing_status_history,
                and_(
                    security.code == history.code,
                    history.valid_from <= trade_date,
                    or_(history.valid_until.is_(None), history.valid_until > trade_date),
                ),
            )
        )
        .where(security.type == "stock", security.exchange.in_(_LIST_SOURCES))
        .order_by(security.exchange, security.code)
    )
    for row in rows:
        exchange = cast(Exchange, row.exchange)
        issues = pending[exchange]
        if _LIST_SOURCES[exchange] not in covered:
            issues[row.code] = "snapshot_uncovered"
        elif row.listing_status is None:
            issues[row.code] = "listing_status_uncovered"
        elif row.list_date is None:
            issues[row.code] = "list_date_unknown"
        elif (
            row.listing_status == "listed"
            and row.list_date <= trade_date
            and (row.delist_date is None or row.delist_date > trade_date)
        ):
            # A Selected Layer date cannot establish pre-opening BSE membership.
            if exchange == "BJ" and trade_date < BSE_OPENED:
                issues[row.code] = "bse_listing_date_unverified"
            else:
                active[exchange].append(row.code)
    return {
        exchange: ListingPool(source in covered, tuple(active[exchange]), pending[exchange])
        for exchange, source in _LIST_SOURCES.items()
    }


def listing_preview(conn: Connection, trade_date: dt.date) -> ListingPreview:
    pools = read_listing_pools(conn, trade_date)
    return {
        "trade_date": trade_date.isoformat(),
        "exchanges": {
            exchange: {
                "snapshot_covered": pool.snapshot_covered,
                "listed": len(pool.listed),
                "pending": len(pool.pending),
                "pending_reasons": dict(Counter(pool.pending.values())),
            }
            for exchange, pool in pools.items()
        },
    }
