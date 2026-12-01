"""G-BE-READERS-4 默认 HTTP 接线。隔离内存库和读取替身均使用虚构夹具。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from importlib import import_module
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection, Engine, event, text

from app.api.v1.security_announcements import get_announcements_reader
from app.api.v1.security_factors import get_factors_reader
from app.api.v1.security_financials import get_financials_reader
from app.api.v1.security_fund_flows import get_flows_reader
from app.auth.sessions import SESSION_COOKIE
from app.marketdata.daily_finality import BEIJING
from app.schemas.enums import DataProvider, DataStatus, GapReason, ReportPeriod
from selfchecks.b05_harness import ETF, INDEX, OLD, STOCK, environment

READERS = {
    "fund-flows": (get_flows_reader, "read_fund_flows"),
    "financials": (get_financials_reader, "read_financials"),
    "factors": (get_factors_reader, "read_factors"),
    "announcements": (get_announcements_reader, "read_announcements"),
}
DAY = dt.date(2026, 11, 3)
STAMP = dt.datetime(2026, 11, 3, 10, tzinfo=dt.UTC)
LEGACY = re.compile(r"\bmarket\.(fund_flows|financial_reports|factor_values|announcements)\b", re.I)


@pytest.fixture(params=READERS)
def env(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[SimpleNamespace]:
    resource = request.param
    factory, batch_reader = READERS[resource]
    with environment(
        monkeypatch, resource, factory, lambda body, _query: body, install_reader=False
    ) as value:
        value.factory = factory
        value.batch_reader = batch_reader
        value.licence = uuid.uuid4()
        with value.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO app.user_data_licence_status (id,user_id,status) "
                    "VALUES (:id,:owner,'active')"
                ),
                {"id": value.licence.hex, "owner": value.owners["a"].hex},
            )
        yield value


@pytest.fixture
def owned() -> ModuleType:
    return import_module("app.marketdata.owned_readers")


def test_factory_returns_resource_reader(env: SimpleNamespace) -> None:
    reader = env.factory(env.engine)
    assert not type(reader).__name__.startswith("Placeholder")
    assert callable(reader.read)
    assert env.factory not in env.app.dependency_overrides


@pytest.mark.parametrize(
    ("session", "reason"), [("a", "no_source"), ("b", "data_licence_unavailable")]
)
def test_default_empty_is_scoped_and_never_queries_legacy(
    env: SimpleNamespace, session: str, reason: str
) -> None:
    def deny_old_sql(_conn: Connection, _cursor: object, statement: str, *_args: object) -> None:
        assert not LEGACY.search(statement.replace('"', ""))

    engine: Engine = env.engine
    event.listen(engine, "before_cursor_execute", deny_old_sql)
    env.client.cookies.set(SESSION_COOKIE, session)
    response = env.client.get(env.path)
    assert response.status_code == 200
    body = response.json()
    assert body["data_status"] == "unavailable"
    assert body["items"] == body["sources"] == []
    assert body["data_as_of"] is None
    assert [gap["reason"] for gap in body["gaps"]] == [reason]


def check_batch_result_projects_to_http(
    env: SimpleNamespace, owned: ModuleType, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    original = getattr(owned, env.batch_reader)
    zero = Decimal("0") if case != "partial" else None
    evidence = owned.ObservationEvidence(STAMP, STAMP, "fictional-row", "fictional-source")
    items: tuple[object, ...]
    if env.resource == "fund-flows":
        field = "main_net"
        items = (
            owned.FundFlowDay(
                DAY,
                amount=Decimal("0"),
                main_net=zero,
                is_final=True,
                evidence=evidence,
            ),
        )
        params = {"days": "2"}
    elif env.resource == "financials":
        field = "net_profit"
        items = (
            owned.FinancialPeriod(
                dt.date(2025, 12, 31),
                ReportPeriod.FY,
                dt.date(2026, 3, 31),
                dt.date(2026, 4, 1),
                revenue=Decimal("0"),
                net_profit=zero,
                evidence=evidence,
            ),
        )
        params = {"report_period": "fy", "limit": "5", "as_of": DAY.isoformat()}
    elif env.resource == "factors":
        field = "value"
        items = (
            owned.FactorObservation(
                DAY,
                "fictional-factor",
                None,
                "合成因子",
                "fictional",
                zero,
                "pct",
                None,
                None,
                evidence,
            ),
        )
        params = {"trade_date": DAY.isoformat()}
    else:
        field = ""
        items = ()
        params = {"from": DAY.isoformat(), "to": DAY.isoformat(), "limit": "3"}

    def read(
        conn: Connection,
        scope: object,
        securities: tuple[str, ...],
        *,
        as_of: dt.datetime,
        window: object,
    ) -> object:
        assert isinstance(scope, owned.ReadScope)
        assert scope.user_id == env.owners["a"]
        assert scope.licence_id == env.licence
        assert securities == (STOCK,)
        assert as_of.tzinfo is not None
        if env.resource == "financials":
            assert window == owned.FinancialWindow(periods=("fy",), limit=5)
            assert as_of == dt.datetime.combine(DAY, dt.time.max, BEIJING)
        else:
            assert as_of == scope.checked_at
        if env.resource == "fund-flows":
            assert window == owned.FlowWindow(days=2)
        if env.resource == "factors":
            assert window == owned.FactorWindow(trade_date=DAY)
        if env.resource == "announcements":
            assert window == owned.AnnouncementWindow(start=DAY, end=DAY)
        base = original(conn, scope, securities, as_of=as_of, window=window)[STOCK]
        gaps = (
            (owned.ReadGap(env.resource, GapReason.NOT_YET_PUBLISHED, "合成字段缺口"),)
            if case == "partial"
            else ()
        )
        return {
            STOCK: replace(
                base,
                items=items,
                coverage="partial" if gaps else "complete",
                status=DataStatus.PARTIAL if gaps else DataStatus.FRESH,
                reason=gaps[0].reason if gaps else None,
                gaps=gaps,
                data_as_of=STAMP if items else None,
                provenance=(
                    owned.Provenance(
                        DataProvider.MAIRUI,
                        None,
                        STAMP,
                        "fictional-source",
                        licence_id=uuid.uuid4() if case == "other_licence" else scope.licence_id,
                    ),
                ),
                coverage_evidence=(
                    owned.CoverageEvidence(window, STAMP, "fictional-set", covered_dates=(DAY,))
                    if case != "unproven"
                    else None
                ),
            )
        }

    installed = Mock(side_effect=read)
    monkeypatch.setattr(owned, env.batch_reader, installed)
    response = env.client.get(env.path, params=params)
    installed.assert_called_once()
    if case in {"unproven", "other_licence"}:
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "INTERNAL_ERROR"
        assert "fictional-factor" not in response.text
        return
    assert response.status_code == 200
    body = response.json()
    assert body["data_status"] == ("partial" if case == "partial" else "fresh")
    if field:
        assert body["items"][0][field] == (None if case == "partial" else "0")
        if env.resource == "fund-flows":
            assert body["items"][0]["amount"] == "0"
        if env.resource == "financials":
            assert body["items"][0]["revenue"] == "0"
    else:
        assert body["items"] == []
        assert body["next_cursor"] is None
        assert body["data_as_of"] is None
    assert [gap["reason"] for gap in body["gaps"]] == (
        ["not_yet_published"] if case == "partial" else []
    )


@pytest.mark.parametrize("case", ["complete", "partial"])
def test_batch_result_projects_to_http(
    env: SimpleNamespace, owned: ModuleType, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    check_batch_result_projects_to_http(env, owned, monkeypatch, case)


@pytest.mark.parametrize("env", ["factors"], indirect=True)
@pytest.mark.parametrize("case", ["unproven", "other_licence"])
def test_factor_values_require_owned_coverage(
    env: SimpleNamespace, owned: ModuleType, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    check_batch_result_projects_to_http(env, owned, monkeypatch, case)


@pytest.mark.parametrize("env", ["fund-flows"], indirect=True)
def test_batch_keeps_each_requested_code(env: SimpleNamespace, owned: ModuleType) -> None:
    codes = (STOCK, ETF, INDEX, OLD, "999997.SH")
    with env.engine.connect() as conn:
        scope = owned.ReadScope.for_owner(conn, env.owners["a"], dt.datetime.now(dt.UTC))
        results = owned.read_fund_flows(
            conn, scope, codes, as_of=STAMP, window=owned.FlowWindow(days=10)
        )
    assert list(results) == list(codes)
    assert all(row.coverage == "unavailable" and row.as_of == STAMP for row in results.values())
    assert results[STOCK].reason == GapReason.NO_SOURCE
    assert results[ETF].reason == GapReason.NOT_APPLICABLE
    assert results[INDEX].reason == GapReason.NO_SOURCE
    assert results[OLD].security is None
    assert results[OLD].superseded_by == STOCK
    assert results["999997.SH"].security is None
    assert results["999997.SH"].superseded_by is None
