"""Read owned financial versions with a committed receipt and a verified unit."""

from __future__ import annotations

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal, InvalidOperation, localcontext
from typing import TYPE_CHECKING, Any, Final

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
from sqlalchemy.exc import NoInspectionAvailable, NoSuchTableError
from sqlalchemy.sql import ColumnElement, FromClause

from app.marketdata.daily_finality import BEIJING
from app.marketdata.financial_report_receipts import (
    REPORT_VALUE_FIELDS,
    ReportType,
    receipt_endpoints,
)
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
    column("accounting_basis_id"),
    column("consolidation_scope_basis"),
    column("restatement_chain_id"),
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

#: The daily-report feature derived here, with the unit its catalog entry declares.
NP_YOY_KEY: Final = "f.np_yoy_latest"
NP_YOY_UNIT: Final = "pct"
#: The provenance this feature's PIT rule names; both periods have to be visible.
NP_YOY_PIT_BASIS: Final = "next_trading_day(plrq) 09:30"
NP_YOY_CALC_VERSION: Final = "np-yoy-pit-v1"
#: Significant digits of the ratio; it is never rounded to a shorter scale here.
_YOY_PRECISION: Final = 28


def disclosure_amount(raw: str | None) -> Decimal | None:
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def financial_receipt_valid(
    version: FromClause,
    receipt: FromClause,
    batch: FromClause,
    endpoints: frozenset[str],
) -> ColumnElement[bool]:
    v, r, b = version.c, receipt.c, batch.c
    return and_(
        r.dataset == "financial_report",
        r.result == "ok",
        r.subject == v.code,
        v.code.op("~")(r"^[0-9]{6}\.(SH|SZ)$"),
        r.endpoint_template.in_(endpoints),
        r.raw_hash.op("~")("^[0-9A-Fa-f]{64}$"),
        b.dataset == r.dataset,
        b.registered_at <= r.requested_at,
        r.requested_at <= r.received_at,
        r.received_at == v.fetched_at,
        r.committed_at >= r.received_at,
        b.window_start <= r.window_start,
        r.window_start <= r.window_end,
        r.window_end <= b.window_end,
    )


def version_chain_valid(row: RowMapping) -> bool:
    return bool(
        (row["revision"] == 1 and row["supersedes_id"] is None and not row["is_restated"])
        or (row["revision"] > 1 and row["has_predecessor"])
    )


def select_financial_versions(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FinancialWindow,
    report_type: ReportType = "income",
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
            version.supersedes_id,
            version.currency,
            version.amount_unit,
            version.accounting_basis_id,
            version.consolidation_scope_basis,
            version.restatement_chain_id,
            *(version.payload[field].astext.label(name)
              for name, field in REPORT_VALUE_FIELDS[report_type]),
            financial_receipt_valid(
                _VERSIONS, _RECEIPTS, _BATCHES, receipt_endpoints(report_type)
            ).label("valid_receipt"),
            available,
        )
        .select_from(
            _VERSIONS.outerjoin(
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
                    prior.revision == version.revision - 1,
                ),
            )
        )
        .where(
            version.source == "mairui",
            version.source_licence_id == scope.licence_id,
            version.code.in_(securities),
            version.report_type == report_type,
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
            available <= as_of,
        )
        .add_columns(prior.id.is_not(None).label("has_predecessor"))
        .order_by(version.available_from.desc(), version.revision.desc())
    )
    rows = conn.execute(stmt).mappings().all()
    openings = _financial_openings(conn, {row["announce_date"] for row in rows}, as_of)
    # Keep the highest eligible revision per identity in disclosure availability order.
    periods: dict[tuple[str, dt.date], dict[tuple[str, str], RowMapping]] = defaultdict(dict)
    for row in rows:
        opening = openings.get(row["announce_date"])
        if opening is not None and opening <= as_of:
            versions = periods[row["code"], row["period_end"]]
            identity = row["issuer_id"], row["security_class"]
            previous = versions.get(identity)
            if previous is None or row["revision"] > previous["revision"]:
                versions[identity] = row

    selected: list[tuple[RowMapping, dict[str, VersionValue], dt.datetime]] = []
    for versions in periods.values():
        if len(versions) != 1:
            continue
        row = next(iter(versions.values()))
        # Reject only after choosing the visible version, so bad evidence cannot revive an old one.
        if not row["valid_receipt"]:
            continue
        verified = (
            row["currency"] == "CNY" and row["amount_unit"] == "yuan"
            and version_chain_valid(row)
        )
        values = {
            key: VersionValue(disclosure_amount(row[key]) if verified else None, "yuan")
            for key, _ in REPORT_VALUE_FIELDS[report_type]
        }
        selected.append(
            (row, values, max(row["reader_available_at"], openings[row["announce_date"]]))
        )

    known = {
        (row["code"], row["period_end"], row["report_period"]): (
            values["net_profit"].value, available_at
        )
        for row, values, available_at in selected if report_type == "income"
    }
    result = []
    for row, values, available_at in selected:
        if report_type == "income" and (earlier := _prior_period(known, row)) is not None:
            value = values["net_profit"].value
            prior_value, prior_available_at = earlier
            if value is not None and prior_value is not None and prior_value > 0:
                values["net_profit_yoy_pct"] = VersionValue(
                    _yoy_pct(value, prior_value),
                    NP_YOY_UNIT,
                    dependency_available_at=(available_at, prior_available_at),
                )
        result.append(
            FinancialVersion(
                code=row["code"],
                licence_id=row["source_licence_id"],
                first_seen_at=row["first_seen_at"],
                fetched_at=row["fetched_at"],
                available_at=available_at,
                version_id=str(row["id"]),
                period_end=row["period_end"],
                report_period=ReportPeriod(row["report_period"]),
                announce_date=row["announce_date"],
                is_restated=row["is_restated"],
                currency=row["currency"],
                amount_unit=row["amount_unit"],
                accounting_basis_id=row["accounting_basis_id"],
                consolidation_scope_basis=row["consolidation_scope_basis"],
                restatement_chain_id=row["restatement_chain_id"],
                values=values,
            )
        )
    return result


def _prior_period(
    known: dict[tuple[str, dt.date, str], tuple[Decimal | None, dt.datetime]],
    row: RowMapping,
) -> tuple[Decimal | None, dt.datetime] | None:
    """The same security's, same report period's visible version one year earlier."""
    period_end = row["period_end"]
    try:
        prior_end = period_end.replace(year=period_end.year - 1)
    except ValueError:
        # 29 February has no same day a year earlier.
        return None
    return known.get((row["code"], prior_end, row["report_period"]))


def _yoy_pct(current: Decimal, prior: Decimal) -> Decimal:
    """Year-on-year change in percentage points, from a positive prior period."""
    with localcontext() as ctx:
        ctx.prec = _YOY_PRECISION
        return (current - prior) / prior * Decimal(100)


def _text(number: Decimal) -> str:
    fixed = format(number, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _prior_version(
    rows: Sequence[FinancialVersion], current: FinancialVersion
) -> FinancialVersion | None:
    """The visible version one year earlier that carries the same report period."""
    try:
        prior_end = current.period_end.replace(year=current.period_end.year - 1)
    except ValueError:
        return None
    for row in rows:
        if row.period_end == prior_end and row.report_period == current.report_period:
            return row
    return None


def _np_yoy_item(
    current: FinancialVersion, prior: FinancialVersion | None, day: dt.date
) -> dict[str, Any] | None:
    """One scalar item with its complete provenance, a null figure included."""
    current_np = current.values["net_profit"].value
    value: str | None = None
    null_reason: str | None = None
    if current_np is None:
        null_reason = "current_net_profit_unavailable"
    elif prior is None:
        null_reason = "prior_period_unavailable"
    else:
        prior_np = prior.values["net_profit"].value
        if prior_np is None or prior_np <= 0:
            null_reason = "prior_net_profit_not_positive"
        else:
            value = _text(_yoy_pct(current_np, prior_np))
    announce = current.announce_date
    first_seen = current.first_seen_at
    available = current.available_at
    if prior is not None:
        if prior.announce_date is not None and (
            announce is None or prior.announce_date > announce
        ):
            announce = prior.announce_date
        first_seen = max(first_seen, prior.first_seen_at)
        available = max(available, prior.available_at)
    if announce is None:
        # The reader never yields a version without its announcement day.
        return None
    basis: dict[str, Any] = {
        "period": current.period_end.isoformat(),
        "plrq": announce.isoformat(),
        "versions": [current.version_id] + ([prior.version_id] if prior is not None else []),
        "pit_basis": NP_YOY_PIT_BASIS,
        "calc_version": NP_YOY_CALC_VERSION,
        "first_seen_at": first_seen.isoformat(),
        "available_from": available.isoformat(),
    }
    if null_reason is not None:
        basis["null_reason"] = null_reason
    return {
        "feature_key": NP_YOY_KEY,
        "key": NP_YOY_KEY,
        "unit": NP_YOY_UNIT,
        "value": value,
        "date": day.isoformat(),
        "available_at": available.isoformat(),
        "basis": basis,
    }


def latest_np_yoy_scalars(
    conn: Connection,
    owner: uuid.UUID,
    licence_id: uuid.UUID | None,
    codes: Sequence[str],
    *,
    as_of: dt.datetime,
) -> dict[str, list[dict[str, Any]]]:
    """The owner's latest visible net-profit year-on-year figure for each security.

    Every item carries the seven provenance keys financial_pit verifies, also when the figure
    itself is null: a missing or non-positive prior period is then disclosed as an upstream
    null reason instead of an unproven receipt.
    """
    from app.marketdata.owned_readers import FinancialWindow, ReadScope

    if licence_id is None or not codes:
        return {}
    scope = ReadScope(owner, licence_id, as_of)
    try:
        versions = select_financial_versions(
            conn, scope, tuple(codes), as_of=as_of, window=FinancialWindow()
        )
    except NoInspectionAvailable:
        # A connection that cannot be inspected reads nothing, as a missing table does.
        return {}
    grouped: dict[str, list[FinancialVersion]] = {}
    for version in versions:
        grouped.setdefault(version.code, []).append(version)
    day = as_of.astimezone(BEIJING).date()
    scalars: dict[str, list[dict[str, Any]]] = {}
    for code, rows in grouped.items():
        current = max(rows, key=lambda row: row.period_end)
        item = _np_yoy_item(current, _prior_version(rows, current), day)
        if item is not None:
            scalars[code] = [item]
    return scalars
