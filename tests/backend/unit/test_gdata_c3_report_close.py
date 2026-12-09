"""Offline daily report close tests using synthetic rows and fake connections."""

# ruff: noqa: S101
from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Executable, Select

from app.aggregates import reconciliation
from app.db.tables.market import daily_bars
from app.db.tables.realtime import daily_reports
from app.marketdata import daily_snapshot
from app.reports import dimensions, service
from app.schemas.enums import Dimension

pytestmark = pytest.mark.unit

OWNER = uuid.UUID(int=1)
LICENCE_ID = uuid.UUID(int=2)
DAY = dt.date(2026, 11, 18)
NOW = dt.datetime(2026, 11, 18, 10, tzinfo=dt.UTC)
BEIJING = ZoneInfo("Asia/Shanghai")
CLOSE_AT = dt.datetime(2026, 11, 18, 15, tzinfo=BEIJING)
CURRENT = "999991.SH"
REMOVED = "999992.SH"
NO_PRE_CLOSE = "999993.SH"
ZERO_PRE_CLOSE = "999994.SH"


@pytest.mark.parametrize(
    ("values", "minute"),
    [((0, True, True), 59), ((21, False, False), 20),
     ((0, False, False), 20), ((1, True, False), 20)],
)
def test_report_rejects_limit_scalars_without_daily_proof(
    values: tuple[int, bool, bool], minute: int,
) -> None:
    keys = dimensions.GROUPS["sentiment"]
    units = ("count", "bool", "bool")
    at = dt.datetime.combine(DAY, dt.time(17, minute), BEIJING).isoformat()
    registry = {k: {"unit": u, "status": "declared"} for k, u in zip(keys, units, strict=True)}
    scalars = [
        {"feature_key": k, "unit": u, "value": v, "date": str(DAY), "available_at": at,
         "basis": {"verified": True, "source": "mairui", "receipt": "unverified"}}
        for k, u, v in zip(keys, units, values, strict=True)
    ]
    instrument = daily_snapshot._instrument(CURRENT, "main", [], [])
    instrument["scalars"] = scalars
    body = {"schema_version": daily_snapshot.OWNED_VERSION, "trade_date": str(DAY),
            "sessions": [str(DAY)], "instruments": [instrument]}
    conn = Mock()
    conn.execute.return_value = [
        SimpleNamespace(_mapping={"items": body}, hash=dimensions.digest(body), id=uuid.uuid4())
    ]
    data = dimensions.load_inputs(conn, OWNER, CURRENT, DAY, NOW, registry)
    group, evidence, basis = dimensions.collect(conn, data, "sentiment")
    assert group["data_status"] == "unavailable"
    assert group["facts"] == []
    assert group["data_as_of"] is None
    assert basis == {}
    assert {g["key"] for g in group["gaps"]} == set(keys)
    assert all(e["value"] is None for e in evidence)
    assert "20" in group["gaps"][0]["message"]
    assert all("收盘" in g["message"] for g in group["gaps"][1:])


def _stock(code: str, **fields: object) -> dict[str, object]:
    return {
        "security_code": code, "data_status": "unavailable", "close": None,
        "change_pct": None, "amount": None, "close_trade_date": None, **fields,
    }


def _bar(
    code: str, close: str, pre_close: str | None, *, amount: str | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        code=code,
        close=Decimal(close),
        pre_close=Decimal(pre_close) if pre_close is not None else None,
        amount=Decimal(amount) if amount is not None else None,
        trade_date=DAY,
    )


def test_fill_close_uses_latest_prices_and_formats_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    licence = Mock(return_value=LICENCE_ID)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", licence)
    conn = Mock()
    # The database returns rows in ascending fetched_at order.
    conn.execute.return_value = [
        _bar(CURRENT, "10", "10"),
        _bar(REMOVED, "9.50", "10"),
        _bar(NO_PRE_CLOSE, "8.00", None),
        _bar(ZERO_PRE_CLOSE, "8.10", "0"),
        _bar(CURRENT, "12.345665", "10", amount="123.45"),
    ]
    stocks = [
        _stock(CURRENT),
        _stock(REMOVED, change_from_previous="removed"),
        _stock(NO_PRE_CLOSE),
        _stock(ZERO_PRE_CLOSE),
    ]

    assert service._fill_close(conn, OWNER, DAY, NOW, stocks) == [CLOSE_AT]

    licence.assert_called_once_with(conn, OWNER, NOW)
    conn.execute.assert_called_once()
    assert [(stock["close"], stock["change_pct"]) for stock in stocks] == [
        ("12.345665", "23.4567"),
        (None, None),
        ("8.00", None),
        ("8.10", None),
    ]
    assert (stocks[0]["amount"], stocks[0]["close_trade_date"]) == ("123.45", DAY.isoformat())
    assert stocks[0]["data_status"] == "partial"
    assert stocks[1] == _stock(REMOVED, change_from_previous="removed")
    assert conn.execute.call_args.args[0].compile().params["code_1"] == [
        CURRENT, NO_PRE_CLOSE, ZERO_PRE_CLOSE,
    ]


def test_fill_close_filters_out_ineligible_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        daily_snapshot, "active_licence_id", Mock(return_value=LICENCE_ID)
    )
    conn = Mock()
    # One synthetic code is suspended and the other has no bar on DAY.
    conn.execute.return_value = []
    stocks = [
        _stock(CURRENT),
        _stock(REMOVED),
    ]

    assert service._fill_close(conn, OWNER, DAY, NOW, stocks) == []

    assert [(stock["close"], stock["change_pct"]) for stock in stocks] == [
        (None, None)
    ] * 2
    conn.execute.assert_called_once()
    compiled = conn.execute.call_args.args[0].compile()
    sql = str(compiled)
    assert "FROM market.daily_bars" in sql
    assert "daily_bars.code IN (__[POSTCOMPILE_code_1])" in sql
    assert "daily_bars.trade_date = :trade_date_1" in sql
    assert "daily_bars.adj_type = :adj_type_1" in sql
    assert "daily_bars.source = :source_1" in sql
    assert "daily_bars.source_licence_id = :source_licence_id_1" in sql
    assert "daily_bars.fetched_at <= :fetched_at_1" in sql
    assert "daily_bars.fetched_at >= :fetched_at_2" in sql
    assert "daily_bars.is_suspended IS false" in sql
    assert "daily_bars.close > :close_1" in sql
    assert "ORDER BY market.daily_bars.fetched_at ASC" in sql
    assert compiled.params == {
        "code_1": [CURRENT, REMOVED],
        "trade_date_1": DAY,
        "adj_type_1": "none",
        "source_1": "mairui",
        "source_licence_id_1": LICENCE_ID,
        "fetched_at_1": dt.datetime.combine(DAY, dt.time(17, 30), BEIJING),
        "fetched_at_2": dt.datetime(2026, 11, 18, 17, 10, tzinfo=BEIJING),
        "close_1": 0,
    }


def test_fill_close_without_active_licence_does_not_query_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    licence = Mock(return_value=None)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", licence)
    conn = Mock()
    stock = _stock(CURRENT)

    assert service._fill_close(conn, OWNER, DAY, NOW, [stock]) == []

    licence.assert_called_once_with(conn, OWNER, NOW)
    conn.execute.assert_not_called()
    assert (stock["close"], stock["change_pct"]) == (None, None)


def test_fill_close_does_not_contribute_a_future_close_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daily_snapshot, "active_licence_id", Mock(return_value=LICENCE_ID))
    conn = Mock()
    # SQL cannot return this row before 15:00 because it requires a visible
    # fetch at or after 17:10. Inject a row to exercise the timestamp guard.
    conn.execute.return_value = [_bar(CURRENT, "8.00", None)]
    stock = _stock(CURRENT)
    before_close = CLOSE_AT - dt.timedelta(seconds=1)

    assert service._fill_close(conn, OWNER, DAY, before_close, [stock]) == []
    conn.execute.assert_called_once()


@pytest.mark.parametrize("dimension_hour", [None, 14, 16])
def test_build_leaves_removed_close_empty_and_merges_data_as_of(
    monkeypatch: pytest.MonkeyPatch, dimension_hour: int | None
) -> None:
    conn = MagicMock()
    other_result = MagicMock()
    other_result.scalars.return_value = [CURRENT]
    other_result.scalar_one_or_none.side_effect = [
        None,  # Pipeline analysis
        DAY - dt.timedelta(days=1),
        {
            "stocks": [
                {
                    "security_code": REMOVED,
                    "name": "Synthetic",
                    "data_status": "unavailable",
                }
            ]
        },
    ]
    other_result.scalar_one.return_value = 0
    bars = [_bar(CURRENT, "8.00", None, amount="250"), _bar(REMOVED, "7.50", None)]

    def execute(statement: Executable, *_: object) -> MagicMock | list[SimpleNamespace]:
        if isinstance(statement, Select) and statement.get_final_froms() == [daily_bars]:
            return bars
        return other_result

    conn.execute.side_effect = execute
    monkeypatch.setattr(
        daily_snapshot, "active_licence_id", Mock(return_value=LICENCE_ID)
    )
    monkeypatch.setattr(service, "select_account", Mock(return_value=None))
    monkeypatch.setattr(service, "latest", Mock(return_value=None))
    monkeypatch.setattr(
        reconciliation,
        "read",
        Mock(
            return_value={
                "status": "not_imported",
                "as_of": None,
                "diff_count": 0,
                "important_count": 0,
                    "account_snapshot_as_of": None,
                    "account_snapshot_stale": False,
            }
        ),
    )
    dimension_as_of = (
        CLOSE_AT.replace(hour=dimension_hour) if dimension_hour is not None else None
    )
    facts = [
        {
            "dimension": dimension,
            "facts": [],
            "feature_refs": [],
            "data_status": "partial" if dimension_as_of else "unavailable",
            "data_as_of": dimension_as_of,
            "gaps": [],
        }
        for dimension in Dimension
    ]
    monkeypatch.setattr(
        dimensions,
        "build_with_suspension",
        Mock(return_value=(uuid.UUID(int=3), facts, [], False)),
    )

    service.build(conn, OWNER, DAY, NOW)

    body = next(
        statement.compile().params["body"]
        for call in conn.execute.call_args_list
        if (statement := call.args[0]).is_insert and statement.table is daily_reports
    )
    current, removed = body["stocks"]
    assert (current["security_code"], current["close"]) == (CURRENT, "8.00")
    assert (current["amount"], current["close_trade_date"]) == ("250", DAY.isoformat())
    assert (
        removed["security_code"],
        removed["change_from_previous"],
        removed["close"],
    ) == (
        REMOVED,
        "removed",
        None,
    )
    assert removed["change_pct"] is removed["amount"] is removed["close_trade_date"] is None
    close_query = next(
        statement for call in conn.execute.call_args_list
        if isinstance(statement := call.args[0], Select)
        and statement.get_final_froms() == [daily_bars]
    )
    assert close_query.compile().params["code_1"] == [CURRENT]
    assert body["data_status"] == "partial"
    expected_as_of = (
        min(CLOSE_AT, dimension_as_of) if dimension_as_of is not None else CLOSE_AT
    )
    assert body["data_as_of"] == expected_as_of.isoformat()
