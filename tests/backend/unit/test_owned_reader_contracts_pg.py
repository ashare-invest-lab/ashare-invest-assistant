"""Owner-scoped read contracts for the financial dataset (0300 read step 1).

Disposable loopback PostgreSQL migrated by Alembic; fictional users and licences, the fictitious
codes 999991.SH to 999995.SH and made-up amounts. The contracts and helpers are the financial
subset of G-BE-READERS-4 (PR #625, #626, #643); with no version source wired, the financial
reader must answer the explicit empty state for every security.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from app.api.v1.security_financials import FinancialPeriod as FinancialPeriodShape
from app.common.errors import AppError, ErrorCode
from app.db.tables.market import securities, security_code_history
from app.db.tables.users import users
from app.marketdata import owned_readers as readers
from app.marketdata.datasets import dataset_identities, unavailable_reason
from app.marketdata.subresource_read import SecurityIdentity, _api_value, project_read
from app.schemas.enums import DataProvider, DataStatus, GapReason, ReportPeriod
from sqlalchemy import Engine

from tests.backend.unit.test_financial_report_versions_protection_pg import _owner
from tests.backend.unit.test_minute_bars_today_pg import isolated_pg  # noqa: F401

UTC = dt.UTC
NOW = dt.datetime(2026, 11, 30, 8, tzinfo=UTC)
SEEN = NOW - dt.timedelta(days=1)
Q3, FY = dt.date(2026, 9, 30), dt.date(2025, 12, 31)
# 999995.SH was renamed into 999994.SH; the three others are a stock, an ETF and an index.
STOCK, ETF, INDEX, NEW, OLD, UNKNOWN = (f"99999{n}.SH" for n in range(1, 7))
WINDOW = readers.FinancialWindow()
IDENTITY = SecurityIdentity(STOCK, "fictional stock", "stock")
SECOND = dt.timedelta(seconds=1)


@pytest.fixture
def market(isolated_pg: Engine) -> Engine:
    common = {"exchange": "SH", "listing_status": "listed", "master_as_of": NOW}
    with isolated_pg.begin() as conn:
        conn.execute(securities.insert().values([
            {"code": STOCK, "type": "stock", "name": "fictional stock", **common},
            {"code": ETF, "type": "etf", "name": "fictional etf", **common},
            {"code": INDEX, "type": "index", "name": "fictional index", **common},
            {"code": NEW, "type": "stock", "name": "fictional renamed", **common},
        ]))
        conn.execute(security_code_history.insert().values(
            code=NEW, old_code=OLD, valid_from=dt.date(2026, 1, 1), source="bse_code_map"
        ))
    return isolated_pg


def _version(
    code: str = STOCK,
    licence: uuid.UUID | None = None,
    *,
    version_id: str = "version-1",
    first_seen: dt.datetime = SEEN,
    available: dt.datetime = SEEN,
    provider: DataProvider = DataProvider.MAIRUI,
) -> readers.FinancialVersion:
    return readers.FinancialVersion(
        code=code, licence_id=licence, first_seen_at=first_seen, available_at=available,
        version_id=version_id, values={}, period_end=Q3, report_period=ReportPeriod.Q3,
        announce_date=dt.date(2026, 10, 27), provider=provider,
    )


def test_api_value_keeps_every_digit_as_text() -> None:
    assert (_api_value(Decimal("100.50")), _api_value(Decimal("1E+2"))) == ("100.50", "100")
    assert (_api_value(Q3), _api_value(None), _api_value("x"), _api_value(7)) == (
        "2026-09-30", None, "x", 7,
    )


def test_project_read_exposes_only_the_http_fields() -> None:
    item = readers.FinancialPeriod(
        Q3, ReportPeriod.Q3, dt.date(2026, 10, 27), dt.date(2026, 10, 28), net_profit=Decimal("100.50")
    )
    gap = readers.ReadGap("financials.2026-09-30.revenue", GapReason.NO_SOURCE, "缺少合格数值")
    read = readers.SecurityRead(
        IDENTITY, "partial", DataStatus.PARTIAL, GapReason.NO_SOURCE, (gap,), NOW,
        data_as_of=SEEN, items=(item,),
        provenance=(readers.Provenance(DataProvider.MAIRUI, None, SEEN, "version-1"),),
    )
    body = project_read(read, FinancialPeriodShape)
    assert set(body) == {"security_code", "name", "items", "data_status", "data_as_of", "sources", "gaps"}
    assert (body["security_code"], body["name"], body["data_status"]) == (STOCK, "fictional stock", "partial")
    assert body["data_as_of"] == SEEN.isoformat()
    assert body["sources"] == [{"provider": "mairui", "endpoint": None, "fetched_at": SEEN.isoformat()}]
    assert body["gaps"] == [{"key": gap.key, "reason": "no_source", "message": "缺少合格数值"}]
    [projected] = body["items"]
    assert set(projected) == set(FinancialPeriodShape.model_fields)
    assert (projected["period_end"], projected["report_period"], projected["announce_date"]) == (
        "2026-09-30", "q3", "2026-10-27",
    )
    assert (projected["available_from"], projected["is_restated"], projected["net_profit"]) == (
        "2026-10-28", False, "100.50",
    )
    # No ownership or point-in-time evidence leaves the reader; other fields stay empty.
    assert projected["net_profit_yoy_pct"] is None and "evidence" not in projected


def test_project_read_refuses_inconsistent_reads() -> None:
    missing = dict(coverage="unavailable", status=DataStatus.UNAVAILABLE, reason=None, gaps=(), as_of=NOW)
    with pytest.raises(AppError) as renamed:
        project_read(readers.SecurityRead(None, superseded_by=NEW, **missing), FinancialPeriodShape)
    assert (renamed.value.code, renamed.value.details) == (ErrorCode.NOT_FOUND, {"superseded_by": NEW})
    with pytest.raises(AppError) as unknown:
        project_read(readers.SecurityRead(None, superseded_by=None, **missing), FinancialPeriodShape)
    assert (unknown.value.code, unknown.value.details) == (ErrorCode.NOT_FOUND, None)
    with pytest.raises(AppError) as broken:
        project_read(readers.SecurityRead(IDENTITY, data_as_of=NOW, **missing), FinancialPeriodShape)
    assert broken.value.code is ErrorCode.INTERNAL_ERROR


@pytest.mark.parametrize(
    ("kind", "has_licence", "reason", "message"),
    [
        (None, True, GapReason.NO_SOURCE, "未找到当前证券"),
        ("etf", True, GapReason.NOT_APPLICABLE, "该证券类型不适用此数据集"),
        ("index", True, GapReason.NO_SOURCE, "该证券类型无此数据源"),
        ("stock", False, GapReason.DATA_LICENCE_UNAVAILABLE, "本人数据证书不可用"),
        ("stock", True, GapReason.NO_SOURCE, "本人证书下此数据集尚无可用来源"),
    ],
)
def test_unavailable_reason_names_the_actual_state(
    kind: str | None, has_licence: bool, reason: GapReason, message: str
) -> None:
    identity = None if kind is None else SecurityIdentity(STOCK, "fictional", kind)
    assert unavailable_reason(identity, "financials", has_licence=has_licence) == (reason, message)


def test_dataset_identities_resolve_a_batch_with_redirects(isolated_pg: Engine, market: Engine) -> None:
    with isolated_pg.connect() as conn:
        identities, successors = dataset_identities(conn, [UNKNOWN, OLD, STOCK, NEW, ETF, INDEX])
        assert dataset_identities(conn, []) == ({}, {})
        assert dataset_identities(conn, [OLD]) == ({}, {OLD: NEW})
    assert set(identities) == {STOCK, NEW, ETF, INDEX}
    assert identities[STOCK] == IDENTITY
    assert (identities[INDEX].kind, identities[NEW].name) == ("index", "fictional renamed")
    assert successors == {OLD: NEW}


def test_dataset_identities_keep_the_master_bootstrap_checks(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        conn.execute(securities.insert().values([
            {"code": STOCK, "type": "stock", "name": "fictional stock", "exchange": "SH",
             "master_as_of": NOW},
            # Without a master date a security passes only once three exchange lists are on record.
            {"code": NEW, "type": "stock", "name": "fictional undated", "exchange": "SH",
             "listing_status": "listed", "master_as_of": None},
        ]))
        with pytest.raises(AppError) as unlisted, conn.begin_nested():
            dataset_identities(conn, [STOCK])
        with pytest.raises(AppError) as undated, conn.begin_nested():
            dataset_identities(conn, [NEW])
    for refused in (unlisted, undated):
        assert (refused.value.code, refused.value.details) == (
            ErrorCode.INTERNAL_ERROR, {"issue": "security_master_bootstrap_required"},
        )


def test_read_scope_resolves_the_owner_s_active_licence(isolated_pg: Engine) -> None:
    with isolated_pg.begin() as conn:
        owner, lid = _owner(conn)
        stranger = uuid.uuid4()
        conn.execute(users.insert().values(
            id=stranger, username=f"finv_{stranger.hex[:16]}", role="user", status="approved",
            password_hash="unused",
        ))
        assert readers.ReadScope.for_owner(conn, owner, NOW) == readers.ReadScope(owner, lid, NOW)
        assert readers.ReadScope.for_owner(conn, stranger, NOW).licence_id is None


def test_without_a_source_financials_are_unavailable_for_every_security(
    isolated_pg: Engine, market: Engine
) -> None:
    with isolated_pg.begin() as conn:
        owner, lid = _owner(conn)
        reads = readers.read_financials(
            conn, readers.ReadScope(owner, lid, NOW), [STOCK, ETF, INDEX, OLD, UNKNOWN],
            as_of=NOW, window=WINDOW,
        )
        unlicensed = readers.read_financials(
            conn, readers.ReadScope(owner, None, NOW), [STOCK], as_of=NOW, window=WINDOW
        )
    stock = reads[STOCK]
    assert (stock.security, stock.coverage, stock.status, stock.reason) == (
        IDENTITY, "unavailable", DataStatus.UNAVAILABLE, GapReason.NO_SOURCE,
    )
    assert stock.gaps == (readers.ReadGap("financials", GapReason.NO_SOURCE, "本人证书下此数据集尚无可用来源"),)
    assert (stock.items, stock.provenance, stock.data_as_of, stock.superseded_by) == ((), (), None, None)
    assert (reads[ETF].reason, reads[INDEX].reason) == (GapReason.NOT_APPLICABLE, GapReason.NO_SOURCE)
    assert (reads[OLD].security, reads[OLD].superseded_by, reads[OLD].reason) == (
        None, NEW, GapReason.NO_SOURCE,
    )
    assert unlicensed[STOCK].reason is GapReason.DATA_LICENCE_UNAVAILABLE


def test_owned_versions_keep_only_the_scope_s_visible_rows(
    isolated_pg: Engine, market: Engine
) -> None:
    rows = [
        _version(licence=uuid.UUID(int=1)),
        _version(licence=uuid.UUID(int=1), version_id=""),
        _version(licence=uuid.UUID(int=1), first_seen=NOW + SECOND),
        _version(licence=uuid.UUID(int=1), available=NOW + SECOND),
        _version(licence=uuid.uuid4()),
        _version(licence=uuid.UUID(int=1), provider=DataProvider.USER_IMPORT),
        _version(ETF, uuid.UUID(int=1)),
        _version(UNKNOWN, uuid.UUID(int=1)),
    ]
    scope = readers.ReadScope(uuid.UUID(int=1), uuid.UUID(int=1), NOW)
    with isolated_pg.connect() as conn:
        source = lambda *args, **options: rows  # noqa: E731
        _, grouped = readers._owned_versions(conn, scope, [STOCK, ETF], "financials", NOW, WINDOW, source)
        _, unlicensed = readers._owned_versions(
            conn, readers.ReadScope(scope.user_id, None, NOW), [STOCK], "financials", NOW, WINDOW, source
        )
        with pytest.raises(ValueError, match="as_of must be timezone-aware"):
            readers._owned_versions(
                conn, scope, [STOCK], "financials", NOW.replace(tzinfo=None), WINDOW, source
            )
    # Only this owner's visible Mairui version of an applicable security is read.
    assert [row.version_id for row in grouped[STOCK]] == ["version-1"]
    assert set(grouped) == {STOCK}
    assert unlicensed == {}


def test_latest_keeps_the_highest_rank_and_drops_conflicts() -> None:
    rank = lambda row: (row[0], row[1])  # noqa: E731
    day = lambda row: row[0]  # noqa: E731
    later = (Q3, SEEN + SECOND, "later")
    rows = [(Q3, SEEN, "first"), later, (Q3, SEEN + SECOND, "clash"), (FY, SEEN, "annual")]
    selected, conflicts = readers._latest(rows, day, rank)
    assert selected == {FY: rows[3]} and conflicts == {Q3}
    selected, conflicts = readers._latest(rows[:2], day, rank)
    assert selected == {Q3: later} and conflicts == set()


@pytest.mark.parametrize(
    ("value", "unit", "expected", "message", "reason"),
    [
        (None, "yuan", None, "缺少合格数值", GapReason.NO_SOURCE),
        (readers.VersionValue(None, "yuan"), "yuan", None, "缺少合格数值", GapReason.NO_SOURCE),
        (readers.VersionValue(Decimal("NaN"), "yuan"), "yuan", None, "缺少合格数值", GapReason.NO_SOURCE),
        (readers.VersionValue(Decimal("1.5"), "yuan"), "pct", None, "单位待核", GapReason.NO_SOURCE),
        (
            readers.VersionValue(Decimal("5"), "yuan", (NOW + SECOND,)),
            "yuan", None, "依赖尚不可用", GapReason.NOT_YET_PUBLISHED,
        ),
        (readers.VersionValue(Decimal("2.5"), "wan_yuan"), "yuan", Decimal("25000"), None, None),
        (readers.VersionValue(Decimal("0.000"), "yuan"), "yuan", Decimal("0"), None, None),
        (readers.VersionValue(Decimal("100.50"), "yuan"), "yuan", Decimal("100.5"), None, None),
    ],
)
def test_normalise_returns_a_number_or_names_what_is_missing(
    value: readers.VersionValue | None,
    unit: str,
    expected: Decimal | None,
    message: str | None,
    reason: GapReason | None,
) -> None:
    gaps: list[readers.ReadGap] = []
    number = readers._normalise(value, unit, NOW, "financials.2026-09-30.net_profit", gaps)
    assert number == expected
    assert gaps == (
        []
        if message is None
        else [readers.ReadGap("financials.2026-09-30.net_profit", reason, message)]
    )


def test_with_items_names_the_coverage_and_the_source() -> None:
    licence = uuid.UUID(int=1)
    base = readers.SecurityRead(
        IDENTITY, "unavailable", DataStatus.UNAVAILABLE, GapReason.NO_SOURCE, (), NOW
    )
    evidence = readers.ObservationEvidence(SEEN, SEEN, "version-1", "mairui", Q3, "yuan")
    complete = readers._with_items(base, readers.ReadScope(uuid.uuid4(), licence, NOW), (), (), (evidence,), SEEN)
    assert (complete.coverage, complete.status, complete.reason, complete.gaps) == (
        "complete", DataStatus.FRESH, None, (),
    )
    assert complete.data_as_of == SEEN
    assert complete.provenance == (readers.Provenance(DataProvider.MAIRUI, None, SEEN, "version-1", licence),)
    gap = readers.ReadGap("financials.2026-09-30.revenue", GapReason.NO_SOURCE, "缺少合格数值")
    partial = readers._with_items(base, readers.ReadScope(uuid.uuid4(), licence, NOW), (), [gap], (), SEEN)
    assert (partial.coverage, partial.status, partial.reason, partial.gaps) == (
        "partial", DataStatus.PARTIAL, GapReason.NO_SOURCE, (gap,),
    )
    assert (partial.provenance, partial.data_as_of) == ((), None)
