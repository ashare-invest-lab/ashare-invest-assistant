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
CURRENT = "999901.SH"
REMOVED = "999902.SH"
NO_PRE_CLOSE = "999903.SH"
ZERO_PRE_CLOSE = "999904.SH"


def test_fill_close_uses_latest_prices_and_formats_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    licence = Mock(return_value=LICENCE_ID)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", licence)
    conn = Mock()
    # The database returns rows in ascending fetched_at order.
    conn.execute.return_value = [
        SimpleNamespace(code=CURRENT, close=Decimal(10), pre_close=Decimal(10)),
        SimpleNamespace(code=REMOVED, close=Decimal("9.50"), pre_close=Decimal(10)),
        SimpleNamespace(code=NO_PRE_CLOSE, close=Decimal("8.00"), pre_close=None),
        SimpleNamespace(code=ZERO_PRE_CLOSE, close=Decimal("8.10"), pre_close=Decimal(0)),
        SimpleNamespace(
            code=CURRENT, close=Decimal("12.345665"), pre_close=Decimal(10)
        ),
    ]
    stocks = [
        {"security_code": CURRENT, "close": None, "change_pct": None},
        {
            "security_code": REMOVED,
            "change_from_previous": "removed",
            "close": None,
            "change_pct": None,
        },
        {"security_code": NO_PRE_CLOSE, "close": None, "change_pct": None},
        {"security_code": ZERO_PRE_CLOSE, "close": None, "change_pct": None},
    ]

    assert service._fill_close(conn, OWNER, DAY, NOW, stocks) == [CLOSE_AT]

    licence.assert_called_once_with(conn, OWNER, NOW)
    conn.execute.assert_called_once()
    assert [(stock["close"], stock["change_pct"]) for stock in stocks] == [
        ("12.345665", "23.4567"),
        ("9.50", "-5.00"),
        ("8.00", None),
        ("8.10", None),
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
        {"security_code": CURRENT, "close": None, "change_pct": None},
        {"security_code": REMOVED, "close": None, "change_pct": None},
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
        "fetched_at_1": NOW,
        "fetched_at_2": dt.datetime(2026, 11, 18, 17, 10, tzinfo=BEIJING),
        "close_1": 0,
    }


def test_fill_close_without_active_licence_does_not_query_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    licence = Mock(return_value=None)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", licence)
    conn = Mock()
    stock = {"security_code": CURRENT, "close": None, "change_pct": None}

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
    conn.execute.return_value = [
        SimpleNamespace(code=CURRENT, close=Decimal("8.00"), pre_close=None)
    ]
    stock = {"security_code": CURRENT, "close": None, "change_pct": None}
    before_close = CLOSE_AT - dt.timedelta(seconds=1)

    assert service._fill_close(conn, OWNER, DAY, before_close, [stock]) == []
    conn.execute.assert_called_once()


@pytest.mark.parametrize("dimension_hour", [None, 14, 16])
def test_build_archives_removed_close_and_merges_data_as_of(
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
    bars = [SimpleNamespace(code=REMOVED, close=Decimal("7.50"), pre_close=None)]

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
    assert (current["security_code"], current["close"]) == (CURRENT, None)
    assert (
        removed["security_code"],
        removed["change_from_previous"],
        removed["close"],
    ) == (
        REMOVED,
        "removed",
        "7.50",
    )
    assert removed["change_pct"] is None
    assert body["data_status"] == "partial"
    expected_as_of = (
        min(CLOSE_AT, dimension_as_of) if dimension_as_of is not None else CLOSE_AT
    )
    assert body["data_as_of"] == expected_as_of.isoformat()
