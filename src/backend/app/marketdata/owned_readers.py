"""Owner-scoped local batch read contracts for HTTP and snapshot consumers."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Never, Protocol

from sqlalchemy import Connection

from app.marketdata.daily_snapshot import active_licence_id
from app.marketdata.datasets import Dataset, dataset_identities, unavailable_reason
from app.marketdata.security_types import GAP_KEYS
from app.marketdata.subresource_read import SecurityIdentity
from app.schemas.enums import (
    AnnouncementCategory,
    DataProvider,
    DataStatus,
    GapReason,
    ReportPeriod,
)


@dataclass(frozen=True)
class ReadScope:
    user_id: uuid.UUID
    licence_id: uuid.UUID | None
    checked_at: dt.datetime

    @classmethod
    def for_owner(cls, conn: Connection, user_id: uuid.UUID, checked_at: dt.datetime) -> ReadScope:
        """Resolve current authorization independently of any historical data cutoff."""
        return cls(user_id, active_licence_id(conn, user_id, checked_at), checked_at)


@dataclass(frozen=True)
class FlowWindow:
    """Recent open days ending on end (or the local as_of day), or an inclusive range."""

    days: int | None = None
    start: dt.date | None = None
    end: dt.date | None = None


@dataclass(frozen=True)
class FinancialWindow:
    periods: tuple[str, ...] = ()
    limit: int = 8
    period_end: dt.date | None = None
    comparison_periods: tuple[dt.date, ...] = ()


@dataclass(frozen=True)
class FactorWindow:
    trade_date: dt.date | None = None
    categories: tuple[str, ...] = ()
    purpose: Literal["vendor", "adjustment", "industry"] = "vendor"
    trade_dates: tuple[dt.date, ...] = ()
    factor_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnnouncementWindow:
    start: dt.date | None = None
    end: dt.date | None = None
    categories: tuple[str, ...] = ()
    basis: Literal["published", "effective"] = "published"


type ReadWindow = FlowWindow | FinancialWindow | FactorWindow | AnnouncementWindow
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


@dataclass(frozen=True)
class ObservationEvidence:
    first_seen_at: dt.datetime
    available_at: dt.datetime
    version_id: str
    source_id: str
    data_date: dt.date | None = None
    unit: str | None = None


@dataclass(frozen=True)
class FundFlowDay:
    """Amounts in yuan and percentages in percentage points."""

    trade_date: dt.date
    amount: Decimal | None = None
    main_net: Decimal | None = None
    super_large_net: Decimal | None = None
    large_net: Decimal | None = None
    medium_net: Decimal | None = None
    small_net: Decimal | None = None
    main_net_pct: Decimal | None = None
    is_final: bool = False
    evidence: ObservationEvidence | None = None
    value_evidence: Mapping[str, ObservationEvidence] = field(default_factory=dict)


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
class FactorObservation:
    trade_date: dt.date
    factor_id: str
    feature_key: str | None
    name: str
    category: str
    value: Decimal | str | None  # Numeric factors use Decimal; industry codes are strings.
    unit: str | None
    market_rank: int | None = None
    market_rank_pct: Decimal | None = None
    evidence: ObservationEvidence | None = None


@dataclass(frozen=True)
class Announcement:
    id: str
    published_at: dt.datetime
    title: str
    category: AnnouncementCategory
    category_raw: str | None
    level_raw: str | None
    url: str | None
    file_format: Literal["pdf", "html", "other"] | None
    first_seen_at: dt.datetime
    evidence: ObservationEvidence | None = None
    published_date_only: bool = False
    effective_at: dt.datetime | None = None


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


def _unavailable(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    dataset: Dataset,
    as_of: dt.datetime,
) -> Batch[Never]:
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


def read_fund_flows(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FlowWindow,
) -> Batch[FundFlowDay]:
    return _unavailable(conn, scope, securities, "fund-flows", as_of)


def read_financials(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FinancialWindow,
) -> Batch[FinancialPeriod]:
    return _unavailable(conn, scope, securities, "financials", as_of)


def read_factors(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FactorWindow,
) -> Batch[FactorObservation]:
    return _unavailable(conn, scope, securities, "factors", as_of)


def read_announcements(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: AnnouncementWindow,
) -> Batch[Announcement]:
    return _unavailable(conn, scope, securities, "announcements", as_of)
