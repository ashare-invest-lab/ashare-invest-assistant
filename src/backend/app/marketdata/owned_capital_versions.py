"""Select a licence's point-in-time capital disclosure for each requested security."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from sqlalchemy import Connection, RowMapping, and_, func, inspect, or_, select

from app.db.tables.market import (
    financial_capital_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
)
from app.marketdata.daily_finality import BEIJING
from app.marketdata.financial_report_receipts import (
    CAPITAL_FIELD,
    REPORT_PERIODS,
    receipt_endpoints,
)
from app.marketdata.owned_financial_versions import (
    disclosure_amount,
    financial_receipt_valid,
    version_chain_valid,
)

if TYPE_CHECKING:
    from app.marketdata.owned_readers import ReadScope

_OPEN: Final = dt.time(9, 30)
_PIT_OPEN: Final = "next_trading_day(plrq) 09:30"


@dataclass(frozen=True)
class OwnedCapitalVersion:
    code: str
    licence_id: uuid.UUID
    change_date: dt.date
    announce_date: dt.date
    version_id: str
    revision: int
    first_seen_at: dt.datetime
    fetched_at: dt.datetime
    available_at: dt.datetime
    pit_basis: list[str]
    value: Decimal | None
    share_unit: str
    is_initial_backfill: bool
    is_restated: bool


def _quarter_deadline(change: dt.date, announce: dt.date) -> dt.date | None:
    quarter = (change.month, change.day)
    is_quarter = (quarter in REPORT_PERIODS) and (
        (announce == change) or ((announce.month, announce.day) in REPORT_PERIODS)
    )
    if not is_quarter:
        return None
    month, day = {(3, 31): (4, 30), (6, 30): (8, 31), (9, 30): (10, 31), (12, 31): (4, 30)}[quarter]
    return dt.date(change.year + (quarter == (12, 31)), month, day)


def _visible(
    row: RowMapping,
    calendar: Mapping[dt.date, bool],
    openings: Mapping[dt.date, dt.datetime],
) -> tuple[dt.datetime, list[str]] | None:
    announce_open = openings.get(row["announce_date"])
    if announce_open is None:
        return None
    latest = max(announce_open, row["reader_available_at"])
    basis = [_PIT_OPEN]
    if row["is_initial_backfill"]:
        basis.append("plrq_only")
        deadline = _quarter_deadline(row["change_date"], row["announce_date"])
        if deadline is not None:
            deadline_open = openings.get(deadline)
            if deadline_open is None:
                return None
            latest = max(latest, deadline_open)
            basis.append("capital_deadline")
    else:
        first_seen = row["first_seen_at"].astimezone(BEIJING)
        day = first_seen.date()
        same_open = dt.datetime.combine(day, _OPEN, BEIJING)
        first_open = (
            same_open if calendar.get(day) and first_seen <= same_open else openings.get(day)
        )
        if first_open is None:
            return None
        latest = max(latest, first_open)
    return latest, basis


def select_capital_versions(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    trade_date: dt.date,
    as_of: dt.datetime,
) -> dict[str, OwnedCapitalVersion]:
    """Keep the highest visible date and revision even when its evidence is unusable."""
    from app.marketdata.daily_snapshot import _calendar_dates
    from app.marketdata.owned_readers import _openings_from_calendar

    if scope.licence_id is None or not securities:
        return {}
    schema = inspect(conn)
    tables = financial_capital_versions, reader_ingest_receipts, reader_ingest_batches
    if not all(schema.has_table(table.name, schema=table.schema) for table in tables):
        return {}

    version, receipt, batch = tables
    v, r, b = version.c, receipt.c, batch.c
    predecessor = version.alias("capital_predecessor")
    p = predecessor.c
    local_day = as_of.astimezone(BEIJING).date()
    available = func.greatest(v.available_from, v.ingested_at, v.fetched_at, r.committed_at)
    stmt = (
        select(
            v.id,
            v.code,
            v.issuer_id,
            v.security_class,
            v.source_licence_id,
            v.change_date,
            v.announce_date,
            v.first_seen_at,
            v.fetched_at,
            v.revision,
            v.supersedes_id,
            v.is_initial_backfill,
            v.is_restated,
            v.share_unit,
            v.payload[CAPITAL_FIELD].astext.label("total_shares"),
            available.label("reader_available_at"),
            financial_receipt_valid(version, receipt, batch, receipt_endpoints("capital")).label(
                "valid_receipt"
            ),
            p.id.is_not(None).label("has_predecessor"),
        )
        .select_from(
            version.outerjoin(
                receipt,
                and_(
                    r.source == v.source,
                    r.source_licence_id == v.source_licence_id,
                    r.batch_id == v.batch_id,
                    r.receipt_id == v.receipt_id,
                ),
            )
            .outerjoin(
                batch,
                and_(
                    b.source == r.source,
                    b.source_licence_id == r.source_licence_id,
                    b.batch_id == r.batch_id,
                ),
            )
            .outerjoin(
                predecessor,
                and_(
                    p.id == v.supersedes_id,
                    p.source == v.source,
                    p.source_licence_id == v.source_licence_id,
                    p.issuer_id == v.issuer_id,
                    p.security_class == v.security_class,
                    p.change_date == v.change_date,
                    p.revision == v.revision - 1,
                ),
            )
        )
        .where(
            v.source == "mairui",
            v.source_licence_id == scope.licence_id,
            v.code.in_(securities),
            v.change_date <= min(trade_date, local_day),
            v.announce_date < local_day,
            v.first_seen_at <= v.fetched_at,
            v.fetched_at <= v.ingested_at,
            v.ingested_at <= v.available_from,
            or_(v.source_published_at.is_(None), v.source_published_at <= v.available_from),
            available <= as_of,
        )
        .order_by(v.change_date.desc(), v.revision.desc())
    )
    rows = conn.execute(stmt).mappings().all()
    if not rows:
        return {}
    dates = {row["announce_date"] for row in rows}
    for row in rows:
        if row["is_initial_backfill"]:
            deadline = _quarter_deadline(row["change_date"], row["announce_date"])
            if deadline is not None:
                dates.add(deadline)
        else:
            dates.add(row["first_seen_at"].astimezone(BEIJING).date())
    calendar = _calendar_dates(conn, min(dates), local_day)
    openings = _openings_from_calendar(dates, local_day, calendar)

    result: dict[str, OwnedCapitalVersion] = {}
    identities: dict[str, tuple[str, str]] = {}
    for row in rows:
        code = row["code"]
        previous = result.get(code)
        if previous is not None and previous.change_date > row["change_date"]:
            continue
        visible = _visible(row, calendar, openings)
        if visible is None or visible[0] > as_of:
            continue
        identity = row["issuer_id"], row["security_class"]
        if previous is not None:
            if identities[code] != identity and previous.value is not None:
                result[code] = replace(previous, value=None)
            continue
        identities[code] = identity
        value = (
            disclosure_amount(row["total_shares"])
            if (row["valid_receipt"] and row["share_unit"] == "share" and version_chain_valid(row))
            else None
        )
        result[code] = OwnedCapitalVersion(
            code=code,
            licence_id=row["source_licence_id"],
            change_date=row["change_date"],
            announce_date=row["announce_date"],
            version_id=str(row["id"]),
            revision=row["revision"],
            first_seen_at=row["first_seen_at"],
            fetched_at=row["fetched_at"],
            available_at=visible[0],
            pit_basis=visible[1],
            value=value if value is not None and value > 0 else None,
            share_unit=row["share_unit"],
            is_initial_backfill=row["is_initial_backfill"],
            is_restated=row["is_restated"],
        )
    return result
