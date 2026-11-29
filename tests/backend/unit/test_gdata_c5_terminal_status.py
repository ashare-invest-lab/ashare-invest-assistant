# ruff: noqa: S101
"""C5 contract checks using synthetic rows and offline SQL-shaped fixtures."""

from __future__ import annotations

import datetime as dt
import socket
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import MagicMock, Mock

import pytest
from sqlalchemy import Connection, Select, Table
from sqlalchemy.sql.selectable import Join

from app.aggregates import models as m
from app.aggregates import pnl_day, products, service, t_view
from app.api.v1.portfolio import _Acc, _Pos
from app.marketdata import daily_snapshot, quotes_read
from app.schemas.enums import DataStatus, GapReason, MarketSession

USER, ACCOUNT, LICENCE, SNAPSHOT = (uuid.UUID(int=n) for n in range(1, 5))
HELD, WATCHED, BOND, UNKNOWN = "990001.SH", "990002.SH", "113999.SH", "990003.SH"
TRADE_DAY = dt.date(2026, 11, 27)
BASE_DAY = TRADE_DAY - dt.timedelta(days=1)
PRICE_AT = dt.datetime(2026, 11, 26, 17, tzinfo=dt.UTC)  # 北京周五凌晨
NOW = dt.datetime(2026, 11, 28, 8, tzinfo=dt.UTC)
CLOCK = m.MarketClock(trade_date=TRADE_DAY, session=MarketSession.NON_TRADING_DAY)


@pytest.fixture(autouse=True)
def deny_network(monkeypatch: pytest.MonkeyPatch) -> None:
    denied = Mock(side_effect=AssertionError("C5 fixtures must not connect to any service"))
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(socket, "create_connection", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)


class Event(NamedTuple):
    kind: str
    security_code: str | None = None
    quantity: Decimal | None = None
    amount: Decimal | None = None


@dataclass
class World:
    conn: MagicMock = field(default_factory=lambda: MagicMock(spec=Connection))
    acc: _Acc = field(default_factory=lambda: _Acc(cash=Decimal(1000)))
    master: set[str] = field(default_factory=lambda: {HELD, WATCHED})
    watched: list[str] = field(default_factory=lambda: [WATCHED])
    quotes: dict[str, quotes_read.QuoteItem] = field(default_factory=dict)
    snapshot: SimpleNamespace | None = field(
        default_factory=lambda: SimpleNamespace(
            id=SNAPSHOT, cash_balance=Decimal(1000), cash_available=None
        )
    )
    quantities: list[tuple[str, Decimal | None]] = field(
        default_factory=lambda: [(HELD, Decimal(100))]
    )
    closes: list[tuple[str, Decimal]] = field(default_factory=lambda: [(HELD, Decimal(10))])
    events: list[Event] = field(default_factory=list)
    selects: dict[str, list[Select[tuple[object, ...]]]] = field(default_factory=dict)
    previous: Mock = field(default_factory=lambda: Mock(return_value=BASE_DAY))
    latest_close: Mock = field(default_factory=lambda: Mock(return_value=PRICE_AT))
    licence: Mock = field(default_factory=lambda: Mock(return_value=LICENCE))
    quotes_read: Mock = field(default_factory=Mock)
    read_base: Mock = field(default_factory=lambda: Mock(wraps=pnl_day.read_base_total))
    read_flow: Mock = field(default_factory=lambda: Mock(wraps=pnl_day.read_net_flow))

    def execute(self, statement: Select[tuple[object, ...]]) -> MagicMock:
        assert statement.is_select
        source = statement.get_final_froms()[0]
        table_source = source.left if isinstance(source, Join) else source
        assert isinstance(table_source, Table)
        table = table_source.fullname
        self.selects.setdefault(table, []).append(statement)
        params = statement.compile().params
        result = MagicMock()
        if table == "app.watchlist_items":
            result.all.return_value = [SimpleNamespace(security_code=c) for c in self.watched]
        elif table == "app.user_realtime_prefs":
            result.scalar_one_or_none.return_value = self.watched[:1]
        elif table == "market.securities":
            result.__iter__.return_value = [
                SimpleNamespace(code=c, name="虚构证券", type="stock")
                for c in params.get("code_1", self.master)
                if c in self.master
            ]
        elif table == "app.broker_position_snapshots":
            result.first.return_value = self.snapshot
        elif table == "app.broker_position_snapshot_items":
            result.__iter__.return_value = self.quantities
        elif table == "market.daily_bars":
            result.all.return_value = [row for row in self.closes if row[0] in params["code_1"]]
        elif table == "app.account_events":
            columns = statement.selected_columns.keys()
            result.all.return_value = [
                tuple(getattr(event, key) for key in columns) for event in self.events
            ]
        elif table == "app.notifications":
            result.scalar_one.return_value = 0
        elif table == "app.daily_reports":
            result.scalars.return_value.all.return_value = []
        else:
            pytest.fail(f"Unexpected query to {table}")
        return result

    def terminal(self, scope: str = "all", account_id: uuid.UUID | None = ACCOUNT) -> m.Terminal:
        return service.terminal(self.conn, USER, account_id, CLOCK, NOW, scope)


def quote(code: str, price: str = "11", at: dt.datetime = PRICE_AT) -> quotes_read.QuoteItem:
    return quotes_read.QuoteItem(
        security_code=code,
        name="虚构证券",
        price=price,
        t=at.isoformat(),
        data_status=DataStatus.FRESH,
        gaps=[],
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    state = World()
    state.acc.positions[HELD] = _Pos(
        qty=Decimal(100),
        cost_total=Decimal(1000),
        sellable=Decimal(100),
        price=Decimal(8),
        price_at=PRICE_AT,
    )
    state.quotes = {HELD: quote(HELD), WATCHED: quote(WATCHED)}
    state.quotes_read.side_effect = lambda conn, user, codes: quotes_read.QuotesResponse(
        items=[state.quotes[code] for code in codes if code in state.quotes]
    )
    state.conn.execute.side_effect = state.execute
    monkeypatch.setattr(quotes_read, "read_quotes", state.quotes_read)
    monkeypatch.setattr(service, "_account", Mock(return_value=state.acc))
    monkeypatch.setattr(service, "previous_open_day", state.previous)
    monkeypatch.setattr(service, "latest_close_at", state.latest_close)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", state.licence)
    monkeypatch.setattr(pnl_day, "read_base_total", state.read_base)
    monkeypatch.setattr(pnl_day, "read_net_flow", state.read_flow)
    monkeypatch.setattr(products, "owned_suggestions", Mock(return_value={}))
    monkeypatch.setattr(products, "reasons", Mock(return_value=[]))
    return state


@pytest.mark.parametrize(
    ("cash", "qty", "price", "events", "expected"),
    [
        (1000, 100, "11", [], "100.00"),
        (600, 140, "11", [], "140.00"),
        (1474, 60, "11", [], "134.00"),
        (1000, 100, "10", [], "0.00"),
        (1000, 100, "9.99999", [], "0.00"),
        *[
            (1000, 140, "11", [Event("transfer_in", HELD, Decimal(40), amount)], "140.00")
            for amount in (Decimal(0), None, Decimal(9999))
        ],
        (1000, 60, "11", [Event("transfer_out", HELD, Decimal(40), Decimal(0))], "60.00"),
    ],
)
def test_contract_pnl_day(
    world: World,
    cash: int,
    qty: int,
    price: str,
    events: list[Event],
    expected: str,
) -> None:
    world.acc.cash = Decimal(cash)
    world.acc.positions[HELD].qty = Decimal(qty)
    world.quotes[HELD] = quote(HELD, price)
    world.events = events
    result = world.terminal()
    assert result.trade_date == TRADE_DAY != NOW.date()
    assert result.account is not None
    assert result.account.pnl_day == expected
    assert result.account.data_status is result.data_status is DataStatus.FRESH
    assert not {"aggregation", "account.pnl_day"} & {gap.key for gap in result.gaps}
    world.previous.assert_called_once_with(world.conn, TRADE_DAY)
    world.licence.assert_called_once_with(world.conn, USER, NOW)


def test_scope_filters_rows_not_valuation_and_inputs_restore_pnl(world: World) -> None:
    world.closes.clear()
    missing = world.terminal("watchlist")
    assert missing.account is not None
    assert missing.account.pnl_day is None
    assert missing.account.data_status is missing.data_status is DataStatus.PARTIAL
    assert [item.key for item in missing.gaps] == ["account.pnl_day"]
    world.closes.append((HELD, Decimal(10)))
    full = world.terminal("all")
    watched = world.terminal("watchlist")
    holdings = world.terminal("holdings")
    assert full.account == watched.account == holdings.account
    assert full.account is not None
    assert full.account.pnl_day == "100.00"
    assert full.account.total_assets == "2100"
    assert watched.gaps == full.gaps == []
    assert [row.security_code for row in watched.rows] == [WATCHED]
    assert [row.security_code for row in holdings.rows] == [HELD]
    assert holdings.rows[0].holding is not None
    assert holdings.rows[0].holding.pnl == "100"
    world.quotes_read.assert_called_with(world.conn, USER, (HELD,))
    assert world.quotes_read.call_args_list[-2].args == (world.conn, USER, (HELD, WATCHED))


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_missing_formula_term_is_not_zero(missing: int) -> None:
    terms: list[Decimal | None] = [Decimal(2000), Decimal(2000), Decimal(0)]
    assert pnl_day.compute_pnl_day(*terms) == Decimal(0)
    terms[missing] = None
    assert pnl_day.compute_pnl_day(*terms) is None


@pytest.mark.parametrize(
    ("missing", "reason", "queries"),
    [
        ("cash", GapReason.USER_INPUT_MISSING, (0, 0, 0, 0)),
        ("estimated", GapReason.NO_SOURCE, (0, 0, 0, 0)),
        ("old_price", GapReason.NO_SOURCE, (0, 0, 0, 0)),
        ("undated_price", GapReason.NO_SOURCE, (0, 0, 0, 0)),
        ("calendar", GapReason.NO_SOURCE, (1, 0, 0, 0)),
        ("licence", GapReason.DATA_LICENCE_UNAVAILABLE, (1, 1, 0, 0)),
        ("snapshot", GapReason.USER_INPUT_MISSING, (1, 1, 1, 0)),
        ("base_cash", GapReason.USER_INPUT_MISSING, (1, 1, 1, 0)),
        ("quantity", GapReason.USER_INPUT_MISSING, (1, 1, 1, 0)),
        ("one_close", GapReason.NO_SOURCE, (1, 1, 1, 0)),
        ("transfer_quantity", GapReason.USER_INPUT_MISSING, (1, 1, 1, 1)),
        ("transfer_code", GapReason.USER_INPUT_MISSING, (1, 1, 1, 1)),
        ("transfer_close", GapReason.NO_SOURCE, (1, 1, 1, 1)),
        ("bonus_share", GapReason.NO_SOURCE, (1, 1, 1, 1)),
        ("rights", GapReason.NO_SOURCE, (1, 1, 1, 1)),
    ],
)
def test_missing_input_short_circuits(
    world: World, missing: str, reason: GapReason, queries: tuple[int, ...]
) -> None:
    if missing == "cash":
        world.acc.cash = None
    elif missing == "estimated":
        del world.quotes[HELD]
        world.acc.positions[HELD].price = None
    elif missing == "old_price":
        world.quotes[HELD] = quote(HELD, at=PRICE_AT - dt.timedelta(days=1))
    elif missing == "undated_price":
        world.quotes[HELD].t = None
        world.acc.positions[HELD].price_at = None
    elif missing == "calendar":
        world.previous.return_value = None
    elif missing == "licence":
        world.licence.return_value = None
    elif missing == "snapshot":
        world.snapshot = None
    elif missing == "base_cash":
        assert world.snapshot is not None
        world.snapshot.cash_balance = None
    elif missing == "quantity":
        world.quantities.append((WATCHED, None))
    elif missing == "one_close":
        world.quantities.append((WATCHED, Decimal(1)))
    elif missing == "transfer_quantity":
        world.events = [Event("transfer_out", HELD, amount=Decimal(100))]
    elif missing == "transfer_code":
        world.events = [Event("transfer_in", quantity=Decimal(1), amount=Decimal(100))]
    elif missing == "transfer_close":
        world.events = [Event("transfer_in", WATCHED, Decimal(1), Decimal(0))]
        world.acc.positions[WATCHED] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    else:
        world.events = [Event(missing)]
    result = world.terminal()
    assert result.account is not None
    assert result.account.pnl_day is None
    assert result.account.data_status is DataStatus.PARTIAL
    details = [item for item in result.gaps if item.key == "account.pnl_day"]
    assert len(details) == 1
    assert details[0].reason is reason
    assert (
        tuple(
            mock.call_count
            for mock in (world.previous, world.licence, world.read_base, world.read_flow)
        )
        == queries
    )


def test_account_staleness_uses_snapshot_price_when_quote_missing_time(world: World) -> None:
    world.quotes[HELD].t = None
    world.acc.positions[HELD].price = Decimal(11)
    world.latest_close.return_value = PRICE_AT + dt.timedelta(hours=14)
    result = world.terminal("watchlist")
    assert result.account is not None
    assert result.account.pnl_day == "100.00"
    assert result.account.data_status is result.data_status is DataStatus.STALE
    world.latest_close.assert_called_once_with(world.conn, NOW)


def test_account_gaps_include_hidden_estimates_and_dedupe(world: World) -> None:
    world.acc.gaps = [
        {"key": key, "reason": "user_input_missing", "message": message}
        for key, message in (
            ("positions.snapshot", "快照太旧"),
            ("positions.sellable_qty", "可卖数量未知"),
            ("positions.sellable_qty", "可卖数量使用估算"),
        )
    ]
    world.acc.positions[HELD].cost_known = False
    world.acc.positions[BOND] = _Pos(qty=Decimal(1), cost_known=False, price=Decimal(99))
    world.acc.positions[UNKNOWN] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    world.quotes.pop(WATCHED)
    world.acc.positions[WATCHED] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    result = world.terminal()
    assert result.account is not None
    assert result.account.data_status is DataStatus.PARTIAL
    assert result.data_status is DataStatus.PARTIAL
    assert {row.security_code for row in result.rows if row.holding and row.holding.estimated} == {
        BOND,
        UNKNOWN,
        WATCHED,
    }
    keys = [item.key for item in result.gaps]
    assert len(keys) == len(set(keys))
    assert set(keys) == {
        "positions.snapshot",
        "positions.sellable_qty",
        "positions.convertible_bond",
        "positions.unknown_security",
        "positions.price",
        "positions.cost",
        "account.pnl_day",
    }


def test_empty_inputs_and_zero_assets(world: World) -> None:
    world.acc.positions.clear()
    world.watched.clear()
    world.acc.cash = None
    unavailable = world.terminal()
    assert unavailable.account is not None
    assert unavailable.account.data_status is unavailable.data_status is DataStatus.UNAVAILABLE
    no_account = world.terminal(account_id=None)
    assert no_account.account is None
    assert not no_account.rows
    assert not no_account.gaps
    assert no_account.data_status is DataStatus.FRESH
    world.acc.cash = Decimal(0)
    world.quantities.clear()
    assert world.snapshot is not None
    world.snapshot.cash_balance = Decimal(0)
    zero = world.terminal()
    assert zero.account is not None
    assert zero.account.position_pct is None
    assert zero.account.pnl_day == "0.00"
    assert zero.account.data_status is zero.data_status is DataStatus.FRESH


@pytest.mark.parametrize(
    ("account", "rows", "gap_key", "expected"),
    [
        (None, [], None, DataStatus.FRESH),
        (None, [DataStatus.UNAVAILABLE], None, DataStatus.PARTIAL),
        (DataStatus.UNAVAILABLE, [], "cash", DataStatus.UNAVAILABLE),
        (DataStatus.UNAVAILABLE, [DataStatus.FRESH], None, DataStatus.PARTIAL),
        (DataStatus.FRESH, [DataStatus.STALE], None, DataStatus.STALE),
        (DataStatus.FRESH, [DataStatus.FRESH], "exposure.sector", DataStatus.FRESH),
        (DataStatus.STALE, [DataStatus.FRESH], "alerts", DataStatus.PARTIAL),
    ],
)
def test_rollup(
    account: DataStatus | None, rows: list[DataStatus], gap_key: str | None, expected: DataStatus
) -> None:
    gaps = [service.gap(gap_key, "缺口")] if gap_key else []
    assert pnl_day.rollup_status(account, rows, gaps) is expected
    if gap_key == "exposure.sector":
        assert pnl_day.account_status(True, True, gaps) is DataStatus.FRESH


def test_today_rolls_up_focus_and_product_gaps(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.acc.positions.clear()
    world.quantities.clear()
    world.watched.append(HELD)
    world.quotes[HELD].data_status = DataStatus.STALE
    empty = {"items": [], "more": False}
    block_gaps: list[tuple[str, str]] = []
    monkeypatch.setattr(
        service,
        "read_reconciliation",
        Mock(
            return_value={
                "status": "not_imported",
                "as_of": None,
                "diff_count": 0,
                "important_count": 0,
            }
        ),
    )
    monkeypatch.setattr(t_view, "today_trades", Mock(return_value={}))
    monkeypatch.setattr(t_view, "snapshot_basis", Mock(return_value=None))
    monkeypatch.setattr(
        products,
        "blocks",
        Mock(
            return_value={
                **dict.fromkeys(
                    (
                        "pending_plan_drafts",
                        "released_reasons",
                        "risk_flags",
                        "invalidations_today",
                        "alerts",
                    ),
                    empty,
                ),
                "gaps": block_gaps,
                "evidence": [],
            }
        ),
    )
    assert world.terminal().data_status is DataStatus.STALE
    fresh = service.today(world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60)
    assert [item.security_code for item in fresh.focus.items] == [WATCHED]
    assert fresh.data_status is DataStatus.FRESH
    block_gaps.append(("alerts", "缺少提醒证据"))
    partial = service.today(world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60)
    assert partial.data_status is DataStatus.PARTIAL
    assert [item.key for item in partial.gaps] == ["alerts"]


@pytest.mark.parametrize("has_close", [True, False])
def test_read_base_total_queries_only_owner_visible_base_close(
    world: World, has_close: bool
) -> None:
    world.quantities.append((WATCHED, Decimal(0)))
    if not has_close:
        world.closes.clear()
    result = pnl_day.read_base_total(world.conn, ACCOUNT, BASE_DAY, LICENCE, NOW)
    assert result == (Decimal(2000) if has_close else None)
    (snapshot,) = world.selects["app.broker_position_snapshots"]
    snapshot_sql = str(snapshot)
    assert "timezone" in snapshot_sql
    assert "coalesce" in snapshot_sql
    assert "version_no DESC" in snapshot_sql
    assert "LIMIT" in snapshot_sql
    assert {ACCOUNT, BASE_DAY, "committed", "Asia/Shanghai"} <= set(
        snapshot.compile().params.values()
    )
    (items,) = world.selects["app.broker_position_snapshot_items"]
    assert items.compile().params["snapshot_id_1"] == SNAPSHOT
    (statement,) = world.selects["market.daily_bars"]
    compiled = statement.compile()
    sql = str(compiled)
    assert "daily_bars.trade_date =" in sql
    assert "daily_bars.source_licence_id =" in sql
    assert "daily_bars.fetched_at >=" in sql
    assert "daily_bars.fetched_at <=" in sql
    assert "daily_bars.is_suspended IS false" in sql
    assert all(
        f"daily_bars.{field} IS NOT NULL" in sql for field in ("open", "high", "low", "close")
    )
    assert compiled.params == {
        "code_1": [HELD],
        "trade_date_1": BASE_DAY,
        "adj_type_1": "none",
        "source_1": "mairui",
        "source_licence_id_1": LICENCE,
        "fetched_at_1": dt.datetime.combine(BASE_DAY, dt.time(7), dt.UTC),
        "fetched_at_2": NOW,
    }


@pytest.mark.parametrize(
    ("with_events", "licence_id", "expected"),
    [
        (True, LICENCE, Decimal(150)),
        (False, LICENCE, Decimal(0)),
        (False, None, Decimal(0)),
        (True, None, None),
    ],
)
def test_read_net_flow_is_account_and_trade_day_scoped(
    world: World, with_events: bool, licence_id: uuid.UUID | None, expected: Decimal | None
) -> None:
    if with_events:
        world.events = [
            Event("transfer_in", HELD, Decimal(20), Decimal(0)),
            Event("transfer_out", HELD, Decimal(-5), Decimal(0)),
        ]
        world.events.extend(
            Event(kind, amount=Decimal(777))
            for kind in ("dividend", "interest", "fee", "ipo_allot", "other")
        )
    gaps: list[m.Gap] = []
    assert (
        pnl_day.read_net_flow(world.conn, ACCOUNT, TRADE_DAY, BASE_DAY, licence_id, NOW, gaps=gaps)
        == expected
    )
    (statement,) = world.selects["app.account_events"]
    assert "account_events.account_id =" in str(statement)
    assert "account_events.occurred_on =" in str(statement)
    assert statement.compile().params == {"account_id_1": ACCOUNT, "occurred_on_1": TRADE_DAY}
    assert [(gap.key, gap.reason) for gap in gaps] == (
        [("account.pnl_day", GapReason.DATA_LICENCE_UNAVAILABLE)] if expected is None else []
    )
    if not with_events or licence_id is None:
        assert "market.daily_bars" not in world.selects
    else:
        assert pnl_day.read_base_total(world.conn, ACCOUNT, BASE_DAY, LICENCE, NOW) == Decimal(2000)
        flow_close, base_close = (query.compile() for query in world.selects["market.daily_bars"])
        assert str(flow_close) == str(base_close)
        assert flow_close.params == base_close.params
