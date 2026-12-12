"""Owner-scoped PIT valuation of the five declared daily/quarterly features."""

from __future__ import annotations

import base64
import binascii
import calendar
import datetime as dt
import hashlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Final, Literal

from sqlalchemy import Connection, and_, or_, select

from app.config import get_settings
from app.db.tables.horizon import horizon_input_versions
from app.db.tables.market import (
    financial_report_versions,
    raw_payloads,
    reader_ingest_batches,
    reader_ingest_receipts,
    securities,
)
from app.db.tables.realtime import pipeline_runs
from app.features.horizon_adjust_identity import MAIRUI as MAIRUI_RIGHTS
from app.features.horizon_adjust_identity import version_intact
from app.features.horizon_adjust_publication import ReportCandidate, report_selection
from app.financial_basis import CDR_UNIT_SIGNOFF, load_share_classes, share_class_at, v5g_conditions
from app.marketdata.daily_finality import BEIJING, effective_daily_bars, final_at
from app.marketdata.financial_report_receipts import (
    REPORT_VALUE_FIELDS,
    ReportType,
    receipt_endpoints,
)
from app.marketdata.owned_capital_versions import OwnedCapitalVersion, select_capital_versions
from app.marketdata.owned_financial_versions import (
    disclosure_amount,
    financial_receipt_valid,
    select_financial_versions,
    version_chain_valid,
)
from app.marketdata.owned_readers import (
    FinancialVersion,
    FinancialWindow,
    ReadScope,
    VersionValue,
    _financial_openings,
)

PE: Final = "f.pe_ttm_pit"
ROE: Final = "f.roe_ttm_pit"
OCF: Final = "f.ocf_to_np_ttm_pit"
DEBT: Final = "f.debt_ratio_pit"
PB: Final = "f.pb_pit"
VALUATION_KEYS: Final = frozenset((PE, ROE, OCF, DEBT, PB))
PRICE_VALUATION_KEYS: Final = frozenset((PE, PB))
CALC_VERSION: Final = "valuation-pit-v1"
PIT_OPEN: Final = "next_trading_day(plrq) 09:30"
UNITS: Final = {PE: "times", ROE: "pct", OCF: "ratio", DEBT: "ratio", PB: "times"}
NULL_REASONS: Final = (
    "no_valid_bar",
    "share_change_pending",
    "a_share_only_capital",
    "no_visible_report",
    "pre_listing_equity",
    "pre_listing_capital",
    "unit_mismatch",
    "non_positive_earnings",
    "non_positive_equity",
    "no_capital_row",
    "ocf_missing",
    "component_missing",
    "data_conflict",
    "financial_sector_na",
)
_CURRENCY_KEYS: Final = frozenset(("currency", "currency_code", "bizhong", "bz", "币种"))
_UNIT_KEYS: Final = frozenset(
    ("unit", "amount_unit", "monetary_unit", "danwei", "dw", "单位", "金额单位")
)
_NON_CNY: Final = frozenset(
    (
        "usd",
        "美元",
        "hkd",
        "港元",
        "港币",
        "eur",
        "欧元",
        "jpy",
        "日元",
        "gbp",
        "英镑",
    )
)
_NON_YUAN: Final = frozenset(("千元", "万元", "百万元", "亿元"))
_LOG = logging.getLogger(__name__)

type CapitalScopeVerdict = Literal["includes_non_a", "a_share_only"]
type SectorKind = Literal["bank", "insurance", "non_bank_insurer"]
type Reports = dict[dt.date, FinancialVersion]


@dataclass(frozen=True)
class VerifiedSector:
    kind: SectorKind
    version_id: str
    receipt_id: str


@dataclass(frozen=True)
class VerifiedCdrUnit:
    unit_kind: Literal["cdr_units", "base_shares"]
    cdr_per_base_share: Decimal | None = None
    source_ref: str | None = None


@dataclass(frozen=True)
class Close:
    value: Decimal
    available_at: dt.datetime


@dataclass
class Calculation:
    period: dt.date
    reports: dict[str, FinancialVersion] = field(default_factory=dict)
    reasons: set[str] = field(default_factory=set)
    details: dict[str, Any] = field(default_factory=dict)
    value: Decimal | None = None


@dataclass
class Ttm:
    reports: dict[str, FinancialVersion] = field(default_factory=dict)
    fields: dict[str, str] = field(default_factory=dict)
    value: Decimal | None = None
    reasons: set[str] = field(default_factory=set)


@dataclass
class MarketCap:
    capital: OwnedCapitalVersion | None
    close: Close | None
    value: Decimal | None
    details: dict[str, Any]
    reasons: set[str]


def _shift_months(day: dt.date, months: int) -> dt.date:
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    month += 1
    return dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _load_share_classes() -> Mapping[str, Any]:
    try:
        return load_share_classes(get_settings().config_dir / "share_class_list.yaml")
    except (OSError, ValueError, KeyError, TypeError):
        return {"records": [], "sources": {}, "list_version": None}


def _verified_sector(proof: VerifiedSector | None) -> VerifiedSector | None:
    if (
        proof is None
        or proof.kind not in ("bank", "insurance", "non_bank_insurer")
        or not proof.version_id.strip()
        or not proof.receipt_id.strip()
    ):
        return None
    return proof


def _metadata_mismatch(payload: object, depth: int = 0) -> bool:
    if not isinstance(payload, dict) or depth > 8:
        return False
    for name, value in payload.items():
        key = name.strip().lower()
        if isinstance(value, str):
            normalized = value.strip().lower()
            if (key in _CURRENCY_KEYS and normalized in _NON_CNY) or (
                key in _UNIT_KEYS and normalized in _NON_YUAN
            ):
                return True
        if key in {"metadata", "meta"} and _metadata_mismatch(value, depth + 1):
            return True
    return False


def _archived_metadata(raw_b64: str | None, digest: str, observation: str) -> bool:
    if raw_b64 is None:
        return False
    try:
        response = base64.b64decode(raw_b64, validate=True)
        if hashlib.sha256(response).hexdigest() != digest:
            return False
        rows = json.loads(response)
        position = int(observation.rsplit(":", 1)[-1])
        return (
            isinstance(rows, list)
            and 0 <= position < len(rows)
            and (_metadata_mismatch(rows[position]))
        )
    except (ValueError, TypeError, binascii.Error, UnicodeError, RecursionError):
        return False


def _financial_checks(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    versions: Sequence[FinancialVersion],
) -> set[str]:
    """Use explicit currency or unit evidence; quantities never imply a unit."""
    if not versions:
        return set()
    bad = {
        item.version_id
        for item in versions
        if item.currency not in (None, "CNY") or item.amount_unit not in (None, "yuan")
    }
    v, r, raw = financial_report_versions.c, reader_ingest_receipts.c, raw_payloads.c
    request = raw.body["request"]
    rows = conn.execute(
        select(
            v.id,
            v.payload,
            v.observation_key,
            r.raw_hash,
            raw.body["content_base64"].astext,
        )
        .select_from(
            financial_report_versions.join(
                reader_ingest_receipts,
                and_(
                    r.source == v.source,
                    r.source_licence_id == v.source_licence_id,
                    r.batch_id == v.batch_id,
                    r.receipt_id == v.receipt_id,
                ),
            ).outerjoin(
                raw_payloads,
                and_(
                    raw.body_hash == r.raw_hash,
                    raw.fetched_at == r.received_at,
                    raw.status == "ok",
                    raw.endpoint == r.endpoint_template + "/",
                    request["source"].astext == "mairui",
                    request["owner"].astext == str(owner),
                    request["licence"].astext == str(licence),
                    request["code"].astext == v.code,
                ),
            )
        )
        .where(
            v.source == "mairui",
            v.source_licence_id == licence,
            v.id.in_({uuid.UUID(item.version_id) for item in versions}),
        )
    )
    for ident, payload, observation, digest, encoded in rows:
        if _metadata_mismatch(payload) or _archived_metadata(encoded, digest, observation):
            bad.add(str(ident))
    return bad


def _tie_break_reports(
    conn: Connection,
    licence: uuid.UUID,
    reports: Sequence[FinancialVersion],
    kind: ReportType,
    cutoff: dt.datetime,
) -> tuple[list[FinancialVersion], set[str]]:
    """Resolve equal publication times with the row's acquisition evidence."""
    if not reports:
        return [], set()
    v, r, b = financial_report_versions.c, reader_ingest_receipts.c, reader_ingest_batches.c
    predecessor = financial_report_versions.alias("valuation_predecessor")
    p = predecessor.c
    available = v.available_from
    fields = REPORT_VALUE_FIELDS[kind]
    rows = (
        conn.execute(
            select(
                v.id,
                v.code,
                v.period_end,
                v.announce_date,
                v.first_seen_at,
                v.fetched_at,
                v.revision,
                v.supersedes_id,
                v.is_restated,
                v.currency,
                v.amount_unit,
                v.accounting_basis_id,
                v.consolidation_scope_basis,
                v.restatement_chain_id,
                v.available_from,
                r.committed_at,
                p.id.is_not(None).label("has_predecessor"),
                *(v.payload[raw].astext.label(label) for label, raw in fields),
            )
            .select_from(
                financial_report_versions.join(
                    reader_ingest_receipts,
                    and_(
                        r.source == v.source,
                        r.source_licence_id == v.source_licence_id,
                        r.batch_id == v.batch_id,
                        r.receipt_id == v.receipt_id,
                    ),
                )
                .join(
                    reader_ingest_batches,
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
                        p.report_type == v.report_type,
                        p.period_end == v.period_end,
                        p.revision == v.revision - 1,
                    ),
                )
            )
            .where(
                v.source == "mairui",
                v.source_licence_id == licence,
                v.report_type == kind,
                v.code.in_({row.code for row in reports}),
                v.period_end.in_({row.period_end for row in reports}),
                v.announce_date > v.period_end,
                available <= cutoff,
                r.committed_at <= cutoff,
                financial_receipt_valid(
                    financial_report_versions,
                    reader_ingest_receipts,
                    reader_ingest_batches,
                    receipt_endpoints(kind),
                ),
            )
        )
        .mappings()
        .all()
    )
    openings = _financial_openings(conn, {row.announce_date for row in rows}, cutoff)
    selected = {(row.code, row.period_end): row for row in reports}
    comparable: dict[tuple[str, dt.date], list[FinancialVersion]] = defaultdict(list)
    for raw in rows:
        key = raw.code, raw.period_end
        chosen, opening = selected.get(key), openings.get(raw.announce_date)
        if chosen is None or opening is None or str(raw.id) == chosen.version_id:
            continue
        visible = max(raw.available_from, raw.committed_at, opening)
        if visible != chosen.available_at or not version_chain_valid(raw):
            continue
        comparable[key].append(
            FinancialVersion(
                code=raw.code,
                licence_id=licence,
                period_end=raw.period_end,
                report_period=chosen.report_period,
                announce_date=raw.announce_date,
                first_seen_at=raw.first_seen_at,
                fetched_at=raw.fetched_at,
                available_at=visible,
                version_id=str(raw.id),
                is_restated=raw.is_restated,
                currency=raw.currency,
                amount_unit=raw.amount_unit,
                accounting_basis_id=raw.accounting_basis_id,
                consolidation_scope_basis=raw.consolidation_scope_basis,
                restatement_chain_id=raw.restatement_chain_id,
                values={
                    label: VersionValue(disclosure_amount(raw[label]), "yuan")
                    for label, _ in fields
                },
            )
        )
    conflicts: set[str] = set()
    for key, tied in comparable.items():
        chosen = selected[key]
        latest = max(row.first_seen_at for row in (*tied, chosen))
        preferred = [row for row in (chosen, *tied) if row.first_seen_at == latest]
        selected[key] = preferred[0]
        if len({tuple(row.values[label].value for label, _ in fields) for row in preferred}) > 1:
            conflicts.add(preferred[0].version_id)
    return list(selected.values()), conflicts


def _committed_datasets(
    conn: Connection,
    licence: uuid.UUID,
    codes: Sequence[str],
    cutoff: dt.datetime,
) -> dict[str, set[str]]:
    receipt = reader_ingest_receipts.c
    kinds: tuple[Literal["income", "balance", "cashflow", "capital"], ...] = (
        "income",
        "balance",
        "cashflow",
        "capital",
    )
    endpoints = {endpoint: kind for kind in kinds for endpoint in receipt_endpoints(kind)}
    result: dict[str, set[str]] = defaultdict(set)
    for code, endpoint in conn.execute(
        select(receipt.subject, receipt.endpoint_template)
        .where(
            receipt.source == "mairui",
            receipt.source_licence_id == licence,
            receipt.dataset == "financial_report",
            receipt.subject.in_(codes),
            receipt.result == "ok",
            receipt.endpoint_template.in_(endpoints),
            receipt.received_at >= receipt.requested_at,
            receipt.committed_at >= receipt.received_at,
            receipt.committed_at <= cutoff,
        )
        .distinct()
    ):
        result[code].add(endpoints[endpoint])
    return result


def _share_changes(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    codes: Sequence[str],
    day: dt.date,
    cutoff: dt.datetime,
    candidates: Sequence[ReportCandidate] | None,
) -> dict[str, tuple[dt.date, ...]]:
    if candidates is None:
        candidates, _ = report_selection(conn, owner, licence, codes, day, cutoff)
    covered: dict[str, list[dt.date]] = {}
    deps: dict[uuid.UUID, str] = {}
    for candidate in candidates:
        row = candidate.row
        if (
            candidate.branches != 1
            or not row.mairui
            or row.publication_id is None
            or row.publication_at is None
            or row.publication_at > cutoff
            or row.data_date > day
            or row.user_id != owner
            or row.licence_id != licence
            or row.code not in codes
        ):
            continue
        if version_intact(row):
            covered.setdefault(row.code, [])
            deps.update((dep, row.code) for dep in row.dependency_ids)
    if deps:
        d = horizon_input_versions.c
        for row in conn.execute(
            select(horizon_input_versions).where(
                d.id.in_(deps),
                d.user_id == owner,
                d.licence_id == licence,
                d.source == MAIRUI_RIGHTS,
                d.scope == "per_licence",
                d.kind == "ex_rights",
                d.available_at <= cutoff,
                d.data_date <= day,
            )
        ).mappings():
            if (
                deps[row.id] == row.code
                and version_intact(row)
                and row.payload.get("retracted") is not True
                and row.payload.get("ex_date") == row.data_date.isoformat()
                and (bonus := disclosure_amount(row.payload.get("bonus_ratio"))) is not None
                and bonus > 0
            ):
                covered[row.code].append(row.data_date)
    return {code: tuple(sorted(set(days))) for code, days in covered.items()}


def _closes(
    conn: Connection,
    owner: uuid.UUID,
    licence: uuid.UUID,
    codes: Sequence[str],
    day: dt.date,
    cutoff: dt.datetime,
) -> dict[str, Close]:
    runs = pipeline_runs.c
    known_conflicts: set[str] = set()
    for stats in conn.scalars(
        select(runs.stats).where(
            runs.kind == "daily_batch",
            runs.step == "daily_bars.fetch",
            runs.run_date == day,
            runs.finished_at <= cutoff,
            runs.stats["user_id"].astext == str(owner),
        )
    ):
        for issue in stats.get("issues", []) if isinstance(stats, dict) else []:
            if isinstance(issue, str) and issue.startswith("daily_bar_conflict:"):
                parts = issue.split(":")
                if len(parts) == 2 or parts[-1] == str(day):
                    known_conflicts.add(parts[1])
    b = effective_daily_bars(conn, cutoff).c
    rows = conn.execute(
        select(b.code, b.close, b.fetched_at).where(
            b.code.in_(codes),
            b.trade_date == day,
            b.adj_type == "none",
            b.source == "mairui",
            b.source_licence_id == licence,
            b.fetched_at >= final_at(day),
            b.fetched_at <= cutoff,
            b.is_suspended.is_(False),
            b.open > 0,
            b.close > 0,
            b.low > 0,
            b.low <= b.close,
            b.high >= b.close,
            b.open.between(b.low, b.high),
            or_(b.volume.is_(None), b.volume > 0),
        )
    )
    return {code: Close(value, seen) for code, value, seen in rows if code not in known_conflicts}


def _ttm(by_period: Reports, period: dt.date, kind: Literal["income", "cashflow"]) -> Ttm:
    result = Ttm()
    legs: tuple[tuple[str, dt.date], ...]
    if period.month == 12:
        legs = (("FY(y)", period),)
    else:
        legs = (
            ("YTD(y,q)", period),
            ("FY(y-1)", dt.date(period.year - 1, 12, 31)),
            ("YTD(y-1,q)", period.replace(year=period.year - 1)),
        )
    values: list[Decimal] = []
    for label, date in legs:
        version = by_period.get(date)
        if version is None:
            continue
        result.reports[f"{kind}.{label}"] = version
        if kind == "income":
            value = version.values["net_profit"].value
        else:
            key = "ocf_subtotal" if version.values["ocf_subtotal"].value is not None else "ocf_net"
            value = version.values[key].value
            if value is not None:
                result.fields[label] = "jyhdcsdxjlxj" if key == "ocf_subtotal" else "jyhdcsdxjlje"
        if value is not None:
            values.append(value)
    if len(values) != len(legs):
        result.reasons.add("ocf_missing" if kind == "cashflow" else "component_missing")
    elif len(values) == 1:
        result.value = values[0]
    else:
        result.value = values[0] + values[1] - values[2]
    for column in ("accounting_basis_id", "consolidation_scope_basis"):
        if len({value for row in result.reports.values() if (value := getattr(row, column))}) > 1:
            result.reasons.add("data_conflict")
    return result


def _equity(calculation: Calculation, by_period: Reports, listed: dt.date | None) -> Decimal | None:
    row = by_period.get(calculation.period)
    if listed is not None and calculation.period < listed:
        calculation.reasons.add("pre_listing_equity")
    if row is None:
        calculation.reasons.add("component_missing")
        return None
    calculation.reports["equity.P"] = row
    amount = row.values["parent_equity"].value
    if amount is None:
        calculation.reasons.add("component_missing")
    elif amount <= 0:
        calculation.reasons.add("non_positive_equity")
    return amount


def _roe_equity(
    calculation: Calculation,
    by_period: Reports,
    listed: dt.date | None,
) -> Decimal | None:
    current = _equity(calculation, by_period, listed)
    prior_period = calculation.period.replace(year=calculation.period.year - 1)
    prior = by_period.get(prior_period)
    if listed is not None and prior_period < listed:
        reason = "p4_pre_listing"
    elif prior is None:
        reason = "p4_missing"
    else:
        calculation.reports["equity.P-4"] = prior
        prior_amount = prior.values["parent_equity"].value
        if prior_amount is None:
            reason = "p4_missing"
        elif prior_amount <= 0:
            reason = "p4_non_positive"
        else:
            calculation.details["roe_basis"] = "avg_p_p4"
            return (current + prior_amount) / 2 if current is not None else None
    calculation.details.update(roe_basis="single_period", single_period_reason=reason)
    return current


def _report_period(
    key: str,
    period: dt.date,
    reports: Mapping[ReportType, Reports],
    *,
    code: str,
    listed: dt.date | None,
) -> Calculation:
    calculation = Calculation(period)
    balances = reports["balance"]
    if key == PB:
        calculation.value = _equity(calculation, balances, listed)
        return calculation
    if key == DEBT:
        row = balances[period]
        calculation.reports["balance.P"] = row
        debt, assets = row.values["total_liabilities"].value, row.values["total_assets"].value
        if assets is not None and assets <= 0:
            _LOG.warning(
                "data_quality",
                extra={
                    "feature_key": DEBT,
                    "security_code": code,
                    "period": str(period),
                    "issue": "non_positive_assets",
                },
            )
        if debt is None or assets is None or assets <= 0:
            calculation.reasons.add("component_missing")
        else:
            calculation.value = debt / assets
        return calculation

    profit = _ttm(reports["income"], period, "income")
    calculation.reports.update(profit.reports)
    calculation.reasons.update(profit.reasons)
    if key != ROE and profit.value is not None and profit.value <= 0:
        calculation.reasons.add("non_positive_earnings")
    if key == PE:
        calculation.value = profit.value
    elif key == ROE:
        equity = _roe_equity(calculation, balances, listed)
        if profit.value is not None and equity is not None and equity > 0:
            calculation.value = profit.value / equity * 100
    else:
        flow = _ttm(reports["cashflow"], period, "cashflow")
        calculation.reports.update(flow.reports)
        calculation.reasons.update(flow.reasons)
        calculation.details["ocf_field"] = flow.fields
        if flow.value is not None and profit.value is not None and profit.value > 0:
            calculation.value = flow.value / profit.value
    return calculation


def _choose_period(
    key: str,
    reports: Mapping[ReportType, Reports],
    floor: dt.date,
    *,
    code: str,
    listed: dt.date | None,
    unit_mismatches: set[str],
    conflicts: set[str],
) -> Calculation | None:
    primary: ReportType = "balance" if key in {DEBT, PB} else "income"
    dates = sorted(reports[primary], reverse=True)
    if not dates:
        return None
    first_failed = None
    for skipped, period in enumerate(dates):
        if period < floor:
            break
        calculation = _report_period(key, period, reports, code=code, listed=listed)
        if any(row.version_id in unit_mismatches for row in calculation.reports.values()):
            calculation.reasons.add("unit_mismatch")
        if any(row.version_id in conflicts for row in calculation.reports.values()):
            calculation.reasons.add("data_conflict")
        if (
            key in {PB, DEBT}
            or calculation.reasons - {"ocf_missing", "component_missing"}
            or (not calculation.reasons)
        ):
            if skipped:
                calculation.details.update(fallback=True, fallback_periods_skipped=skipped)
            return calculation
        if first_failed is None:
            first_failed = calculation
    if first_failed is not None:
        return first_failed
    witness = reports[primary][dates[0]]
    return Calculation(
        witness.period_end,
        {f"{primary}.last_visible": witness},
        {"no_visible_report"},
        {"fallback": "exhausted"},
    )


def _market_cap(
    code: str,
    day: dt.date,
    security_type: str,
    listed: dt.date | None,
    close: Close | None,
    capital: OwnedCapitalVersion | None,
    changes: tuple[dt.date, ...] | None,
    classes: Mapping[str, Any],
    cap_scope: CapitalScopeVerdict | None,
    cdr: VerifiedCdrUnit | None,
) -> MarketCap:
    share_class = share_class_at(classes, code, str(day))
    member = share_class["member"]
    pending: list[str] = []
    reasons: set[str] = set()
    details: dict[str, Any] = {
        "mcap_basis": "a_price_total_shares",
        "share_change_check": "unavailable" if changes is None else "checked",
        "share_class_check": share_class["share_class_check"],
        "share_class_list_version": share_class["share_class_list_version"],
    }
    if member:
        details["share_class_list"] = member
    if cap_scope is not None:
        details["capital_scope_verdict"] = cap_scope
    if cap_scope == "a_share_only" and (
        member or share_class["share_class_check"] == "unavailable"
    ):
        reasons.add("a_share_only_capital")
    if member and (
        cap_scope is None
        or (cap_scope == "includes_non_a" and not all(v5g_conditions(classes, {}).values()))
    ):
        pending.append("non_a_share_capital")

    multiplier = Decimal(1)
    if security_type == "cdr":
        signoff = CDR_UNIT_SIGNOFF.get(code.split(".")[0])
        if cdr is not None and cdr.unit_kind == "cdr_units" and signoff:
            details.update(cdr_unit_verdict="cdr_units", cdr_unit_signoff=signoff)
        elif cdr is not None and cdr.unit_kind == "base_shares":
            details["cdr_unit_verdict"] = "base_shares"
            ratio, source = cdr.cdr_per_base_share, cdr.source_ref
            if (
                ratio is None
                or not ratio.is_finite()
                or ratio <= 0
                or not source
                or not source.strip()
            ):
                reasons.add("unit_mismatch")
            else:
                multiplier = ratio
                details.update(cdr_per_base_share=str(ratio), cdr_ratio_source=source)
        else:
            details["cdr_unit_verdict"] = "unverified"
            pending.append("cdr_unit")
    if pending:
        details["verify_pending"] = pending
    if close is None:
        reasons.add("no_valid_bar")
    else:
        details.update(close_raw=str(close.value), price_date=str(day))
    if capital is None or capital.value is None or capital.value <= 0:
        reasons.add("no_capital_row")
    if capital is not None:
        details.update(zgb_bdrq=str(capital.change_date), zgb_plrq=str(capital.announce_date))
        if capital.share_unit != "share":
            reasons.add("unit_mismatch")
        if listed is not None and capital.change_date < listed:
            reasons.add("pre_listing_capital")
        if changes and capital.change_date < max(changes):
            reasons.add("share_change_pending")
    total = None
    if not reasons and close is not None and capital is not None and capital.value is not None:
        total = close.value * capital.value * multiplier
        details.update(zgb=str(capital.value), mcap=str(total))
    return MarketCap(capital, close, total, details, reasons)


def _scalar(
    key: str,
    calculation: Calculation,
    day: dt.date,
    licence: uuid.UUID,
    *,
    market: MarketCap | None = None,
    sector: VerifiedSector | None = None,
) -> dict[str, Any] | None:
    reports = tuple(row for row in calculation.reports.values() if row.announce_date is not None)
    if not reports:
        return None
    when = max(row.available_at for row in reports)
    first_seen = max(row.first_seen_at for row in reports)
    announce = max(row.announce_date for row in reports if row.announce_date is not None)
    components = {name: row.version_id for name, row in calculation.reports.items()}
    reasons = set(calculation.reasons)
    basis = dict(calculation.details)
    tags = [PIT_OPEN]
    capital_at = price_at = None
    value = calculation.value
    if sector is not None and key in {ROE, DEBT, PB}:
        basis["sector_evidence"] = {
            "version_id": sector.version_id,
            "receipt_id": sector.receipt_id,
        }
        if sector.kind in {"bank", "insurance"}:
            if key == DEBT:
                reasons.add("financial_sector_na")
            else:
                tags.append(f"{sector.kind}_balance")
    if market is not None:
        reasons.update(market.reasons)
        basis.update(market.details)
        if market.capital is not None:
            capital = market.capital
            components["capital"] = capital.version_id
            tags.extend(capital.pit_basis)
            capital_at = capital.available_at
            first_seen = max(first_seen, capital.first_seen_at)
            announce = max(announce, capital.announce_date)
        if market.close is not None:
            price_at = market.close.available_at
            basis["price_licence_id"] = str(licence)
        if not reasons and market.value is not None and value is not None and value > 0:
            value = market.value / value
    available = max(when, capital_at or when)
    basis.update(
        period=str(calculation.period),
        plrq=str(announce),
        versions=list(dict.fromkeys(components.values())),
        component_versions=components,
        pit_basis=list(dict.fromkeys(tags)),
        calc_version=CALC_VERSION,
        first_seen_at=first_seen.isoformat(),
        available_from=available.isoformat(),
        financial_available_from=when.isoformat(),
        capital_available_from=capital_at.isoformat() if capital_at else None,
        price_available_from=price_at.isoformat() if price_at else None,
    )
    reason = next((reason for reason in NULL_REASONS if reason in reasons), None)
    if reason is not None:
        basis["null_reason"] = reason
        value = None
    precision = Decimal("0.0001") if key in {OCF, DEBT} else Decimal("0.01")
    return {
        "feature_key": key,
        "key": key,
        "unit": UNITS[key],
        "date": str(day),
        "value": None
        if value is None
        else format(value.quantize(precision, rounding=ROUND_HALF_UP), "f"),
        "available_at": max(available, price_at or available).isoformat(),
        "basis": basis,
    }


def _load_reports(
    conn: Connection,
    scope: ReadScope,
    codes: Sequence[str],
    kind: ReportType,
    cutoff: dt.datetime,
) -> tuple[dict[str, Reports], set[str]]:
    assert scope.licence_id is not None  # noqa: S101 - only called under a resolved licence
    versions = select_financial_versions(
        conn, scope, codes, as_of=cutoff, window=FinancialWindow(), report_type=kind
    )
    selected, conflicts = _tie_break_reports(conn, scope.licence_id, versions, kind, cutoff)
    by_code: dict[str, Reports] = defaultdict(dict)
    for item in selected:
        by_code[item.code][item.period_end] = item
    return by_code, conflicts


def latest_valuation_scalars(
    conn: Connection,
    owner: uuid.UUID,
    licence_id: uuid.UUID | None,
    codes: Sequence[str],
    *,
    trade_date: dt.date,
    as_of: dt.datetime,
    price_cutoff: dt.datetime,
    checked_at: dt.datetime | None = None,
    post_close_bar_recovery: bool = False,
    verified_sectors: Mapping[str, VerifiedSector] | None = None,
    capital_scope_verdict: CapitalScopeVerdict | None = None,
    cdr_proofs: Mapping[str, VerifiedCdrUnit] | None = None,
    resolved_scope: ReadScope | None = None,
    published_candidates: Sequence[ReportCandidate] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Derive the five scalars, reusing the builder's pinned licence and S2 evidence."""
    from app.marketdata.daily_snapshot import (
        active_licence_id,
        report_bar_cutoff,
        same_day_bar_cutoff,
    )

    checked_at = checked_at or price_cutoff
    if licence_id is None or not codes:
        return {}
    scope = ReadScope(owner, licence_id, checked_at)
    if resolved_scope is None:
        if active_licence_id(conn, owner, checked_at) != licence_id:
            return {}
    elif resolved_scope != scope:
        return {}
    cutoff = report_bar_cutoff(trade_date, as_of)
    price_cutoff = min(
        price_cutoff,
        same_day_bar_cutoff(
            trade_date,
            checked_at,
            post_close_bar_recovery=post_close_bar_recovery,
        ),
    )
    evidence = _committed_datasets(conn, licence_id, codes, cutoff)
    if not evidence:
        return {}
    kinds: tuple[ReportType, ...] = ("income", "balance", "cashflow")
    reports = {}
    conflicts: set[str] = set()
    for kind in kinds:
        reports[kind], bad = _load_reports(conn, scope, codes, kind, cutoff)
        conflicts.update(bad)
    opening = min(cutoff, dt.datetime.combine(trade_date, dt.time(9, 30), BEIJING))
    opening_reports, opening_conflicts = _load_reports(conn, scope, codes, "income", opening)
    conflicts.update(opening_conflicts)
    selected = [
        row
        for by_code in (*reports.values(), opening_reports)
        for by_period in by_code.values()
        for row in by_period.values()
    ]
    mismatch = _financial_checks(conn, owner, licence_id, selected)

    priced = [code for code in codes if "capital" in evidence.get(code, set())]
    prices = _closes(conn, owner, licence_id, priced, trade_date, price_cutoff) if priced else {}
    capital = select_capital_versions(conn, scope, priced, trade_date=trade_date, as_of=cutoff)
    changes = (
        _share_changes(conn, owner, licence_id, priced, trade_date, cutoff, published_candidates)
        if priced
        else {}
    )
    classes = _load_share_classes() if priced else {}
    security = securities.c
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    floor = _shift_months(trade_date, -15)
    listing = conn.execute(
        select(security.code, security.type, security.list_date).where(security.code.in_(codes))
    ).all()
    with localcontext() as context:
        context.prec = 60
        for code, security_type, listed in listing:
            sector = _verified_sector((verified_sectors or {}).get(code))
            known = evidence.get(code, set())
            by_kind: dict[ReportType, Reports] = {
                kind: reports[kind].get(code, {}) for kind in kinds
            }
            entries = (
                (PE, {"income", "capital"}),
                (ROE, {"income", "balance"}),
                (OCF, {"income", "cashflow"}),
                (DEBT, {"balance"}),
                (PB, {"balance", "capital"}),
            )
            market = (
                _market_cap(
                    code,
                    trade_date,
                    security_type,
                    listed,
                    prices.get(code),
                    capital.get(code),
                    changes.get(code),
                    classes,
                    capital_scope_verdict,
                    (cdr_proofs or {}).get(code),
                )
                if code in priced
                else None
            )
            for key, needed in entries:
                if not needed <= known or (key in {ROE, DEBT, PB} and sector is None):
                    continue
                sources = (
                    by_kind if key != PE else by_kind | {"income": opening_reports.get(code, {})}
                )
                calculation = _choose_period(
                    key,
                    sources,
                    floor,
                    code=code,
                    listed=listed,
                    unit_mismatches=mismatch,
                    conflicts=conflicts,
                )
                if calculation is not None:
                    scalar = _scalar(
                        key,
                        calculation,
                        trade_date,
                        licence_id,
                        sector=sector,
                        market=market if key in PRICE_VALUATION_KEYS else None,
                    )
                    if scalar is not None:
                        result[code].append(scalar)
    return dict(result)
