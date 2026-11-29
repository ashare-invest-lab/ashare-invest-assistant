# ruff: noqa: S101
"""C5 contract checks using synthetic rows and offline SQL-shaped fixtures."""

from __future__ import annotations

import datetime as dt
import socket
import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import MagicMock, Mock

import pytest
from psycopg.errors import UndefinedTable
from sqlalchemy import Connection, Select, Table
from sqlalchemy.exc import ProgrammingError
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


class World:
    def __init__(self) -> None:
        self.conn = MagicMock(spec=Connection)
        self.conn.execute.side_effect = self.execute
        shares, cash = Decimal(100), Decimal(1000)
        holding = _Pos(qty=shares, cost_total=cash, sellable=shares, price_at=PRICE_AT)
        holding.price = Decimal(8)
        self.acc = _Acc(cash=cash, positions={HELD: holding})
        self.master = {HELD, WATCHED}
        self.watched = [WATCHED]
        self.quotes = {
            code: quotes_read.QuoteItem(
                security_code=code,
                name="虚构证券",
                price="11",
                t=PRICE_AT.isoformat(),
                data_status=DataStatus.FRESH,
                gaps=[],
            )
            for code in self.master
        }
        self.snapshot: SimpleNamespace | None = SimpleNamespace(
            id=SNAPSHOT, cash_balance=cash, cash_available=None
        )
        self.quantities: list[tuple[str, Decimal | None]] = [(HELD, shares)]
        self.closes = [(HELD, Decimal(10))]
        self.events: list[Event] = []
        self.cash_rows: list[tuple[str, Decimal]] = []
        self.cash_covered: bool | None = True
        self.cash_table_missing = False
        self.selects: dict[str, list[Select[tuple[object, ...]]]] = {}
        self.previous = Mock(return_value=BASE_DAY)
        self.latest_close = Mock(return_value=PRICE_AT)
        self.licence = Mock(return_value=LICENCE)
        self.quotes_read = Mock(
            side_effect=lambda conn, user, codes: quotes_read.QuotesResponse(
                items=[self.quotes[code] for code in codes if code in self.quotes]
            )
        )

    def execute(self, statement: Select[tuple[object, ...]]) -> MagicMock:
        source = statement.get_final_froms()[0]
        source = source.left if isinstance(source, Join) else source
        assert isinstance(source, Table)
        table = source.fullname
        self.selects.setdefault(table, []).append(statement)
        params = statement.compile().params
        result = MagicMock()
        if table == "app.watchlist_items":
            result.all.return_value = [SimpleNamespace(security_code=c) for c in self.watched]
        elif table == "app.user_realtime_prefs":
            result.scalar_one_or_none.return_value = self.watched[:1]
        elif table == "market.securities":
            codes = (code for code in params.get("code_1", self.master) if code in self.master)
            result.__iter__.return_value = [
                SimpleNamespace(code=c, type="stock", name="虚构证券") for c in codes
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
        elif table == "app.cash_movements":
            if self.cash_table_missing:
                raise ProgrammingError(str(statement), params, UndefinedTable())
            result.all.return_value = [row for row in self.cash_rows if row[0] in params["kind_1"]]
        elif table == "app.import_batches":
            if self.cash_covered is None:
                raise ProgrammingError(str(statement), params, UndefinedTable())
            result.first.return_value = (SNAPSHOT,) if self.cash_covered else None
        elif table == "app.notifications":
            result.scalar_one.return_value = 0
        elif table == "app.daily_reports":
            result.scalars.return_value.all.return_value = []
        else:
            pytest.fail(f"Unexpected query to {table}")
        return result

    def terminal(self, scope: str = "all", account_id: uuid.UUID | None = ACCOUNT) -> m.Terminal:
        return service.terminal(self.conn, USER, account_id, CLOCK, NOW, scope)

    def sql(self, table: str) -> str:
        (query,) = self.selects[table]
        return str(query.compile(compile_kwargs={"literal_binds": True})).replace(f"{table}.", "")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    state = World()
    monkeypatch.setattr(quotes_read, "read_quotes", state.quotes_read)
    monkeypatch.setattr(service, "_account", Mock(return_value=state.acc))
    monkeypatch.setattr(service, "previous_open_day", state.previous)
    monkeypatch.setattr(service, "latest_close_at", state.latest_close)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", state.licence)
    monkeypatch.setattr(products, "owned_suggestions", Mock(return_value={}))
    monkeypatch.setattr(products, "reasons", Mock(return_value=[]))
    return state


@pytest.mark.parametrize(
    ("cash", "qty", "price", "kind", "expected"),
    [
        (1000, 100, "11", None, "100.00"),
        (1200, 100, "11", "deposit", "100.00"),
        (800, 100, "11", "withdraw", "100.00"),
        (600, 140, "11", None, "140.00"),
        (1474, 60, "11", None, "134.00"),
        (1000, 100, "10", None, "0.00"),
        (1000, 100, "9.99999", None, "0.00"),
        (1000, 140, "11", "transfer_in", "140.00"),
        (1000, 60, "11", "transfer_out", "60.00"),
    ],
)
def test_contract_pnl_day(
    world: World, cash: int, qty: int, price: str, kind: str | None, expected: str
) -> None:
    world.acc.cash = Decimal(cash)
    world.acc.positions[HELD].qty = Decimal(qty)
    world.quotes[HELD].price = price
    if kind == "deposit" or kind == "withdraw":
        world.cash_rows = [(kind, Decimal(200)), ("dividend", Decimal(999))]
    elif kind is not None:
        world.events = [Event(kind, HELD, Decimal(40), Decimal(0))]
    result = world.terminal()
    assert result.trade_date == TRADE_DAY != NOW.date()
    assert result.account is not None
    assert result.account.pnl_day == expected
    assert result.account.data_status is result.data_status is DataStatus.FRESH
    assert not result.gaps


@pytest.mark.parametrize("covered", [True, False, None], ids=["batch", "no_batch", "no_table"])
def test_cash_journal_covered(world: World, covered: bool | None) -> None:
    world.cash_covered = covered
    assert pnl_day.cash_journal_covered(world.conn, ACCOUNT, TRADE_DAY) is bool(covered)
    sql = world.sql("app.import_batches")
    assert f"account_id = '{ACCOUNT.hex}'" in sql
    assert "status = 'committed'" in sql
    assert "reverted_at IS NULL" in sql
    assert "kind = 'cash_movements'" in sql


def test_scope_filters_rows_not_valuation_and_inputs_restore_pnl(world: World) -> None:
    world.closes.clear()
    missing = world.terminal("watchlist")
    assert missing.account is not None
    assert missing.account.data_status is missing.data_status is DataStatus.PARTIAL
    assert [item.key for item in missing.gaps] == ["account.pnl_day"]
    world.previous.assert_called_once_with(world.conn, TRADE_DAY)
    world.licence.assert_called_once_with(world.conn, USER, NOW)
    world.closes.append((HELD, Decimal(10)))
    full = world.terminal("all")
    watched = world.terminal("watchlist")
    holdings = world.terminal("holdings")
    assert full.account == watched.account == holdings.account
    assert full.account is not None
    assert (full.account.pnl_day, full.account.total_assets) == ("100.00", "2100")
    assert watched.gaps == full.gaps == []
    assert [row.security_code for row in watched.rows] == [WATCHED]
    assert [row.security_code for row in holdings.rows] == [HELD]
    assert holdings.rows[0].holding is not None
    assert holdings.rows[0].holding.pnl == "100"


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_missing_formula_term_is_not_zero(missing: int) -> None:
    terms: list[Decimal | None] = [Decimal(2000), Decimal(2000), Decimal(0)]
    assert pnl_day.compute_pnl_day(*terms) == 0
    terms[missing] = None
    assert pnl_day.compute_pnl_day(*terms) is None


@pytest.mark.parametrize(
    ("missing", "reason", "queries"),
    [
        ("cash", GapReason.USER_INPUT_MISSING, 0),
        ("estimated", GapReason.NO_SOURCE, 0),
        ("old_price", GapReason.NO_SOURCE, 0),
        ("undated_price", GapReason.NO_SOURCE, 0),
        ("calendar", GapReason.NO_SOURCE, 1),
        ("licence", GapReason.DATA_LICENCE_UNAVAILABLE, 2),
        ("snapshot", GapReason.USER_INPUT_MISSING, 3),
        ("base_cash", GapReason.USER_INPUT_MISSING, 3),
        ("quantity", GapReason.USER_INPUT_MISSING, 3),
        ("one_close", GapReason.NO_SOURCE, 3),
        ("transfer_quantity", GapReason.USER_INPUT_MISSING, 4),
        ("transfer_code", GapReason.USER_INPUT_MISSING, 4),
        ("transfer_close", GapReason.NO_SOURCE, 4),
        ("bonus_share", GapReason.NO_SOURCE, 4),
        ("rights", GapReason.NO_SOURCE, 4),
        ("cash_uncovered", GapReason.USER_INPUT_MISSING, 4),
        ("cash_table", GapReason.NO_SOURCE, 4),
    ],
)
def test_missing_input_short_circuits(
    world: World, missing: str, reason: GapReason, queries: int
) -> None:
    position, current_quote = world.acc.positions[HELD], world.quotes[HELD]
    updates = {
        "cash": (world.acc, "cash", None),
        "old_price": (current_quote, "t", (PRICE_AT - dt.timedelta(days=1)).isoformat()),
        "calendar": (world.previous, "return_value", None),
        "licence": (world.licence, "return_value", None),
        "snapshot": (world, "snapshot", None),
        "base_cash": (world.snapshot, "cash_balance", None),
        "transfer_quantity": (world, "events", [Event("transfer_out", HELD)]),
        "transfer_code": (world, "events", [Event("transfer_in", quantity=Decimal(1))]),
        "bonus_share": (world, "events", [Event("bonus_share")]),
        "rights": (world, "events", [Event("rights")]),
        "cash_uncovered": (world, "cash_covered", False),
        "cash_table": (world, "cash_table_missing", True),
    }
    if missing in updates:
        setattr(*updates[missing])
    elif missing == "estimated":
        del world.quotes[HELD]
        position.price = None
    elif missing == "undated_price":
        current_quote.t = position.price_at = None
    elif missing in {"quantity", "one_close"}:
        world.quantities.append((WATCHED, None if missing == "quantity" else Decimal(1)))
    elif missing == "transfer_close":
        world.events = [Event("transfer_in", WATCHED, Decimal(1), Decimal(0))]
        world.acc.positions[WATCHED] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    result = world.terminal()
    assert result.account is not None
    assert (result.account.pnl_day, result.account.data_status) == (None, DataStatus.PARTIAL)
    assert [item.reason for item in result.gaps if item.key == "account.pnl_day"] == [reason]
    if world.cash_table_missing:
        assert world.conn.begin_nested.return_value.__exit__.call_args.args[0] is ProgrammingError
    assert world.previous.call_count == int(queries >= 1)
    assert world.licence.call_count == int(queries >= 2)
    assert len(world.selects["app.broker_position_snapshots"]) == 1 + int(queries >= 3)
    assert len(world.selects.get("app.account_events", [])) == int(queries >= 4)


def test_account_staleness_uses_snapshot_price_when_quote_missing_time(world: World) -> None:
    world.quotes[HELD].t = None
    world.acc.positions[HELD].price = Decimal(11)
    world.latest_close.return_value = PRICE_AT + dt.timedelta(hours=14)
    result = world.terminal("watchlist")
    assert result.account is not None
    assert result.account.pnl_day == "100.00"
    assert result.account.data_status is result.data_status is DataStatus.STALE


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
    assert result.account.data_status is result.data_status is DataStatus.PARTIAL
    estimated = {row.security_code for row in result.rows if row.holding and row.holding.estimated}
    assert estimated == {BOND, UNKNOWN, WATCHED}
    expected_keys = {
        "positions.snapshot",
        "positions.sellable_qty",
        "positions.convertible_bond",
        "positions.unknown_security",
        "positions.price",
        "positions.cost",
        "account.pnl_day",
    }
    assert sorted(item.key for item in result.gaps) == sorted(expected_keys)


def test_empty_inputs_and_zero_assets(world: World) -> None:
    world.acc.positions.clear()
    world.watched.clear()
    world.acc.cash = None
    unavailable = world.terminal()
    assert unavailable.account is not None
    assert unavailable.account.data_status is unavailable.data_status is DataStatus.UNAVAILABLE
    no_account = world.terminal(account_id=None)
    assert (no_account.account, no_account.rows, no_account.gaps) == (None, [], [])
    assert no_account.data_status is DataStatus.FRESH
    world.acc.cash = Decimal(0)
    world.quantities.clear()
    assert world.snapshot is not None
    world.snapshot.cash_balance = Decimal(0)
    zero = world.terminal()
    assert zero.account is not None
    assert (zero.account.position_pct, zero.account.pnl_day) == (None, "0.00")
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
    recon = {"status": "not_imported", "as_of": None, "diff_count": 0, "important_count": 0}
    monkeypatch.setattr(service, "read_reconciliation", Mock(return_value=recon))
    monkeypatch.setattr(t_view, "today_trades", Mock(return_value={}))
    monkeypatch.setattr(t_view, "snapshot_basis", Mock(return_value=None))
    block_names = [
        "pending_plan_drafts",
        "released_reasons",
        "risk_flags",
        "invalidations_today",
        "alerts",
    ]
    blocks = {**dict.fromkeys(block_names, empty), "gaps": block_gaps, "evidence": []}
    monkeypatch.setattr(products, "blocks", Mock(return_value=blocks))
    assert world.terminal().data_status is DataStatus.STALE
    fresh = service.today(world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60)
    assert [item.security_code for item in fresh.focus.items] == [WATCHED]
    assert fresh.data_status is DataStatus.FRESH
    block_gaps.append(("alerts", "缺少提醒证据"))
    partial = service.today(world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60)
    assert partial.data_status is DataStatus.PARTIAL
    assert [item.key for item in partial.gaps] == ["alerts"]


@pytest.mark.parametrize("has_close", [True, False])
def test_base_total_queries_owner_visible_close(world: World, has_close: bool) -> None:
    world.quantities.append((WATCHED, Decimal(0)))
    world.closes = world.closes if has_close else []
    result = pnl_day.read_base_total(world.conn, ACCOUNT, BASE_DAY, LICENCE, NOW)
    assert result == (Decimal(2000) if has_close else None)
    snapshot = world.sql("app.broker_position_snapshots")
    assert f"account_id = '{ACCOUNT.hex}' AND app.import_batches.status = 'committed'" in snapshot
    snapshot_day = "CAST(timezone('Asia/Shanghai', coalesce(as_of, created_at)) AS DATE)"
    assert f"{snapshot_day} = '{BASE_DAY}'" in snapshot
    assert "ORDER BY version_no DESC\n LIMIT 1" in snapshot
    assert f"snapshot_id = '{SNAPSHOT.hex}'" in world.sql("app.broker_position_snapshot_items")
    where = world.sql("market.daily_bars").split("WHERE ", 1)[1]
    assert set(where.split(" AND ")) == {
        f"code IN ('{HELD}')",
        f"trade_date = '{BASE_DAY}'",
        "adj_type = 'none'",
        "source = 'mairui'",
        f"source_licence_id = '{LICENCE.hex}'",
        "is_suspended IS false",
        f"fetched_at >= '{BASE_DAY} 15:00:00+08:00'",
        f"fetched_at <= '{NOW}'",
        *(f"{field} IS NOT NULL" for field in ("open", "high", "low", "close")),
    }


@pytest.mark.parametrize(
    ("with_events", "covered", "licence_id", "expected"),
    [
        (True, True, LICENCE, 150),
        (True, False, LICENCE, 300),
        (False, True, LICENCE, 0),
        (False, True, None, 0),
        (False, False, LICENCE, GapReason.USER_INPUT_MISSING),
        (True, True, None, GapReason.DATA_LICENCE_UNAVAILABLE),
    ],
)
def test_read_net_flow_is_account_and_trade_day_scoped(
    world: World,
    with_events: bool,
    covered: bool,
    licence_id: uuid.UUID | None,
    expected: int | GapReason,
) -> None:
    world.cash_covered = covered
    if with_events:
        world.events = [
            Event("transfer_in", HELD, Decimal(20), Decimal(9999)),
            Event("transfer_out", HELD, Decimal(-5), Decimal(0)),
        ]
        world.events.extend(
            Event(kind, amount=Decimal(777))
            for kind in ("dividend", "interest", "fee", "ipo_allot", "other")
        )
        if not covered:
            world.cash_rows = [("deposit", Decimal(-200)), ("withdraw", Decimal(-50))]
    gaps: list[m.Gap] = []
    flow = pnl_day.read_net_flow(
        world.conn, ACCOUNT, TRADE_DAY, BASE_DAY, licence_id, NOW, gaps=gaps
    )
    assert (flow, [(gap.key, gap.reason) for gap in gaps]) == (
        (None, [("account.pnl_day", expected)])
        if isinstance(expected, GapReason)
        else (expected, [])
    )
    event_sql = world.sql("app.account_events")
    assert f"account_id = '{ACCOUNT.hex}' AND occurred_on = '{TRADE_DAY}'" in event_sql
    if expected == 300:
        sql = world.sql("app.cash_movements")
        assert f"account_id = '{ACCOUNT.hex}'" in sql
        assert f"timezone('Asia/Shanghai', occurred_at) AS DATE) = '{TRADE_DAY}'" in sql
        assert "kind IN ('deposit', 'withdraw')" in sql
    if not with_events or licence_id is None:
        assert "market.daily_bars" not in world.selects
    else:
        assert pnl_day.read_base_total(world.conn, ACCOUNT, BASE_DAY, LICENCE, NOW) == Decimal(2000)
        flow_close, base_close = (query.compile() for query in world.selects["market.daily_bars"])
        assert (str(flow_close), flow_close.params) == (str(base_close), base_close.params)
