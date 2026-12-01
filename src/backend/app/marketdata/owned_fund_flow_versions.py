"""Read committed, normalized fund-flow versions for one licence."""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    Connection,
    Date,
    DateTime,
    Integer,
    Numeric,
    Uuid,
    and_,
    column,
    func,
    inspect,
    or_,
    select,
    table,
)
from sqlalchemy.exc import NoSuchTableError

from app.db.tables.market import trading_calendar
from app.marketdata.daily_finality import BEIJING

if TYPE_CHECKING:
    from app.marketdata.owned_readers import FlowWindow, FundFlowVersion, ReadScope

_UNITS = {
    "amount": "yuan",
    "main_net": "yuan",
    "super_large_net": "yuan",
    "large_net": "yuan",
    "medium_net": "yuan",
    "small_net": "yuan",
    "main_net_pct": "pct",
}
_VERSIONS = table(
    "fund_flow_versions",
    column("source"),
    column("source_licence_id", Uuid()),
    column("code"),
    column("trade_date", Date()),
    column("revision", Integer()),
    column("first_seen_at", DateTime(timezone=True)),
    column("fetched_at", DateTime(timezone=True)),
    column("ingested_at", DateTime(timezone=True)),
    column("available_at", DateTime(timezone=True)),
    column("source_published_at", DateTime(timezone=True)),
    column("batch_id", Uuid()),
    column("receipt_id", Uuid()),
    column("finality_receipt_id", Uuid()),
    column("is_final", Boolean()),
    column("is_suspended", Boolean()),
    *(column(name, Numeric()) for name in _UNITS),
    schema="market",
)
_RECEIPTS = table(
    "reader_ingest_receipts",
    column("source"),
    column("source_licence_id", Uuid()),
    column("batch_id", Uuid()),
    column("receipt_id", Uuid()),
    column("dataset"),
    column("received_at", DateTime(timezone=True)),
    column("committed_at", DateTime(timezone=True)),
    schema="market",
)


def select_fund_flow_versions(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FlowWindow,
) -> Sequence[FundFlowVersion]:
    from app.marketdata.owned_readers import FundFlowVersion, VersionValue

    if scope.licence_id is None or not securities:
        return ()
    schema = inspect(conn)
    for relation in (_VERSIONS, _RECEIPTS):
        try:
            columns = schema.get_columns(relation.name, schema=relation.schema)
        except NoSuchTableError:
            return ()
        if not set(relation.c.keys()).issubset(col["name"] for col in columns):
            return ()

    version, receipt = _VERSIONS.c, _RECEIPTS.c
    finality = _RECEIPTS.alias("finality")
    final_receipt = finality.c
    day = as_of.astimezone(BEIJING).date()
    end = min(day, window.end or day)
    local_close = func.timezone(BEIJING.key, version.trade_date + dt.time(15))
    published = func.greatest(
        version.available_at, receipt.committed_at, final_receipt.committed_at
    )
    stmt = (
        select(
            version.code,
            version.trade_date,
            version.revision,
            version.source_licence_id,
            version.first_seen_at,
            version.fetched_at,
            version.is_final,
            version.is_suspended,
            published.label("reader_available_at"),
            *(version[name] for name in _UNITS),
            func.row_number()
            .over(
                partition_by=(version.code, version.trade_date),
                order_by=(version.available_at.desc(), version.revision.desc()),
            )
            .label("position"),
        )
        .select_from(
            _VERSIONS.join(
                _RECEIPTS,
                and_(
                    receipt.source == version.source,
                    receipt.source_licence_id == version.source_licence_id,
                    receipt.batch_id == version.batch_id,
                    receipt.receipt_id == version.receipt_id,
                ),
            ).outerjoin(
                finality,
                and_(
                    version.is_final,
                    final_receipt.source == version.source,
                    final_receipt.source_licence_id == version.source_licence_id,
                    final_receipt.receipt_id == version.finality_receipt_id,
                    final_receipt.dataset == "fund_flow",
                ),
            )
        )
        .where(
            version.source == "mairui",
            version.source_licence_id == scope.licence_id,
            version.code.in_(securities),
            version.trade_date <= end,
            version.revision > 0,
            version.first_seen_at <= version.fetched_at,
            version.fetched_at >= local_close,
            version.fetched_at <= version.ingested_at,
            version.ingested_at <= version.available_at,
            version.available_at <= as_of,
            or_(
                version.source_published_at.is_(None),
                version.source_published_at <= version.available_at,
            ),
            receipt.dataset == "fund_flow",
            receipt.received_at == version.fetched_at,
            receipt.committed_at >= receipt.received_at,
            receipt.committed_at <= as_of,
            or_(
                version.is_final.is_(False),
                and_(
                    final_receipt.committed_at >= final_receipt.received_at,
                    final_receipt.committed_at <= as_of,
                ),
            ),
        )
    )
    if window.start is not None:
        stmt = stmt.where(version.trade_date >= window.start)
    else:
        cal = trading_calendar.c
        recent = select(cal.date).where(cal.is_open, cal.date <= end)
        stmt = stmt.where(
            version.trade_date.in_(recent.order_by(cal.date.desc()).limit(window.days or 60))
        )

    ranked = stmt.subquery()
    rows = conn.execute(select(ranked).where(ranked.c.position == 1)).mappings()
    results = []
    for row in rows:
        if not row["is_suspended"] and all(row[name] is None for name in _UNITS):
            continue
        # Keep version identity stable without publishing the licence or receipt IDs.
        identity = f"{scope.licence_id}:{row['code']}:{row['trade_date']}:{row['revision']}"
        results.append(
            FundFlowVersion(
                code=row["code"],
                licence_id=row["source_licence_id"],
                first_seen_at=row["first_seen_at"],
                fetched_at=row["fetched_at"],
                available_at=row["reader_available_at"],
                trade_date=row["trade_date"],
                version_id=hashlib.sha256(identity.encode()).hexdigest(),
                is_final=row["is_final"],
                is_suspended=row["is_suspended"],
                values={name: VersionValue(row[name], unit) for name, unit in _UNITS.items()},
            )
        )
    return results
