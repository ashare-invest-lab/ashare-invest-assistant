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
from psycopg.errors import UndefinedColumn, UndefinedTable
from sqlalchemy import Connection, Select, Table
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.sql.selectable import Join

from app.aggregates import models as m
from app.aggregates import pnl_day, products, service, t_view
from app.api.v1.portfolio import _Acc, _Pos
from app.marketdata import daily_snapshot, quotes_read
from app.marketdata.quotes_read import QuoteItem, QuotesResponse
from app.schemas.enums import DataStatus, GapReason, MarketSession

type MissingSchema = type[UndefinedColumn | UndefinedTable]
type Coverage = list[tuple[dt.date | None, dt.date | None]]

MISSING_INPUT, NO_SOURCE = GapReason.USER_INPUT_MISSING, GapReason.NO_SOURCE
USER, ACCOUNT, LICENCE, SNAPSHOT = (uuid.UUID(int=n) for n in range(1, 5))
HELD, WATCHED, BOND, UNKNOWN = "990001.SH", "990002.SH", "113999.SH", "990003.SH"
TRADE_DAY = dt.date(2026, 11, 23)
BASE_DAY, SATURDAY, SUNDAY = (TRADE_DAY - dt.timedelta(days=n) for n in (3, 2, 1))
AFTER_DAY = TRADE_DAY + dt.timedelta(days=1)
PRICE_AT = dt.datetime(2026, 11, 22, 17, tzinfo=dt.UTC)  # 北京周一凌晨
NOW = dt.datetime(2026, 11, 28, 8, tzinfo=dt.UTC)
CLOCK = m.MarketClock(trade_date=TRADE_DAY, session=MarketSession.NON_TRADING_DAY)
STALE_THRESHOLD_S = 45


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
    occurred_on: dt.date = TRADE_DAY


class World:
    def __init__(self) -> None:
        self.conn = MagicMock(spec=Connection)
        self.conn.execute.side_effect = self.execute
        qty, cash = Decimal(100), Decimal(1000)
        holding = _Pos(qty=qty, cost_total=cash, sellable=qty, price_at=PRICE_AT, price=Decimal(8))
        self.acc = _Acc(cash=cash, positions={HELD: holding})
        self.watched = [WATCHED]
        self.quotes = {
            code: QuoteItem(
                security_code=code, name="虚构证券", data_status=DataStatus.FRESH, gaps=[]
            )
            for code in (HELD, WATCHED)
        }
        for quote in self.quotes.values():
            quote.price, quote.t = "11", PRICE_AT.isoformat()
        self.snapshot = SimpleNamespace(id=SNAPSHOT, cash_balance=cash, cash_available=None)
        self.quantities: list[tuple[str, Decimal | None]] = [(HELD, qty)]
        self.closes = {BASE_DAY: [(HELD, Decimal(10))], TRADE_DAY: [(HELD, Decimal(11))]}
        self.events: list[Event] = []
        self.cash_rows: list[tuple[dt.date, str, Decimal, str | None]] | MissingSchema = []
        self.coverage: Coverage | MissingSchema = [(BASE_DAY, TRADE_DAY)]
        self.selects: dict[str, list[Select[tuple[object, ...]]]] = {}
        self.previous = Mock(return_value=BASE_DAY)
        self.latest_close = Mock(return_value=PRICE_AT)
        self.licence = Mock(return_value=LICENCE)
        self.quote_cutoffs: list[dt.datetime | None] = []

    def read_quotes(
        self, _conn: Connection, _user: uuid.UUID, codes: tuple[str, ...], *,
        stale_threshold_s: int, as_of: dt.datetime | None = None,
    ) -> QuotesResponse:
        self.quote_cutoffs.append(as_of)
        return QuotesResponse(items=[self.quotes[code] for code in codes if code in self.quotes])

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
            codes = params.get("code_1", (HELD, WATCHED))
            result.__iter__.return_value = [
                SimpleNamespace(code=c, type="stock", name="虚构证券")
                for c in codes
                if c in (HELD, WATCHED)
            ]
        elif table == "app.broker_position_snapshots":
            result.first.return_value = self.snapshot
        elif table == "app.broker_position_snapshot_items":
            result.__iter__.return_value = self.quantities
        elif table == "market.daily_bars":
            closes = self.closes.get(params["trade_date_1"], [])
            result.all.return_value = [row for row in closes if row[0] in params["code_1"]]
        elif table == "app.account_events":
            first, last = params["occurred_on_1"], params.get("occurred_on_2")
            result.all.return_value = [
                event[:3]
                for event in self.events
                if (first < event.occurred_on <= last if last else event.occurred_on == first)
            ]
        elif table == "app.cash_movements":
            if isinstance(self.cash_rows, type):
                raise ProgrammingError(str(statement), params, self.cash_rows())
            allowed = params.get("kind_2", params["kind_1"])
            result.all.return_value = [
                (kind, amount, key)
                for day, kind, amount, key in self.cash_rows
                if params["param_1"] < day <= params["param_2"] and kind in allowed
            ]
        elif table == "app.import_batches":
            if isinstance(self.coverage, type):
                raise ProgrammingError(str(statement), params, self.coverage())
            result.all.return_value = self.coverage
        elif table == "app.notifications":
            result.scalar_one.return_value = 0
        elif table == "app.daily_reports":
            result.scalars.return_value.all.return_value = []
        else:
            pytest.fail(f"Unexpected query to {table}")
        return result

    def terminal(self, scope: str = "all", account_id: uuid.UUID | None = ACCOUNT) -> m.Terminal:
        return service.terminal(
            self.conn, USER, account_id, CLOCK, NOW, scope, stale_threshold_s=STALE_THRESHOLD_S
        )

    def sql(self, table: str, *, qualified: bool = False) -> str:
        (query,) = self.selects[table]
        sql = str(query.compile(compile_kwargs={"literal_binds": True}))
        return sql if qualified else sql.replace(f"{table}.", "")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    state = World()
    monkeypatch.setattr(quotes_read, "read_quotes", state.read_quotes)
    monkeypatch.setattr(service, "_account", Mock(return_value=state.acc))
    monkeypatch.setattr(service, "previous_open_day", state.previous)
    monkeypatch.setattr(service, "latest_close_at", state.latest_close)
    monkeypatch.setattr(daily_snapshot, "active_licence_id", state.licence)
    monkeypatch.setattr(products, "owned_suggestions", Mock(return_value={}))
    monkeypatch.setattr(products, "reasons", Mock(return_value=[]))
    return state


@pytest.mark.parametrize(
    ("cash", "qty", "price", "kind", "day", "expected"),
    [
        (1000, 100, "11", None, TRADE_DAY, "100.00"),
        (1200, 100, "11", "deposit", SATURDAY, "100.00"),
        (800, 100, "11", "withdraw", TRADE_DAY, "100.00"),
        (600, 140, "11", None, TRADE_DAY, "140.00"),
        (1474, 60, "11", None, TRADE_DAY, "134.00"),
        (1000, 100, "10", None, TRADE_DAY, "0.00"),
        (1000, 100, "9.99999", None, TRADE_DAY, "0.00"),
        (1000, 140, "11", "transfer_in", SUNDAY, "140.00"),
        (1000, 100, "11", "transfer_in", BASE_DAY, "100.00"),
        (1000, 100, "11", "transfer_in", AFTER_DAY, "100.00"),
        (1000, 60, "11", "transfer_out", TRADE_DAY, "60.00"),
    ],
)
def test_contract_pnl_day(
    world: World, cash: int, qty: int, price: str, kind: str | None, day: dt.date, expected: str
) -> None:
    world.acc.cash = Decimal(cash)
    world.acc.positions[HELD].qty = Decimal(qty)
    world.quotes[HELD].price = price
    if kind in ("deposit", "withdraw"):
        world.cash_rows = [(day, kind, Decimal(-200), None), (day, "dividend", Decimal(999), None)]
    elif kind is not None:
        world.events = [Event(kind, HELD, Decimal(40), Decimal(0), day)]
    result = world.terminal()
    assert result.trade_date == TRADE_DAY != NOW.date()
    assert (result.account.pnl_day if result.account else None) == expected
    assert result.account.data_status is result.data_status is DataStatus.FRESH
    assert not result.gaps
    if kind == "transfer_in" and day == SUNDAY:
        base_close, transfer_close = world.selects["market.daily_bars"]
        assert transfer_close.compare(base_close)


def test_post_close_marks_follow_the_valued_holdings(world: World) -> None:
    world.quotes[WATCHED] = world.quotes[WATCHED].model_copy(update={"post_close_snapshot": True})
    account = world.terminal().account
    assert account and account.post_close_snapshot_holdings == 0

    world.quotes[HELD] = world.quotes[HELD].model_copy(update={"post_close_snapshot": True})
    watched = world.terminal("watchlist")
    assert [row.security_code for row in watched.rows] == [WATCHED]
    assert watched.account and watched.account.post_close_snapshot_holdings == 1
    assert watched.account.total_assets == "2100"

    world.acc.cash = None
    unknown = world.terminal("holdings").account
    assert unknown and unknown.total_assets is None and unknown.post_close_snapshot_holdings == 1
    world.quotes[HELD].price = None  # Falls back to the broker holding's reference.
    fallback = world.terminal().account
    assert fallback and fallback.post_close_snapshot_holdings == 0
    world.acc.positions_verified = False
    unverified = world.terminal().account
    assert unverified and unverified.post_close_snapshot_holdings is None


def test_scope_filters_rows_not_valuation_and_inputs_restore_pnl(world: World) -> None:
    base_closes = world.closes.pop(BASE_DAY)
    missing = world.terminal("watchlist")
    assert missing.account.data_status is missing.data_status is DataStatus.PARTIAL
    assert [item.key for item in missing.gaps] == ["account.pnl_day"]
    world.previous.assert_called_once_with(world.conn, TRADE_DAY)
    world.licence.assert_called_once_with(world.conn, USER, NOW)
    world.closes[BASE_DAY] = base_closes
    full, watched, holdings = map(world.terminal, ("all", "watchlist", "holdings"))
    assert full.account == watched.account == holdings.account
    assert (full.account.pnl_day, full.account.total_assets) == ("100.00", "2100")
    assert watched.gaps == full.gaps == []
    assert [row.security_code for row in watched.rows] == [WATCHED]
    assert [row.security_code for row in holdings.rows] == [HELD]
    assert [row.holding.pnl for row in holdings.rows if row.holding] == ["100"]


@pytest.mark.parametrize("missing", [0, 1, 2])
def test_missing_formula_term_is_not_zero(missing: int) -> None:
    terms: list[Decimal | None] = [Decimal(2000), Decimal(2000), Decimal(0)]
    terms[missing] = None
    assert pnl_day.compute_pnl_day(*terms) is None


@pytest.mark.parametrize(
    ("field", "value", "reason", "queries"),
    [
        ("acc.cash", None, MISSING_INPUT, 0),
        ("estimated", None, NO_SOURCE, 0),
        ("old_price", (PRICE_AT - dt.timedelta(days=1)).isoformat(), NO_SOURCE, 0),
        ("undated_price", None, NO_SOURCE, 0),
        ("previous.return_value", None, NO_SOURCE, 1),
        ("licence.return_value", None, GapReason.DATA_LICENCE_UNAVAILABLE, 2),
        ("snapshot", None, MISSING_INPUT, 3),
        ("snapshot.cash_balance", None, MISSING_INPUT, 3),
        ("quantity", None, MISSING_INPUT, 3),
        ("quantity", Decimal(1), NO_SOURCE, 3),
        ("events", [Event("transfer_out", HELD)], MISSING_INPUT, 4),
        ("events", [Event("transfer_in", quantity=Decimal(1))], MISSING_INPUT, 4),
        ("transfer_close", None, NO_SOURCE, 4),
        ("events", [Event("bonus_share", occurred_on=SUNDAY)], NO_SOURCE, 4),
        ("events", [Event("rights", occurred_on=SUNDAY)], NO_SOURCE, 4),
        ("coverage", [], MISSING_INPUT, 4),
        ("cash_rows", UndefinedTable, NO_SOURCE, 4),
        ("cash_rows", UndefinedColumn, NO_SOURCE, 4),
    ],
)
def test_missing_input_short_circuits(
    world: World, field: str, value: object, reason: GapReason, queries: int
) -> None:
    position, current_quote = world.acc.positions[HELD], world.quotes[HELD]
    if field == "estimated":
        del world.quotes[HELD]
        position.price = None
    elif field == "undated_price":
        current_quote.t = position.price_at = None
    elif field == "old_price":
        current_quote.t = value
    elif field == "quantity":
        world.quantities.append((WATCHED, value))
    elif field == "transfer_close":
        world.events = [Event("transfer_in", WATCHED, Decimal(1), Decimal(0))]
        world.acc.positions[WATCHED] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    else:
        target, _, attr = field.rpartition(".")
        setattr(getattr(world, target) if target else world, attr, value)
    result = world.terminal()
    assert (result.account.pnl_day, result.account.data_status) == (None, DataStatus.PARTIAL)
    assert [item.reason for item in result.gaps if item.key == "account.pnl_day"] == [reason]
    if isinstance(world.cash_rows, type):
        assert world.conn.begin_nested.return_value.__exit__.call_args.args[0] is ProgrammingError
    assert world.previous.call_count == int(queries >= 1)
    assert world.licence.call_count == int(queries >= 2)
    assert len(world.selects.get("app.broker_position_snapshots", [])) == int(queries >= 3)
    assert len(world.selects.get("app.account_events", [])) == int(queries >= 4)


def test_account_staleness_uses_snapshot_price_when_quote_missing_time(world: World) -> None:
    world.quotes[HELD].t = None
    world.acc.positions[HELD].price = Decimal(11)
    world.latest_close.return_value = PRICE_AT + dt.timedelta(hours=14)
    result = world.terminal("watchlist")
    assert (result.account.pnl_day if result.account else None) == "100.00"
    assert result.account.data_status is result.data_status is DataStatus.STALE


def test_account_gaps_include_hidden_estimates_and_dedupe(world: World) -> None:
    world.acc.gaps = [
        {"key": "positions.snapshot", "reason": MISSING_INPUT, "message": "快照太旧"},
        {"key": "positions.sellable_qty", "reason": MISSING_INPUT, "message": "可卖数量未知"},
        {"key": "positions.sellable_qty", "reason": MISSING_INPUT, "message": "可卖数量使用估算"},
    ]
    world.acc.positions[HELD].cost_known = False
    world.acc.positions[BOND] = _Pos(qty=Decimal(1), cost_known=False, price=Decimal(99))
    world.acc.positions[UNKNOWN] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    world.quotes.pop(WATCHED)
    world.acc.positions[WATCHED] = _Pos(qty=Decimal(1), cost_total=Decimal(10))
    result = world.terminal()
    assert result.account.data_status is result.data_status is DataStatus.PARTIAL
    estimated = {row.security_code for row in result.rows if row.holding and row.holding.estimated}
    assert estimated == {BOND, UNKNOWN, WATCHED}
    assert sorted(item.key for item in result.gaps) == [
        "account.pnl_day",
        "positions.convertible_bond",
        "positions.cost",
        "positions.price",
        "positions.sellable_qty",
        "positions.snapshot",
        "positions.unknown_security",
    ]


def test_empty_inputs_and_zero_assets(world: World) -> None:
    world.acc.positions.clear()
    world.watched.clear()
    world.acc.cash = None
    unavailable = world.terminal()
    assert unavailable.account.data_status is unavailable.data_status is DataStatus.UNAVAILABLE
    no_account = world.terminal(account_id=None)
    assert (no_account.account, no_account.rows, no_account.gaps) == (None, [], [])
    assert no_account.data_status is DataStatus.FRESH
    world.acc.cash = Decimal(0)
    world.quantities.clear()
    world.snapshot.cash_balance = Decimal(0)
    zero = world.terminal()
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


def test_today_focus_and_product_gaps(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.acc.positions.clear()
    world.quantities.clear()
    world.watched.append(HELD)
    world.quotes[HELD].data_status = DataStatus.STALE
    empty = {"items": [], "more": False}
    block_gaps: list[tuple[str, str]] = []
    recon = {
        "status": "not_imported",
        "as_of": None,
        "diff_count": 0,
        "important_count": 0,
        "account_snapshot_as_of": None,
        "account_snapshot_stale": False,
    }
    monkeypatch.setattr(service, "read_reconciliation", Mock(return_value=recon))
    monkeypatch.setattr(t_view, "today_trades", Mock(return_value={}))
    monkeypatch.setattr(t_view, "snapshot_basis", Mock(return_value=None))
    names = ["pending_plan_drafts", "released_reasons", "risk_flags", "invalidations_today"]
    blocks = dict.fromkeys(names, empty) | {"alerts": empty, "gaps": block_gaps, "evidence": []}
    monkeypatch.setattr(products, "blocks", Mock(return_value=blocks))
    assert world.terminal().data_status is DataStatus.STALE
    fresh = service.today(
        world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60, stale_threshold_s=STALE_THRESHOLD_S
    )
    assert [item.security_code for item in fresh.focus.items] == [WATCHED]
    assert fresh.data_status is DataStatus.FRESH
    block_gaps.append(("alerts", "缺少提醒证据"))
    partial = service.today(
        world.conn, USER, ACCOUNT, CLOCK, NOW, interval_s=60, stale_threshold_s=STALE_THRESHOLD_S
    )
    assert partial.data_status is DataStatus.PARTIAL
    assert [item.key for item in partial.gaps] == ["alerts"]
    assert world.quote_cutoffs == [None, NOW, NOW]


@pytest.mark.parametrize("close", [Decimal(10), None])
def test_base_total_queries_owner_visible_close(world: World, close: Decimal | None) -> None:
    world.quantities.append((WATCHED, Decimal(0)))
    world.closes[BASE_DAY] = [] if close is None else [(HELD, close)]
    result = pnl_day.read_base_total(world.conn, ACCOUNT, BASE_DAY, LICENCE, NOW)
    assert result == (Decimal(2000) if close else None)
    snapshot = world.sql("app.broker_position_snapshots")
    assert f"account_id = '{ACCOUNT.hex}' AND app.import_batches.status = 'committed'" in snapshot
    snapshot_day = "CAST(timezone('Asia/Shanghai', as_of) AS DATE)"
    assert f"{snapshot_day} = '{BASE_DAY}'" in snapshot
    assert "ORDER BY as_of DESC, version_no DESC\n LIMIT 1" in snapshot
    assert f"snapshot_id = '{SNAPSHOT.hex}'" in world.sql("app.broker_position_snapshot_items")
    where = world.sql("market.daily_bars").split("WHERE ", 1)[1]
    assert set(where.split(" AND ")) == {
        f"code IN ('{HELD}')",
        f"trade_date = '{BASE_DAY}'",
        "adj_type = 'none'",
        "source = 'mairui'",
        f"source_licence_id = '{LICENCE.hex}'",
        "is_suspended IS false",
        "close > 0",
        "close < Infinity",
        "fetched_at >= ((trade_date + '17:10:00') AT TIME ZONE 'Asia/Shanghai')",
        f"fetched_at <= '{NOW}'",
        *(f"{field} IS NOT NULL" for field in ("open", "high", "low", "close")),
    }


@pytest.mark.parametrize(
    ("with_events", "licence_id", "coverage", "keys", "expected"),
    [
        (True, LICENCE, None, (), 150),
        (False, LICENCE, None, (), 0),
        (False, None, None, (), 0),
        (True, None, None, (), GapReason.DATA_LICENCE_UNAVAILABLE),
        (True, LICENCE, [], (), MISSING_INPUT),
        (False, LICENCE, [(SATURDAY, SATURDAY), (TRADE_DAY, TRADE_DAY)], (), MISSING_INPUT),
        (False, LICENCE, [(SATURDAY, SUNDAY)], (), MISSING_INPUT),
        (False, LICENCE, [(None, TRADE_DAY)], (), MISSING_INPUT),
        (False, LICENCE, [(SATURDAY, None)], (), MISSING_INPUT),
        (False, LICENCE, UndefinedTable, (), MISSING_INPUT),
        (False, LICENCE, UndefinedColumn, (), MISSING_INPUT),
        (False, LICENCE, [(SUNDAY, TRADE_DAY), (SATURDAY, SUNDAY)], ("a",), 200),
        (False, LICENCE, [(BASE_DAY, SUNDAY), (SATURDAY, TRADE_DAY)], ("a", "a"), 200),
        (False, LICENCE, [(SATURDAY, TRADE_DAY)], ("a",), 200),  # 首批回滚后仍保留后批副本
        (False, LICENCE, None, ("a", "b"), 400),
        (False, LICENCE, None, (None, None), 400),
    ],
)
def test_read_net_flow_is_account_and_window_scoped(
    world: World,
    with_events: bool,
    licence_id: uuid.UUID | None,
    coverage: Coverage | MissingSchema | None,
    keys: tuple[str | None, ...],
    expected: int | GapReason,
) -> None:
    world.coverage = world.coverage if coverage is None else coverage
    world.cash_rows = [(SATURDAY, "deposit", Decimal(-200), key) for key in keys]
    world.cash_rows.append((BASE_DAY, "withdraw", Decimal(200), "base"))
    if with_events:
        internal = ("dividend", "interest", "fee", "ipo_allot", "other")
        world.events = [
            Event("transfer_in", HELD, Decimal(20), Decimal(9999)),
            Event("transfer_out", HELD, Decimal(-5), Decimal(0)),
            *(Event(kind, amount=Decimal(777)) for kind in internal),
        ]
    gaps: list[m.Gap] = []
    flow = pnl_day.read_net_flow(
        world.conn, ACCOUNT, TRADE_DAY, BASE_DAY, licence_id, NOW, gaps=gaps
    )
    if isinstance(expected, GapReason):
        assert (flow, "app.cash_movements" in world.selects) == (None, False)
        assert [(gap.key, gap.reason) for gap in gaps] == [("account.pnl_day", expected)]
    else:
        assert (flow, gaps) == (expected, [])
    event_window = f"occurred_on > '{BASE_DAY}' AND occurred_on <= '{TRADE_DAY}'"
    assert f"account_id = '{ACCOUNT.hex}' AND {event_window}" in world.sql("app.account_events")
    assert ("market.daily_bars" in world.selects) == (with_events and licence_id is not None)
    if keys:
        batches = world.sql("app.import_batches")
        assert f"account_id = '{ACCOUNT.hex}'" in batches
        assert f"coverage_from <= '{TRADE_DAY}' AND coverage_to > '{BASE_DAY}'" in batches
        assert "status = 'committed' AND reverted_at IS NULL AND kind = 'cash_movements'" in batches
        cash = world.sql("app.cash_movements", qualified=True)
        c, b = "app.cash_movements", "app.import_batches"
        join, _, where = cash.partition("\nWHERE ")
        assert f"SELECT {c}.kind, {c}.amount, {c}.dedup_key" in join
        assert (
            f"JOIN {b} ON {b}.id = {c}.import_batch_id AND {b}.account_id = '{ACCOUNT.hex}'" in join
        )
        assert f"{b}.status = 'committed' AND {b}.reverted_at IS NULL" in join
        assert f"AND {b}.kind = 'cash_movements'" in join
        local = f"CAST(timezone('Asia/Shanghai', {c}.occurred_at) AS DATE)"
        assert f"{c}.account_id = '{ACCOUNT.hex}'" in where
        assert f"{local} > '{BASE_DAY}' AND {local} <= '{TRADE_DAY}'" in where
        assert f"{c}.kind IN ('deposit', 'withdraw')" in where
