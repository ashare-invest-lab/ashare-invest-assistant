"""用同一虚构股票验证默认 HTTP 工厂和日报输入投影。"""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import re
import uuid
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from sqlalchemy import Connection, event, text

from app.api.v1 import security_financials, security_fund_flows
from app.db.tables.market import trading_calendar
from app.marketdata import owned_readers as owned
from app.marketdata.daily_finality import BEIJING
from app.schemas.enums import ReportPeriod
from selfchecks.b05_harness import STOCK, environment

START = dt.date(2026, 11, 2)
CALENDAR = tuple(START + dt.timedelta(days=offset) for offset in range(29))
OPEN_DAYS = tuple(day for day in CALENDAR if day.weekday() < 5)[:20]
DAY = OPEN_DAYS[-1]
PERIOD = dt.date(2026, 9, 30)
FLOW_KEY = "f.main_net_20d"
PROFIT_KEY = "f.net_profit"
LEGACY = re.compile(r"\bmarket\.(fund_flows|financial_reports|factor_values|announcements)\b", re.I)


def at(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute), BEIJING)


CUTOFF = at(DAY, 18)
SECOND = dt.timedelta(seconds=1)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    with environment(
        monkeypatch,
        "fund-flows",
        security_fund_flows.get_flows_reader,
        lambda body, _query: body,
        install_reader=False,
    ) as fixture:
        fixture.licence = uuid.uuid4()
        with fixture.engine.begin() as conn:
            # 隔离内存库只初始化既有日历表。所有行情与财务版本均为虚构内存对象。
            trading_calendar.create(conn)
            conn.execute(
                trading_calendar.insert(),
                [{"date": day, "is_open": day.weekday() < 5} for day in CALENDAR],
            )
            conn.execute(
                text(
                    "INSERT INTO app.user_data_licence_status (id,user_id,status) "
                    "VALUES (:id,:owner,'active')"
                ),
                {"id": fixture.licence.hex, "owner": fixture.owners["a"].hex},
            )
        assert security_fund_flows.get_flows_reader not in fixture.app.dependency_overrides
        assert security_financials.get_financials_reader not in fixture.app.dependency_overrides
        yield fixture


def freeze_http(monkeypatch: pytest.MonkeyPatch, instant: dt.datetime) -> None:
    def now(tz: dt.tzinfo | None = None) -> dt.datetime:
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    clock = SimpleNamespace(
        datetime=SimpleNamespace(now=now, combine=dt.datetime.combine), UTC=dt.UTC
    )
    monkeypatch.setattr(security_fund_flows, "dt", clock)
    monkeypatch.setattr(security_financials, "dt", clock)


def flows(
    env: SimpleNamespace,
    last: str = "1.5",
    unit: str | None = "wan_yuan",
) -> list[owned.FundFlowVersion]:
    return [
        owned.FundFlowVersion(
            code=STOCK,
            licence_id=env.licence,
            trade_date=day,
            fetched_at=at(day, 17, 40),
            first_seen_at=at(day, 18),
            available_at=at(day, 18),
            version_id=f"fictional-flow-{day}",
            is_final=True,
            values={
                "zmbtdcje": owned.VersionValue(Decimal("2"), "wan_yuan"),
                "zmstdcje": owned.VersionValue(Decimal("20000"), "yuan"),
                "zmbddcje": owned.VersionValue(Decimal(last if day == DAY else "0"), unit),
                "zmsddcje": owned.VersionValue(Decimal("0"), "yuan"),
            },
        )
        for day in OPEN_DAYS
    ]


def report(env: SimpleNamespace) -> owned.FinancialVersion:
    return owned.FinancialVersion(
        code=STOCK,
        licence_id=env.licence,
        period_end=PERIOD,
        report_period=ReportPeriod.Q3,
        announce_date=DAY - dt.timedelta(days=1),
        first_seen_at=at(DAY - dt.timedelta(days=1), 18),
        available_at=at(DAY - dt.timedelta(days=1), 18),
        version_id="fictional-fin-v1",
        values={
            "net_profit": owned.VersionValue(Decimal("1.5"), "wan_yuan"),
            "net_profit_yoy_pct": owned.VersionValue(Decimal("8.5"), "pct"),
            "revenue": owned.VersionValue(Decimal("23"), "yuan"),
            "operating_cash_flow": owned.VersionValue(Decimal("0"), "yuan"),
        },
    )


def inject(
    monkeypatch: pytest.MonkeyPatch,
    flow_rows: list[owned.FundFlowVersion],
    financial_rows: list[owned.FinancialVersion],
) -> None:
    monkeypatch.setattr(owned, "_fund_flow_source", lambda *_args, **_kw: flow_rows)
    monkeypatch.setattr(owned, "_financial_source", lambda *_args, **_kw: financial_rows)


def http(env: SimpleNamespace, resource: str) -> dict[str, Any]:
    response = env.client.get(
        f"/api/v1/securities/{STOCK}/{resource}",
        params={"days": "20"} if resource == "fund-flows" else {},
    )
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def snapshot(env: SimpleNamespace, instant: dt.datetime) -> dict[str, owned.SnapshotScalar]:
    with env.engine.connect() as conn:
        scope = owned.ReadScope.for_owner(conn, env.owners["a"], CUTOFF)
        return {
            row["feature_key"]: row
            for row in owned.snapshot_inputs(conn, scope, (STOCK,), as_of=instant)[STOCK]
        }


@pytest.mark.parametrize("unit", ["wan_yuan", None, "unknown"])
def test_amount_unit(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, unit: str | None
) -> None:
    freeze_http(monkeypatch, CUTOFF)
    financial = report(env)
    values = dict(financial.values, net_profit=owned.VersionValue(Decimal("1.5"), unit))
    inject(monkeypatch, flows(env, unit=unit), [replace(financial, values=values)])
    flow_page = http(env, "fund-flows")
    fin_page = http(env, "financials")
    scalars = snapshot(env, CUTOFF)
    expected = "15000" if unit == "wan_yuan" else None
    assert flow_page["items"][-1]["main_net"] == scalars[FLOW_KEY]["value"] == expected
    assert fin_page["items"][0]["net_profit"] == scalars[PROFIT_KEY]["value"] == expected
    for page, key in ((flow_page, FLOW_KEY), (fin_page, PROFIT_KEY)):
        assert scalars[key]["unit"] == "yuan"
        if unit != "wan_yuan":
            assert any("单位待核" in gap["message"] for gap in page["gaps"])
            assert "单位待核" in str(scalars[key]["basis"])


@pytest.mark.parametrize("case", ["zero", "missing", "suspended", "too_few", "intraday", "draft"])
def test_20_open_days(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    freeze_http(monkeypatch, CUTOFF)
    rows = flows(env)
    rows[0] = replace(
        rows[0],
        values=dict(rows[0].values, zmsddcje=owned.VersionValue(Decimal("15000"), "yuan")),
    )
    if case == "missing":
        del rows[5]
    elif case in {"suspended", "too_few"}:
        for index in range(1 if case == "suspended" else 6):
            rows[index + 1] = replace(rows[index + 1], is_suspended=True, values={})
    elif case == "intraday":
        rows[-1] = replace(rows[-1], fetched_at=at(DAY, 15) - SECOND)
    elif case == "draft":
        rows[-1] = replace(rows[-1], is_final=False)
    inject(monkeypatch, rows, [])
    page = http(env, "fund-flows")
    scalar = snapshot(env, CUTOFF)[FLOW_KEY]
    assert (
        len(page["items"])
        == {"zero": 20, "missing": 19, "suspended": 19, "too_few": 14, "intraday": 19, "draft": 20}[
            case
        ]
    )
    if case in {"zero", "suspended"}:
        assert sum(Decimal(row["main_net"]) for row in page["items"]) == Decimal("0")
        assert scalar["value"] == "0"
    else:
        assert scalar["value"] is None
        assert scalar["basis"]["null_reason"]
        if case != "draft":
            assert page["data_status"] == "partial"
            assert page["gaps"]


def test_first_visibility(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    inject(monkeypatch, flows(env), [report(env)])
    for instant, expected in ((CUTOFF - SECOND, None), (CUTOFF, "15000")):
        freeze_http(monkeypatch, instant)
        page = http(env, "fund-flows")
        assert (len(page["items"]) == 20) == (expected is not None)
        assert snapshot(env, instant)[FLOW_KEY]["value"] == expected
    for instant, expected in ((at(DAY, 9, 30) - SECOND, None), (at(DAY, 9, 30), "15000")):
        freeze_http(monkeypatch, instant)
        page = http(env, "financials")
        assert (page["items"][0]["net_profit"] if page["items"] else None) == expected
        assert snapshot(env, instant)[PROFIT_KEY]["value"] == expected


def test_visible_revisions(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = flows(env)
    revised = CUTOFF + dt.timedelta(minutes=15)
    flow_v2 = replace(
        flows(env, "2.5")[-1],
        version_id="fictional-flow-v2",
        fetched_at=revised,
        first_seen_at=revised,
        available_at=revised,
    )
    fin_v1 = report(env)
    fin_v2 = replace(
        fin_v1,
        version_id="fictional-fin-v2",
        first_seen_at=revised,
        available_at=revised,
        is_restated=True,
        values=dict(
            fin_v1.values,
            net_profit=owned.VersionValue(Decimal("2.5"), "wan_yuan"),
            revenue=owned.VersionValue(Decimal("25"), "yuan", (revised + SECOND,)),
        ),
    )
    inject(
        monkeypatch,
        [replace(flow_v2, licence_id=uuid.uuid4()), flow_v2, *rows],
        [replace(fin_v2, licence_id=None), fin_v2, fin_v1],
    )
    for instant, amount, revenue in (
        (revised, "25000", None),
        (CUTOFF, "15000", "23"),
        (revised + SECOND, "25000", "25"),
    ):
        freeze_http(monkeypatch, instant)
        fin_item = http(env, "financials")["items"][0]
        assert http(env, "fund-flows")["items"][-1]["main_net"] == amount
        assert fin_item["net_profit"] == amount
        assert fin_item["revenue"] == revenue
        assert fin_item["is_restated"] == (instant >= revised)
        scalars = snapshot(env, instant)
        assert scalars[FLOW_KEY]["value"] == scalars[PROFIT_KEY]["value"] == amount
        assert scalars["f.revenue"]["value"] == revenue


def test_shared_batch_once(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_http(monkeypatch, CUTOFF)
    inject(monkeypatch, flows(env), [report(env)])
    flow_read = Mock(wraps=owned.read_fund_flows)
    fin_read = Mock(wraps=owned.read_financials)
    monkeypatch.setattr(owned, "read_fund_flows", flow_read)
    monkeypatch.setattr(owned, "read_financials", fin_read)
    flow_items = http(env, "fund-flows")["items"]
    fin_item = http(env, "financials")["items"][0]
    for reader in (flow_read, fin_read):
        reader.assert_called_once()
        assert reader.call_args.kwargs["as_of"] == CUTOFF
        reader.reset_mock()
    scalars = snapshot(env, CUTOFF)
    for reader in (flow_read, fin_read):
        reader.assert_called_once()
        assert reader.call_args.kwargs["as_of"] == CUTOFF
        assert reader.call_args.args[1].licence_id == env.licence
    amount = scalars[FLOW_KEY]["value"]
    assert amount is not None
    assert Decimal(amount) == sum(Decimal(item["main_net"]) for item in flow_items)
    for key, field in (
        (PROFIT_KEY, "net_profit"),
        ("f.np_yoy_latest", "net_profit_yoy_pct"),
        ("f.revenue", "revenue"),
        ("f.operating_cash_flow", "operating_cash_flow"),
    ):
        scalar = scalars[key]
        assert scalar["value"] == fin_item[field]
        assert scalar["date"] == PERIOD.isoformat()
        available_at = scalar["available_at"]
        assert available_at is not None
        assert dt.datetime.fromisoformat(available_at) == at(DAY, 9, 30)
        assert scalar["basis"]["versions"] == ["fictional-fin-v1"]


def test_default_no_source(env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_http(monkeypatch, CUTOFF)

    def deny_legacy(_conn: Connection, _cursor: object, statement: str, *_args: object) -> None:
        assert not LEGACY.search(statement.replace('"', ""))

    event.listen(env.engine, "before_cursor_execute", deny_legacy)
    for resource in ("fund-flows", "financials"):
        body = http(env, resource)
        assert body["data_status"] == "unavailable"
        assert body["items"] == body["sources"] == []
        assert [gap["reason"] for gap in body["gaps"]] == ["no_source"]
    scalars = snapshot(env, CUTOFF)
    assert {FLOW_KEY, PROFIT_KEY} <= scalars.keys()
    assert all(row["value"] is None for row in scalars.values())
    assert scalars[FLOW_KEY]["basis"]["gaps"][0]["reason"] == "no_source"
