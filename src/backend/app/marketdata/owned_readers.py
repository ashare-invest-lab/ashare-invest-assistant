"""Owner-scoped local batch read contracts for HTTP and snapshot consumers."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal, Never, Protocol, TypedDict

from sqlalchemy import Connection, func, select

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import trading_calendar
from app.marketdata.daily_finality import BEIJING
from app.marketdata.datasets import Dataset, dataset_identities, unavailable_reason
from app.marketdata.owned_fund_flow_versions import select_fund_flow_versions
from app.marketdata.security_types import GAP_KEYS, dataset_gap_reason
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
        from app.marketdata.daily_snapshot import active_licence_id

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
class FundFlowVersion(SourceVersion):
    """A traded session with qualified source data, or a proven suspension."""

    trade_date: dt.date
    fetched_at: dt.datetime
    is_final: bool = False
    is_suspended: bool = False  # True requires independently evidenced suspension.


@dataclass(frozen=True, kw_only=True)
class FinancialVersion(SourceVersion):
    period_end: dt.date
    report_period: ReportPeriod
    announce_date: dt.date | None
    is_restated: bool = False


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


def _empty_versions(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: ReadWindow,
) -> Sequence[Never]:
    # 等 G-ARCH-READERS-4-WRITE 的归属结构与 tmux 真实 Reader 后替换。
    # 旧表缺行级归属，生产默认无来源。
    return ()


_fund_flow_source: VersionSource[FlowWindow, FundFlowVersion] = select_fund_flow_versions
_financial_source: VersionSource[FinancialWindow, FinancialVersion] = _empty_versions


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


def _evidence(
    row: SourceVersion, date: dt.date, available_at: dt.datetime, unit: str | None = None
) -> ObservationEvidence:
    return ObservationEvidence(
        row.first_seen_at, available_at, row.version_id, row.provider, date, unit
    )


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


def _flow_dates(conn: Connection, window: FlowWindow, as_of: dt.datetime) -> tuple[dt.date, ...]:
    from app.marketdata.daily_snapshot import _calendar_dates

    local_day = as_of.astimezone(BEIJING).date()
    end = min(window.end or local_day, local_day)
    cal = trading_calendar.c
    start = window.start
    missing = end
    if start is None:
        dates = (
            conn.execute(
                select(cal.date)
                .where(cal.date <= end, cal.is_open)
                .order_by(cal.date.desc())
                .limit(window.days or 60)
            )
            .scalars()
            .all()
        )
        if len(dates) == (window.days or 60):
            start = dates[-1]
    if start is not None:
        calendar = _calendar_dates(conn, start, end)
        if len(calendar) == max(0, (end - start).days + 1):
            return tuple(day for day, opened in sorted(calendar.items()) if opened)
        missing = start
        while missing in calendar:
            missing += dt.timedelta(days=1)
    lo, hi = conn.execute(select(func.min(cal.date), func.max(cal.date))).one()
    raise AppError(
        ErrorCode.CALENDAR_NOT_COVERED,
        details={
            "date": missing.isoformat(),
            "coverage_start": lo.isoformat() if lo else None,
            "coverage_end": hi.isoformat() if hi else None,
        },
    )


_FLOW_COMPONENTS = {
    "super_large_net": ("zmbtdcje", "zmstdcje"),
    "large_net": ("zmbddcje", "zmsddcje"),
}
_FLOW_OPTIONAL = {
    "amount": "yuan",
    "medium_net": "yuan",
    "small_net": "yuan",
    "main_net_pct": "pct",
}


def _flow_day(row: FundFlowVersion, as_of: dt.datetime, gaps: list[ReadGap]) -> FundFlowDay:
    values: dict[str, Decimal | None] = {}
    evidence: dict[str, ObservationEvidence] = {}
    at = max(row.first_seen_at, row.available_at, row.fetched_at)
    prefix = f"fund_flows.{row.trade_date}"
    units = _FLOW_OPTIONAL
    if "main_net" in row.values:
        # The version table supplies qualified net values in yuan, including explicit nulls.
        units = {
            **_FLOW_OPTIONAL,
            "main_net": "yuan",
            "large_net": "yuan",
            "super_large_net": "yuan",
        }
    else:
        for field_name, keys in _FLOW_COMPONENTS.items():
            buy, sell = (
                _normalise(row.values.get(key), "yuan", as_of, f"{prefix}.{key}", gaps)
                for key in keys
            )
            values[field_name] = buy - sell if buy is not None and sell is not None else None
            if values[field_name] is not None:
                dependencies = (t for key in keys for t in row.values[key].dependency_available_at)
                seen = max((at, *dependencies))
                evidence[field_name] = _evidence(row, row.trade_date, seen, "yuan")
        large, super_large = values["large_net"], values["super_large_net"]
        values["main_net"] = (
            large + super_large if large is not None and super_large is not None else None
        )
        if values["main_net"] is not None:
            seen = max(item.available_at for item in evidence.values())
            evidence["main_net"] = _evidence(row, row.trade_date, seen, "yuan")
    for field_name, unit in units.items():
        raw = row.values.get(field_name)
        if raw is not None:
            values[field_name] = _normalise(raw, unit, as_of, f"{prefix}.{field_name}", gaps)
            if values[field_name] is not None:
                seen = max((at, *raw.dependency_available_at))
                evidence[field_name] = _evidence(row, row.trade_date, seen, unit)
    return FundFlowDay(
        row.trade_date,
        amount=values.get("amount"),
        main_net=values.get("main_net"),
        super_large_net=values.get("super_large_net"),
        large_net=values.get("large_net"),
        medium_net=values.get("medium_net"),
        small_net=values.get("small_net"),
        main_net_pct=values.get("main_net_pct"),
        is_final=row.is_final,
        evidence=_evidence(row, row.trade_date, at),
        value_evidence=evidence,
    )


def _flow_result(
    base: SecurityRead[Never],
    scope: ReadScope,
    rows: Sequence[FundFlowVersion],
    dates: Sequence[dt.date],
    window: FlowWindow,
    as_of: dt.datetime,
) -> SecurityRead[FundFlowDay]:
    wanted = set(dates)
    selected, conflicts = _latest(
        [
            row
            for row in rows
            if row.trade_date in wanted
            and _visible(as_of, row.fetched_at)
            and row.fetched_at >= dt.datetime.combine(row.trade_date, dt.time(15), BEIJING)
        ],
        lambda row: row.trade_date,
        lambda row: (row.trade_date, row.first_seen_at),
    )
    if not selected and not conflicts:
        return base
    gaps: list[ReadGap] = []
    items: list[FundFlowDay] = []
    covered: list[ObservationEvidence] = []
    for day in dates:
        row = selected.get(day)
        key = f"fund_flows.{day}"
        if row is None:
            message = "资金流版本冲突" if day in conflicts else "缺少当日合格资金流"
            gaps.append(_gap(key, message))
        elif row.is_suspended:
            gaps.append(_gap(key, "已证停牌", GapReason.SUSPENDED))
            if row.is_final:
                seen = max(row.first_seen_at, row.available_at, row.fetched_at)
                covered.append(_evidence(row, day, seen))
        else:
            item = _flow_day(row, as_of, gaps)
            items.append(item)
            if row.is_final and (evidence := item.value_evidence.get("main_net")) is not None:
                covered.append(evidence)
    coverage = (
        CoverageEvidence(
            window,
            max(item.available_at for item in covered),
            ",".join(item.version_id for item in covered),
            tuple(item.data_date for item in covered if item.data_date is not None),
            observations=tuple(covered),
        )
        if covered
        else None
    )
    provenance = [item for day in items for item in day.value_evidence.values()]
    return _with_items(
        base,
        scope,
        items,
        gaps,
        provenance,
        max((row.fetched_at for row in selected.values()), default=as_of),
        coverage,
    )


def read_fund_flows(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FlowWindow,
) -> Batch[FundFlowDay]:
    base, grouped = _owned_versions(
        conn, scope, securities, "fund-flows", as_of, window, _fund_flow_source
    )
    if not grouped:
        return base
    dates = _flow_dates(conn, window, as_of)
    return {
        code: _flow_result(item, scope, grouped[code], dates, window, as_of)
        if code in grouped
        else item
        for code, item in base.items()
    }


_FINANCIAL_UNITS = {
    "revenue": "yuan",
    "revenue_yoy_pct": "pct",
    "net_profit": "yuan",
    "net_profit_yoy_pct": "pct",
    "deducted_net_profit": "yuan",
    "eps": "yuan_per_share",
    "bvps": "yuan_per_share",
    "roe_pct": "pct",
    "gross_margin_pct": "pct",
    "debt_ratio_pct": "pct",
    "operating_cash_flow": "yuan",
}


def _financial_openings(
    conn: Connection, announces: set[dt.date], as_of: dt.datetime
) -> dict[dt.date, dt.datetime]:
    from app.marketdata.daily_snapshot import _calendar_dates

    if not announces:
        return {}
    day = as_of.astimezone(BEIJING).date()
    start = min(announces)
    calendar = _calendar_dates(conn, start, day)
    openings: dict[dt.date, dt.datetime] = {}
    next_open = None
    while day >= start:
        if day not in calendar:
            next_open = None
        else:
            if day in announces and next_open is not None:
                openings[day] = dt.datetime.combine(next_open, dt.time(9, 30), BEIJING)
            if calendar[day]:
                next_open = day
        day -= dt.timedelta(days=1)
    return openings


def _financial_period(
    row: FinancialVersion, opens: dt.datetime, as_of: dt.datetime, gaps: list[ReadGap]
) -> FinancialPeriod:
    available = max(opens, row.first_seen_at, row.available_at)
    evidence: dict[str, ObservationEvidence] = {}
    values: dict[str, Decimal | None] = {}
    for name, unit in _FINANCIAL_UNITS.items():
        raw = row.values.get(name)
        number = _normalise(raw, unit, as_of, f"financials.{row.period_end}.{name}", gaps)
        values[name] = number
        if raw is not None and number is not None:
            seen = max((available, *raw.dependency_available_at))
            evidence[name] = _evidence(row, row.period_end, seen, unit)
    return FinancialPeriod(
        row.period_end,
        row.report_period,
        row.announce_date,
        opens.date(),
        is_restated=row.is_restated,
        revenue=values["revenue"],
        revenue_yoy_pct=values["revenue_yoy_pct"],
        net_profit=values["net_profit"],
        net_profit_yoy_pct=values["net_profit_yoy_pct"],
        deducted_net_profit=values["deducted_net_profit"],
        eps=values["eps"],
        bvps=values["bvps"],
        roe_pct=values["roe_pct"],
        gross_margin_pct=values["gross_margin_pct"],
        debt_ratio_pct=values["debt_ratio_pct"],
        operating_cash_flow=values["operating_cash_flow"],
        evidence=_evidence(row, row.period_end, available),
        value_evidence=evidence,
    )


def _financial_result(
    base: SecurityRead[Never],
    scope: ReadScope,
    rows: Sequence[FinancialVersion],
    openings: Mapping[dt.date, dt.datetime],
    window: FinancialWindow,
    as_of: dt.datetime,
) -> SecurityRead[FinancialPeriod]:
    selected, conflicts = _latest(
        [
            row
            for row in rows
            if row.announce_date is not None
            and (opens := openings.get(row.announce_date)) is not None
            and opens <= as_of
        ],
        lambda row: row.period_end,
        lambda row: (row.announce_date or dt.date.min, row.first_seen_at),
    )
    # A conflicting latest version consumes its slot, so it cannot expose a stale fallback.
    keep = set(sorted(selected.keys() | conflicts, reverse=True)[: window.limit])
    keep.update(window.comparison_periods)
    gaps: list[ReadGap] = []
    items: list[FinancialPeriod] = []
    for period in sorted(keep & (selected.keys() | conflicts), reverse=True):
        row = selected.get(period)
        if row is not None and row.announce_date is not None:
            items.append(_financial_period(row, openings[row.announce_date], as_of, gaps))
        else:
            gaps.append(_gap(f"financials.{period}", "财报版本冲突"))
    if not items and not gaps:
        return base
    return _with_items(
        base,
        scope,
        items,
        gaps,
        [item for period in items for item in period.value_evidence.values()],
        max((row.first_seen_at for day, row in selected.items() if day in keep), default=as_of),
    )


def read_financials(
    conn: Connection,
    scope: ReadScope,
    securities: Sequence[str],
    *,
    as_of: dt.datetime,
    window: FinancialWindow,
) -> Batch[FinancialPeriod]:
    base, grouped = _owned_versions(
        conn, scope, securities, "financials", as_of, window, _financial_source
    )
    local_day = as_of.astimezone(BEIJING).date()
    last_period = min(window.period_end or local_day, local_day)
    eligible = {
        code: [
            row
            for row in rows
            if row.announce_date is not None
            and row.period_end <= last_period
            and row.period_end < row.announce_date < local_day
            and (not window.periods or row.report_period in window.periods)
        ]
        for code, rows in grouped.items()
    }
    openings = _financial_openings(
        conn,
        {row.announce_date for rows in eligible.values() for row in rows if row.announce_date},
        as_of,
    )
    return {
        code: _financial_result(item, scope, eligible[code], openings, window, as_of)
        if code in eligible
        else item
        for code, item in base.items()
    }


class SnapshotGap(TypedDict):
    key: str
    reason: GapReason
    message: str


class SnapshotBasis(TypedDict, total=False):
    gaps: list[SnapshotGap]
    null_reason: str
    covered_dates: list[str]
    versions: list[str]
    calc_version: str
    period: str
    plrq: str
    first_seen_at: str
    available_from: str
    pit_basis: str


class SnapshotScalar(TypedDict):
    feature_key: str
    value: str | None
    unit: str
    date: str | None
    available_at: str | None
    basis: SnapshotBasis


def _snapshot_gaps(gaps: Sequence[ReadGap]) -> list[SnapshotGap]:
    return [{"key": gap.key, "reason": gap.reason, "message": gap.message} for gap in gaps]


def _snapshot_flow(result: SecurityRead[FundFlowDay], day: dt.date) -> SnapshotScalar:
    coverage = result.coverage_evidence
    items = [item.main_net for item in result.items if item.is_final and item.main_net is not None]
    basis: SnapshotBasis = {"gaps": _snapshot_gaps(result.gaps), "calc_version": "main_net_20d_v1"}
    value = None
    available_at = None
    if coverage is not None:
        basis["covered_dates"] = [day.isoformat() for day in coverage.covered_dates]
        basis["versions"] = [item.version_id for item in coverage.observations]
        if (
            len(coverage.covered_dates) == 20
            and coverage.covered_dates[-1] == day
            and len(items) >= 15
        ):
            value = _decimal_text(sum(items, Decimal(0)))
            available_at = coverage.available_at.isoformat()
    if value is None:
        basis["null_reason"] = "20 个开市日缺合格定稿资金流或有效日少于 15"
    return {
        "feature_key": "f.main_net_20d",
        "value": value,
        "unit": "yuan",
        "date": day.isoformat(),
        "available_at": available_at,
        "basis": basis,
    }


def _snapshot_financials(result: SecurityRead[FinancialPeriod]) -> list[SnapshotScalar]:
    period = result.items[0] if result.items else None
    scalars: list[SnapshotScalar] = []
    for name, unit in _FINANCIAL_UNITS.items():
        key = "f.np_yoy_latest" if name == "net_profit_yoy_pct" else f"f.{name}"
        value = getattr(period, name) if period else None
        evidence = period.value_evidence.get(name) if period else None
        gap_key = f"financials.{period.period_end}.{name}" if period else None
        gaps = [gap for gap in result.gaps if gap_key is None or gap.key == gap_key]
        basis: SnapshotBasis = {"gaps": _snapshot_gaps(gaps)}
        version = (evidence or period.evidence) if period else None
        if period and period.announce_date and version:
            basis.update(
                {
                    "period": period.period_end.isoformat(),
                    "plrq": period.announce_date.isoformat(),
                    "first_seen_at": version.first_seen_at.isoformat(),
                    "available_from": version.available_at.isoformat(),
                    "versions": [version.version_id],
                    "pit_basis": "disclosure_next_open_and_first_seen",
                    "calc_version": "financial_fields_v1",
                }
            )
        if value is None:
            basis["null_reason"] = gaps[0].message if gaps else "缺少合格财务字段"
        scalars.append(
            {
                "feature_key": key,
                "value": _decimal_text(value)
                if evidence is not None and value is not None
                else None,
                "unit": unit,
                "date": period.period_end.isoformat() if period else None,
                "available_at": evidence.available_at.isoformat() if evidence else None,
                "basis": basis,
            }
        )
    return scalars


def snapshot_inputs(
    conn: Connection, scope: ReadScope, securities: Sequence[str], *, as_of: dt.datetime
) -> dict[str, list[SnapshotScalar]]:
    """Project the shared reads for the daily snapshot's own cutoff and transaction."""
    day = as_of.astimezone(BEIJING).date()
    try:
        flows = read_fund_flows(conn, scope, securities, as_of=as_of, window=FlowWindow(days=20))
    except AppError as exc:
        if exc.code != ErrorCode.CALENDAR_NOT_COVERED:
            raise
        flows = {
            code: replace(item, gaps=(_gap("fund_flows", "受审交易日历缺覆盖"),))
            if (
                item.security is not None
                and scope.licence_id is not None
                and dataset_gap_reason(item.security.kind, "fund-flows") is None
            )
            else item
            for code, item in _unavailable(conn, scope, securities, "fund-flows", as_of).items()
        }
    financials = read_financials(
        conn, scope, securities, as_of=as_of, window=FinancialWindow(limit=1)
    )
    return {
        code: [_snapshot_flow(flows[code], day), *_snapshot_financials(financials[code])]
        for code in securities
    }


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
