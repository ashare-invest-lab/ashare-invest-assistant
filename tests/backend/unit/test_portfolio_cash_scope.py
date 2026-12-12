"""Portfolio account evidence against synthetic rows in a rollback-only PostgreSQL transaction."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.api.v1 import portfolio
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    holdings,
    import_batches,
    import_rows,
    trades,
)
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars
from sqlalchemy import insert

from tests.backend.unit import test_be_1710a_s1_terminal as fixture

rows = fixture.rows
db_engine = fixture.db_engine
clock = fixture.clock
block_upstream = fixture.block_upstream
CODE = "999991.SH"


@pytest.fixture(autouse=True)
def synthetic_clock(monkeypatch, clock):
    monkeypatch.setattr(fixture, "CODE", CODE)
    monkeypatch.setattr(
        fixture, "PRIOR_CLOSE_AT", fixture.slice1.at(fixture.DAY, "10:00")
    )
    monkeypatch.setattr(portfolio, "dt", fixture.slice1.aggregates.dt)


def read(rows, *ids):
    return portfolio.build_portfolio(rows.conn, list(ids), owner=rows.owner)


@pytest.mark.parametrize(
    "side,remaining,qty,expected_assets,weight",
    [
        ("buy", 8900, 200, "11100.00", "19.82"),
        ("sell", 10550, 50, "11100.00", "4.95"),
        ("buy", None, 200, None, None),
    ],
)
@pytest.mark.parametrize("bad_fee", [False, True])
def test_trade_and_aggregate(rows, side, remaining, qty, expected_assets, weight, bad_fee):
    batch, trade = uuid4(), uuid4()
    stamp = fixture.slice1.at(fixture.DAY, "14:40")
    quantity = 100 if side == "buy" else 50
    rows.conn.execute(insert(import_batches).values(
        id=batch, account_id=rows.account, user_id=rows.owner, status="committed",
        kind="trades", created_at=stamp, committed_at=stamp,
    ))
    rows.conn.execute(
        insert(trades).values(
            id=trade, import_batch_id=batch, import_row_no=1, amount=quantity * 11,
            commission=1 if bad_fee else None,
            account_id=rows.account,
            user_id=rows.owner,
            security_code=CODE,
            side=side,
            quantity=100 if side == "buy" else 50,
            price=11,
            source="import",
            trade_date=fixture.DAY,
            traded_at=fixture.slice1.at(fixture.DAY, "14:40"),
            cash_balance_after=remaining,
        )
    )
    rows.conn.execute(
        insert(import_rows).values(
            batch_id=batch, committed_trade_id=trade, kind="trade", status="ok", row_no=1,
            normalized={"trade_date": str(fixture.DAY), "trade_time": "14:40:00",
                        "security_code": CODE, "side": side, "qty": str(quantity),
                        "price": "11", "amount": str(quantity * 11),
                        "_balance": str(remaining) if remaining is not None else None},
        )
    )
    rows.conn.execute(
        holdings.update()
        .where(holdings.c.account_id == rows.account)
        .values(quantity=qty)
    )
    from tests.backend.unit.test_terminal_cash_clock import snapshot

    # An older unrelated movement and a newer positions-only statement cannot
    # invalidate an independently receipted final balance.
    from app.db.tables.accounts import cash_movements
    rows.conn.execute(insert(cash_movements).values(
        account_id=rows.account, occurred_at=fixture.slice1.at(fixture.DAY, "12:10"),
        kind="withdraw", amount=1,
    ))
    snapshot(rows, fixture.DAY, "15:10", 2, qty, None)
    value = read(rows, rows.account)
    if bad_fee:
        assert value["cash"] is value["total_assets"] is None
        assert any(g["key"] == "cash" for g in value["gaps"])
        return
    assert (value["cash"], value["total_assets"]) == (
        None if remaining is None else f"{remaining}.00",
        expected_assets,
    )
    row = value["positions"][0]
    # Today's 16:00 bar is preliminary. Only the prior 17:10 close qualifies.
    assert (row["market_value"], row["weight_pct"]) == (f"{qty * 11}.00", weight)
    assert value["data_status"] == "partial" and value["cash_available"] is None
    second = uuid4()
    rows.conn.execute(
        insert(accounts).values(id=second, user_id=rows.owner, name="合成副账户")
    )
    mixed = read(rows, rows.account, second)
    assert mixed["cash"] is None and mixed["total_assets"] is None
    assert mixed["positions"][0]["weight_pct"] is None
    assert mixed["positions"][0]["market_value"] == row["market_value"]
    assert any(g["key"] == "cash" and g["message"] for g in mixed["gaps"])
    if remaining is not None:
        assert value["cash_as_of"] and value["cash_verified_through"] is None
        rows.conn.execute(insert(cash_movements).values(
            account_id=rows.account, occurred_at=fixture.slice1.at(fixture.DAY, "15:30"),
            kind="deposit", amount=1,
        ))
        assert read(rows, rows.account)["cash"] is None


@pytest.mark.parametrize("reason", ["licence", "future_fetch", "suspended"])
def test_ineligible_daily_prices_fall_back_to_labelled_cost(rows, reason):
    if reason == "licence":
        rows.conn.execute(
            user_data_licences.update()
            .where(user_data_licences.c.id == rows.licence)
            .values(paused_until=fixture.slice1.at(fixture.DAY, "18:00"))
        )
    else:
        update = (
            {"fetched_at": fixture.slice1.at(fixture.DAY, "18:00")}
            if reason == "future_fetch"
            else {"is_suspended": True}
        )
        rows.conn.execute(
            daily_bars.update()
            .where(
                daily_bars.c.code == CODE, daily_bars.c.trade_date == fixture.PRIOR_DAY
            )
            .values(**update)
        )
    value = read(rows, rows.account)
    row = value["positions"][0]
    assert row["estimated"] and row["market_value"] is None and row["pnl"] is None
    assert value["total_assets"] == "10900.00" and value["data_status"] == "partial"
    gap = next(g for g in value["gaps"] if g["key"] == "positions.price")
    assert gap["reason"] == (
        "data_licence_unavailable" if reason == "licence" else "no_source"
    )


@pytest.mark.parametrize(
    "licenced,second_reference,total,mv,weight",
    [
        (False, None, "3700.00", None, "45.95"),
        (False, 8, "4300.00", "2300.00", "53.49"),
        (True, None, "5300.00", "3300.00", "62.26"),
    ],
)
def test_broker_references_stay_with_their_own_quantities(
    rows, licenced, second_reference, total, mv, weight
):
    second = uuid4()
    rows.conn.execute(
        insert(accounts).values(id=second, user_id=rows.owner, name="合成副户")
    )
    if not licenced:
        rows.conn.execute(
            user_data_licences.update()
            .where(user_data_licences.c.id == rows.licence)
            .values(paused_until=fixture.slice1.at(fixture.DAY, "18:00"))
        )
    for aid, qty, ref, stamp in [
        (rows.account, 100, 7, "15:00"),
        (second, 200, second_reference, "16:00"),
    ]:
        batch, sid = uuid4(), uuid4()
        rows.conn.execute(
            insert(import_batches).values(
                id=batch,
                user_id=rows.owner,
                account_id=aid,
                status="committed",
                kind="positions", created_at=fixture.QUERY_AT, committed_at=fixture.QUERY_AT,
            )
        )
        rows.conn.execute(
            insert(broker_position_snapshots).values(
                id=sid,
                import_batch_id=batch,
                account_id=aid,
                version_no=2, created_at=fixture.QUERY_AT,
                as_of=fixture.slice1.at(fixture.DAY, stamp),
                cash_balance=1000,
            )
        )
        rows.conn.execute(
            insert(broker_position_snapshot_items).values(
                snapshot_id=sid,
                security_code=CODE,
                quantity=qty,
                sellable_quantity=qty,
                broker_cost_price=5,
                last_price_ref=ref,
            )
        )
    value = read(rows, rows.account, second)
    a, b = (read(rows, aid) for aid in (rows.account, second))
    assert Decimal(value["total_assets"]) == Decimal(a["total_assets"]) + Decimal(
        b["total_assets"]
    )
    row = value["positions"][0]
    assert value["total_assets"] == total and row["qty"] == "300"
    assert row["market_value"] == mv and row["weight_pct"] == weight
    assert row["estimated"] == (mv is None) and (row["pnl"] is None) == (mv is None)
    assert value["data_status"] == "partial" and value["cash_available"] is None


def test_route_pins_read_only_snapshot_before_owner_selection(db_engine, monkeypatch):
    observed = []

    def scope(conn, _auth):
        observed.append(
            conn.exec_driver_sql(
                "select current_setting('transaction_isolation'), current_setting('transaction_read_only'), "
                "pg_current_snapshot()::text"
            ).one()
        )
        return []

    original = portfolio.build_portfolio

    def build(conn, ids, *, owner):
        scope(conn, owner)
        return original(conn, ids, owner=owner)

    monkeypatch.setattr(portfolio, "user_account_ids", scope)
    monkeypatch.setattr(portfolio, "build_portfolio", build)
    response = portfolio.get_portfolio(SimpleNamespace(user_id=uuid4()), db_engine)
    assert response.status_code == 200 and len(observed) == 2
    assert observed[0] == observed[1] and observed[0][:2] == ("repeatable read", "on")


def test_missing_cost_does_not_erase_confirmed_value_or_borrow_another_accounts_price(rows):
    second = uuid4()
    batch, sid = uuid4(), uuid4()
    rows.conn.execute(
        insert(accounts).values(id=second, user_id=rows.owner, name="合成副户")
    )
    rows.conn.execute(
        insert(import_batches).values(
            id=batch, account_id=second, user_id=rows.owner, status="committed", kind="positions", created_at=fixture.QUERY_AT, committed_at=fixture.QUERY_AT,
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshots).values(
            id=sid, account_id=second, import_batch_id=batch, version_no=1, created_at=fixture.QUERY_AT,
            as_of=fixture.slice1.at(fixture.DAY, "15:00"), cash_balance=10000,
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshot_items).values(
            snapshot_id=sid, security_code=CODE, quantity=100, sellable_quantity=100,
            broker_cost_price=5, last_price_ref=7,
        )
    )
    rows.conn.execute(
        holdings.update().where(holdings.c.account_id == rows.account).values(avg_cost=None)
    )
    confirmed = read(rows, rows.account, second)
    (row,) = confirmed["positions"]
    assert (confirmed["cash"], confirmed["total_assets"]) == ("20000.00", "22200.00")
    assert (row["market_value"], row["weight_pct"]) == ("2200.00", "9.91")
    assert row["cost_price"] == "0.0000" and row["cost_known"] is False
    (known,) = read(rows, second)["positions"]
    assert known["cost_price"] == "5.0000" and known["cost_known"] is True
    assert row["pnl"] is None and row["pnl_pct"] is None and not row["estimated"]
    assert confirmed["data_status"] == "partial"
    assert "positions.cost" in {gap["key"] for gap in confirmed["gaps"]}

    rows.conn.execute(
        user_data_licences.update()
        .where(user_data_licences.c.id == rows.licence)
        .values(paused_until=fixture.slice1.at(fixture.DAY, "18:00"))
    )
    assert read(rows, second)["total_assets"] == "10700.00"
    mixed = read(rows, rows.account, second)
    (row,) = mixed["positions"]
    assert mixed["cash"] == "20000.00" and mixed["total_assets"] is None
    assert row["qty"] == "200" and row["estimated"]
    assert row["cost_price"] == "0.0000" and row["cost_known"] is False
    assert row["market_value"] is None and row["weight_pct"] is None
    assert {"positions.cost", "positions.price"} <= {gap["key"] for gap in mixed["gaps"]}


def test_unknown_security_with_zero_cost_and_cash_has_no_weight(rows, monkeypatch):
    # The account is consistent but its security has no master record.
    account = uuid4()
    monkeypatch.setattr(fixture, "CODE", "999995.SZ")
    monkeypatch.setattr(fixture, "CASH", Decimal(0))
    monkeypatch.setattr(fixture, "COST", Decimal(0))
    fixture.seed_account(rows.conn, rows.owner, account)
    value = read(rows, account)
    (row,) = value["positions"]
    assert value["cash"] == value["total_assets"] == "0.00"
    assert row["estimated"] and row["security_type"] is None
    assert row["cost_price"] == "0.0000" and row["cost_known"] is True
    assert row["market_value"] is None and row["weight_pct"] is None
    assert value["data_status"] == "partial"
    gaps = {g["key"] for g in value["gaps"]}
    assert {"positions.unknown_security", "positions.weight_pct"} <= gaps
    assert "positions.cost" not in gaps


def test_unbatched_statement_keeps_quantities_without_proving_cash(rows, clock):
    from app.db.tables.market import trading_calendar

    conn = rows.conn
    aid, sid = uuid4(), uuid4()
    stamp = fixture.PRIOR_CLOSE_AT
    conn.execute(insert(accounts).values(
        id=aid, user_id=rows.owner, name="历史持仓", created_at=stamp,
    ))
    conn.execute(insert(broker_position_snapshots).values(
        id=sid, account_id=aid, as_of=stamp, created_at=stamp, version_no=1,
        cash_balance=100, cash_available=100,
    ))
    conn.execute(insert(broker_position_snapshot_items).values(
        snapshot_id=sid, security_code=CODE, quantity=1, sellable_quantity=1,
        broker_cost_price=1, last_price_ref=1,
    ))
    conn.execute(trading_calendar.delete().where(trading_calendar.c.date == fixture.DAY))
    result = read(rows, aid)
    assert [p["qty"] for p in result["positions"]] == ["1"]
    assert result["data_status"] == "stale"
    assert any(g["key"] == "account.calendar" for g in result["gaps"])
    assert all(result[k] is None for k in ("cash", "cash_available", "total_assets", "pnl_day"))


def test_creation_clock_alone_keeps_live_quantity_but_not_frozen_valuation(rows, clock):
    from app.aggregates.account_valuation import value_account

    conn, aid = rows.conn, rows.account
    late = fixture.slice1.at(fixture.DAY, "18:01")
    conn.execute(accounts.update().where(accounts.c.id == aid).values(created_at=late))
    live = value_account(conn, rows.owner, aid, fixture.DAY, clock.now)
    assert live.positions[CODE].qty == fixture.QUANTITY
    assert live.cash is live.cash_available is live.total is live.pnl_day is None
    frozen = value_account(conn, rows.owner, aid, fixture.DAY, clock.now, final_cut=late)
    assert not frozen.positions and frozen.cash is None


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({}, id="matched"),
        pytest.param({"trade_time": "14:41:00"}, id="wrong-time"),
        pytest.param({"qty": "101"}, id="wrong-quantity"),
        pytest.param({"amount": None}, id="both-amounts-missing"),
        pytest.param({"fee_total": "2"}, id="wrong-fee-total"),
        pytest.param({"price": "not-decimal"}, id="invalid-decimal"),
    ],
)
def test_last_trade_balance_requires_complete_broker_receipt(rows, clock, change):
    # 会让它失败的错误实现：只核末余额，接受缺失成交额、矛盾手续费或畸形数值。
    from app.importing.account_evidence import read_cash

    stamp = fixture.slice1.at(fixture.DAY, "14:40")
    batch, trade = uuid4(), uuid4()
    rows.conn.execute(insert(import_batches).values(
        id=batch, account_id=rows.account, user_id=rows.owner, status="committed",
        kind="trades", created_at=stamp, committed_at=stamp,
    ))
    rows.conn.execute(insert(trades).values(
        id=trade, account_id=rows.account, user_id=rows.owner, source="import",
        import_batch_id=batch, import_row_no=1, created_at=stamp,
        security_code=CODE, side="buy", trade_date=fixture.DAY, traded_at=stamp,
        quantity=100, price=11, amount=change.get("amount", 1100), commission=1,
        net_amount=-1101, cash_balance_after=8899,
    ))
    receipt = {
        "trade_date": str(fixture.DAY), "trade_time": "14:40:00", "security_code": CODE,
        "side": "buy", "qty": "100", "price": "11", "amount": "1100", "_commission": "1",
        "fee_total": "1", "net_amount": "-1101", "_balance": "8899",
    }
    rows.conn.execute(insert(import_rows).values(
        batch_id=batch, committed_trade_id=trade, kind="trade", status="ok", row_no=1,
        normalized=receipt | change,
    ))
    cash = read_cash(rows.conn, rows.account, None, clock.now)
    assert cash.available is None
    if change:
        assert cash.balance is cash.as_of is None
        assert cash.missing == "末笔交割单缺少唯一匹配的券商原收据。"
    else:
        assert cash.balance == 8899 and cash.as_of == stamp and cash.missing is None


def test_cash_snapshot_requires_batch_committed_by_cutoff(rows, clock):
    # 会让它失败的错误实现：仅比较快照自身时间，提前采信截点后才提交的批次。
    from datetime import timedelta

    from app.importing.account_evidence import read_cash
    from app.importing.pipeline import live_snapshots
    from sqlalchemy import literal

    snap = rows.conn.execute(
        live_snapshots(rows.account).add_columns(literal(False).label("assumed_time"))
    ).one()
    rows.conn.execute(
        import_batches.update().where(import_batches.c.id == snap.import_batch_id)
        .values(committed_at=clock.now)
    )
    early = read_cash(rows.conn, rows.account, snap, clock.now - timedelta(microseconds=1))
    assert early.balance is early.available is early.as_of is None
    assert early.missing == "余额快照的归属或可见时点无法核实。"
    current = read_cash(rows.conn, rows.account, snap, clock.now)
    assert current.balance == snap.cash_balance and current.as_of == snap.as_of
