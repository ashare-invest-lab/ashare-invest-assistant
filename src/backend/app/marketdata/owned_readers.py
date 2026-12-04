"""Owner-scoped local batch read contracts for HTTP and snapshot consumers.

Financial subset of G-BE-READERS-4 (PR #625, #626, #643), copied statement for statement. Only
the financial dataset is wired on main, so ``ReadWindow`` is the financial window alone and the
fund-flow, factor and announcement contracts stay with their own PRs.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Never, Protocol

from sqlalchemy import Connection

from app.marketdata.datasets import Dataset, dataset_identities, unavailable_reason
from app.marketdata.security_types import GAP_KEYS, dataset_gap_reason
from app.marketdata.subresource_read import SecurityIdentity
from app.schemas.enums import DataProvider, DataStatus, GapReason, ReportPeriod


@dataclass(frozen=True)
class ReadScope:
    user_id: uuid.UUID
    licence_id: uuid.UUID | None
    checked_at: dt.datetime

    @classmethod
    def for_owner(cls, conn: Connection, user_id: uuid.UUID, checked_at: dt.datetime) -> ReadScope:
        """Resolve current authorization independently of any historical data cutoff."""
        from app.marketdata.daily_snapshot import active_licence_id

        return cls(user_id, active_licence_id(conn, user_id, checked_at), checked_at)


@dataclass(frozen=True)
class FinancialWindow:
    periods: tuple[str, ...] = ()
    limit: int = 8
    period_end: dt.date | None = None
    comparison_periods: tuple[dt.date, ...] = ()


type ReadWindow = FinancialWindow


type Coverage = Literal["complete", "partial", "unavailable"]


@dataclass(frozen=True)
class ReadGap:
    key: str
    reason: GapReason
    message: str


@dataclass(frozen=True)
class Provenance:
    provider: DataProvider
    endpoint: str | None  # Redacted endpoint template.
    fetched_at: dt.datetime
    evidence_id: str
    licence_id: uuid.UUID | None = None


@dataclass(frozen=True)
class CoverageEvidence:
    window: ReadWindow
    available_at: dt.datetime
    version_id: str
    covered_dates: tuple[dt.date, ...] = ()
    covered_interval: tuple[dt.datetime, dt.datetime] | None = None
    observations: tuple[ObservationEvidence, ...] = ()


@dataclass(frozen=True)
class ObservationEvidence:
    first_seen_at: dt.datetime
    available_at: dt.datetime
    version_id: str
    source_id: str
    data_date: dt.date | None = None
    unit: str | None = None


@dataclass(frozen=True)
class FinancialPeriod:
    """Amounts in yuan, per-share values in yuan/share and ratios in percentage points."""

    period_end: dt.date
    report_period: ReportPeriod
    announce_date: dt.date | None
    available_from: dt.date | None
    is_restated: bool = False
    revenue: Decimal | None = None
    revenue_yoy_pct: Decimal | None = None
    net_profit: Decimal | None = None
    net_profit_yoy_pct: Decimal | None = None
    deducted_net_profit: Decimal | None = None
    eps: Decimal | None = None
    bvps: Decimal | None = None
    roe_pct: Decimal | None = None
    gross_margin_pct: Decimal | None = None
    debt_ratio_pct: Decimal | None = None
    operating_cash_flow: Decimal | None = None
    evidence: ObservationEvidence | None = None
    value_evidence: Mapping[str, ObservationEvidence] = field(default_factory=dict)


@dataclass(frozen=True)
class SecurityRead[T]:
    security: SecurityIdentity | None
    coverage: Coverage
    status: DataStatus
    reason: GapReason | None
    gaps: tuple[ReadGap, ...]
    as_of: dt.datetime
    data_as_of: dt.datetime | None = None
    items: tuple[T, ...] = ()
    provenance: tuple[Provenance, ...] = ()
    coverage_evidence: CoverageEvidence | None = None
    superseded_by: str | None = None


type Batch[T] = Mapping[str, SecurityRead[T]]


class OwnedReader[W: ReadWindow, T](Protocol):
    def __call__(
        self,
        conn: Connection,
        scope: ReadScope,
        securities: Sequence[str],
        *,
        as_of: dt.datetime,
        window: W,
    ) -> Batch[T]:
        """Read only local data attributable to scope and visible by as_of."""


@dataclass(frozen=True)
class VersionValue:
    value: Decimal | None
    unit: str | None
    dependency_available_at: tuple[dt.datetime, ...] = ()


@dataclass(frozen=True, kw_only=True)
class SourceVersion:
    code: str
    licence_id: uuid.UUID | None
    first_seen_at: dt.datetime
    available_at: dt.datetime
    version_id: str
    values: Mapping[str, VersionValue]
    provider: DataProvider = DataProvider.MAIRUI


@dataclass(frozen=True, kw_only=True)
class FinancialVersion(SourceVersion):
    period_end: dt.date
    report_period: ReportPeriod
    announce_date: dt.date | None
    is_restated: bool = False
    fetched_at: dt.datetime | None = None


class VersionSource[W: ReadWindow, V: SourceVersion](Protocol):
    def __call__(
        self,
        conn: Connection,
        scope: ReadScope,
        securities: Sequence[str],
        *,
        as_of: dt.datetime,
        window: W,
    ) -> Sequence[V]:
        """Fetch local versions in one batch, filtering exact licence and source in storage.

        Financial values carry the field's established semantics and dependency timestamps.
        Fetch enough versions to resolve visibility before applying any per-security limit.
        """


def _unavailable(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    dataset: Dataset,
    as_of: dt.datetime,
) -> dict[str, SecurityRead[Never]]:
    # 等 tmux 交付真实 Reader 后替换；归属结构见 G-ARCH-READERS-4-WRITE。
    # 旧表无法证明本人证书归属，即使有有效许可也不读取旧表。
    identities, successors = dataset_identities(conn, securities)
    result: dict[str, SecurityRead[Never]] = {}
    for code in securities:
        identity = identities.get(code)
        reason, message = unavailable_reason(
            identity, dataset, has_licence=scope.licence_id is not None
        )
        result[code] = SecurityRead(
            identity,
            "unavailable",
            DataStatus.UNAVAILABLE,
            reason,
            (ReadGap(GAP_KEYS[dataset], reason, message),),
            as_of,
            superseded_by=successors.get(code),
        )
    return result


def _owned_versions[W: ReadWindow, V: SourceVersion](
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    dataset: Dataset,
    as_of: dt.datetime,
    window: W,
    source: VersionSource[W, V],
) -> tuple[dict[str, SecurityRead[Never]], dict[str, list[V]]]:
    if as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    base = _unavailable(conn, scope, securities, dataset, as_of)
    allowed = tuple(
        code
        for code, item in base.items()
        if item.security is not None and dataset_gap_reason(item.security.kind, dataset) is None
    )
    grouped: dict[str, list[V]] = {}
    if allowed and scope.licence_id is not None:
        allowed_codes = set(allowed)
        for row in source(conn, scope, allowed, as_of=as_of, window=window):
            if (
                row.code in allowed_codes
                and row.licence_id == scope.licence_id
                and row.provider == DataProvider.MAIRUI
                and row.version_id
                and _visible(as_of, row.first_seen_at, row.available_at)
            ):
                grouped.setdefault(row.code, []).append(row)
    return base, grouped


def _visible(as_of: dt.datetime, *instants: dt.datetime) -> bool:
    return all(at.utcoffset() is not None and at <= as_of for at in instants)


def _latest[V: SourceVersion](
    rows: Sequence[V],
    date_for: Callable[[V], dt.date],
    rank: Callable[[V], tuple[dt.date, dt.datetime]],
) -> tuple[dict[dt.date, V], set[dt.date]]:
    selected: dict[dt.date, V] = {}
    conflicts: set[dt.date] = set()
    for row in rows:
        day = date_for(row)
        previous = selected.get(day)
        if previous is None or rank(row) > rank(previous):
            selected[day] = row
            conflicts.discard(day)
        elif rank(row) == rank(previous) and row != previous:
            conflicts.add(day)
    for day in conflicts:
        del selected[day]
    return selected, conflicts


def _gap(key: str, message: str, reason: GapReason = GapReason.NO_SOURCE) -> ReadGap:
    return ReadGap(key, reason, message)


def _decimal_text(number: Decimal) -> str:
    if number.is_zero():
        return "0"
    fixed = format(number, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _normalise(
    value: VersionValue | None,
    unit: str,
    as_of: dt.datetime,
    key: str,
    gaps: list[ReadGap],
) -> Decimal | None:
    if value is None or value.value is None or not value.value.is_finite():
        gaps.append(_gap(key, "缺少合格数值"))
    elif value.unit != unit and (unit, value.unit) != ("yuan", "wan_yuan"):
        gaps.append(_gap(key, "单位待核"))
    elif not _visible(as_of, *value.dependency_available_at):
        gaps.append(_gap(key, "依赖尚不可用", GapReason.NOT_YET_PUBLISHED))
    else:
        number = value.value
        if value.unit == "wan_yuan":
            sign, digits, exponent = number.as_tuple()
            number = Decimal((sign, digits, int(exponent) + 4))
        return Decimal(_decimal_text(number))
    return None


def _with_items[T](
    base: SecurityRead[Never],
    scope: ReadScope,
    items: Sequence[T],
    gaps: list[ReadGap],
    observations: Sequence[ObservationEvidence],
    fetched_at: dt.datetime,
    coverage: CoverageEvidence | None = None,
) -> SecurityRead[T]:
    provenance: tuple[Provenance, ...] = ()
    if observations:
        provenance = (
            Provenance(
                DataProvider.MAIRUI, None, fetched_at, observations[-1].version_id, scope.licence_id
            ),
        )
    return SecurityRead(
        base.security,
        "partial" if gaps else "complete",
        DataStatus.PARTIAL if gaps else DataStatus.FRESH,
        gaps[0].reason if gaps else None,
        tuple(gaps),
        base.as_of,
        min((item.available_at for item in observations), default=None),
        tuple(items),
        provenance,
        coverage,
    )


def read_financials(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FinancialWindow,
) -> Batch[FinancialPeriod]:
    return _unavailable(conn, scope, securities, "financials", as_of)
