"""Read owned financial versions with a committed receipt and a verified unit."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    Connection,
    Date,
    DateTime,
    Integer,
    RowMapping,
    Uuid,
    and_,
    column,
    func,
    inspect,
    or_,
    select,
    table,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import NoSuchTableError

from app.marketdata.daily_finality import BEIJING
from app.schemas.enums import ReportPeriod

if TYPE_CHECKING:
    from app.marketdata.owned_readers import FinancialVersion, FinancialWindow, ReadScope

_VERSIONS = table(
    "financial_report_versions",
    column("source"),
    column("source_licence_id", Uuid()),
    column("id", Uuid()),
    column("issuer_id"),
    column("security_class"),
    column("code"),
    column("report_type"),
    column("period_end", Date()),
    column("report_period"),
    column("announce_date", Date()),
    column("first_seen_at", DateTime(timezone=True)),
    column("fetched_at", DateTime(timezone=True)),
    column("ingested_at", DateTime(timezone=True)),
    column("available_from", DateTime(timezone=True)),
    column("source_published_at", DateTime(timezone=True)),
    column("batch_id", Uuid()),
    column("receipt_id", Uuid()),
    column("revision", Integer()),
    column("is_restated", Boolean()),
    column("supersedes_id", Uuid()),
    column("currency"),
    column("amount_unit"),
    column("payload", JSONB()),
    schema="market",
)
_RECEIPTS = table(
    "reader_ingest_receipts",
    column("source"),
    column("source_licence_id", Uuid()),
    column("batch_id", Uuid()),
    column("receipt_id", Uuid()),
    column("dataset"),
    column("subject"),
    column("endpoint_template"),
    column("result"),
    column("raw_hash"),
    column("requested_at", DateTime(timezone=True)),
    column("window_start", Date()),
    column("window_end", Date()),
    column("received_at", DateTime(timezone=True)),
    column("committed_at", DateTime(timezone=True)),
    schema="market",
)

_BATCHES = table(
    "reader_ingest_batches",
    column("source"),
    column("source_licence_id", Uuid()),
    column("batch_id", Uuid()),
    column("dataset"),
    column("window_start", Date()),
    column("window_end", Date()),
    column("registered_at", DateTime(timezone=True)),
    schema="market",
)

# T-R18 F22 and feature_spec §7A.0 identify the HS income template and field.
_INCOME_ENDPOINTS = tuple(
    "/hsstock/financial/income/" + placeholder + suffix
    for placeholder in ("{code}", "{code.市场}", "{股票代码}")
    for suffix in ("", "/")
)


def _profit(row: RowMapping) -> Decimal | None:
    # The write contract verifies only the cumulative parent net profit mapping.
    # A new version with unknown units must clear the older value.
    raw = row["net_profit"]
    if row["currency"] != "CNY" or row["amount_unit"] != "yuan" or raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def select_financial_versions(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FinancialWindow,
) -> Sequence[FinancialVersion]:
    from app.marketdata.owned_readers import FinancialVersion, VersionValue, _financial_openings

    if scope.licence_id is None or not securities:
        return ()
    schema = inspect(conn)
    for relation in (_VERSIONS, _RECEIPTS, _BATCHES):
        try:
            columns = schema.get_columns(relation.name, schema=relation.schema)
        except NoSuchTableError:
            return ()
        if not set(relation.c.keys()).issubset({item["name"] for item in columns}):
            return ()

    version, receipt, batch = _VERSIONS.c, _RECEIPTS.c, _BATCHES.c
    prior_table = _VERSIONS.alias("superseded")
    prior = prior_table.c
    local_day = as_of.astimezone(BEIJING).date()
    available = func.greatest(
        version.available_from, version.ingested_at, version.fetched_at, receipt.committed_at
    ).label("reader_available_at")
    stmt = (
        select(
            version.id,
            version.code,
            version.source_licence_id,
            version.issuer_id,
            version.security_class,
            version.period_end,
            version.report_period,
            version.announce_date,
            version.first_seen_at,
            version.fetched_at,
            version.revision,
            version.is_restated,
            version.currency,
            version.amount_unit,
            version.payload["gsmgsyzzdjlr"].astext.label("net_profit"),
            and_(
                receipt.dataset == "financial_report",
                receipt.result == "ok",
                receipt.subject == version.code,
                version.code.op("~")(r"^[0-9]{6}\.(SH|SZ)$"),
                receipt.endpoint_template.in_(_INCOME_ENDPOINTS),
                receipt.raw_hash.op("~")("^[0-9A-Fa-f]{64}$"),
                batch.dataset == receipt.dataset,
                batch.registered_at <= receipt.requested_at,
                receipt.requested_at <= receipt.received_at,
                batch.window_start <= receipt.window_start,
                receipt.window_start <= receipt.window_end,
                receipt.window_end <= batch.window_end,
            ).label("income_receipt"),
            available,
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
            )
            .outerjoin(
                _BATCHES,
                and_(
                    batch.source == receipt.source,
                    batch.source_licence_id == receipt.source_licence_id,
                    batch.batch_id == receipt.batch_id,
                ),
            )
            .outerjoin(
                prior_table,
                and_(
                    prior.id == version.supersedes_id,
                    prior.source == version.source,
                    prior.source_licence_id == version.source_licence_id,
                    prior.issuer_id == version.issuer_id,
                    prior.security_class == version.security_class,
                    prior.report_type == version.report_type,
                    prior.period_end == version.period_end,
                    prior.revision < version.revision,
                ),
            )
        )
        .where(
            version.source == "mairui",
            version.source_licence_id == scope.licence_id,
            version.code.in_(securities),
            version.report_type == "income",
            version.report_period.in_(window.periods or tuple(ReportPeriod)),
            version.period_end <= min(window.period_end or local_day, local_day),
            version.period_end < version.announce_date,
            version.announce_date < local_day,
            version.revision > 0,
            version.first_seen_at <= version.fetched_at,
            version.fetched_at <= version.ingested_at,
            version.ingested_at <= version.available_from,
            version.available_from <= as_of,
            or_(
                version.source_published_at.is_(None),
                version.source_published_at <= version.available_from,
            ),
            receipt.received_at == version.fetched_at,
            receipt.committed_at >= receipt.received_at,
            receipt.committed_at <= as_of,
            # Missing chain evidence does not permit fallback to a superseded value.
            version.is_restated.is_not(None),
        )
        .add_columns(prior.id.is_not(None).label("has_predecessor"))
        .order_by(version.available_from.desc(), version.revision.desc())
    )
    rows = conn.execute(stmt).mappings().all()
    openings = _financial_openings(conn, {row["announce_date"] for row in rows}, as_of)
    # Keep the first eligible revision per identity after enforcing the announcement gate.
    periods: dict[tuple[str, dt.date], dict[tuple[str, str], RowMapping]] = defaultdict(dict)
    for row in rows:
        opening = openings.get(row["announce_date"])
        if opening is not None and opening <= as_of:
            periods[row["code"], row["period_end"]].setdefault(
                (row["issuer_id"], row["security_class"]), row
            )

    result = []
    for versions in periods.values():
        if len(versions) != 1:
            continue
        row = next(iter(versions.values()))
        # Reject after selecting the visible revision, so a bad correction
        # cannot bring back the superseded amount or disclose its own period.
        if not row["income_receipt"]:
            continue
        opening = openings[row["announce_date"]]
        value = _profit(row) if not row["is_restated"] or row["has_predecessor"] else None
        result.append(
            FinancialVersion(
                code=row["code"],
                licence_id=row["source_licence_id"],
                first_seen_at=row["first_seen_at"],
                fetched_at=row["fetched_at"],
                available_at=max(row["reader_available_at"], opening),
                version_id=str(row["id"]),
                period_end=row["period_end"],
                report_period=ReportPeriod(row["report_period"]),
                announce_date=row["announce_date"],
                is_restated=row["is_restated"],
                values={"net_profit": VersionValue(value, "yuan")},
            )
        )
    return result
