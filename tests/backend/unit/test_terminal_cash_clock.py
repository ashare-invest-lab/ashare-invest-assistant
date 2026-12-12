"""Current cash and position dates on the real terminal route, using isolated PostgreSQL."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, text

from app.api.v1 import aggregates
from app.auth import deps
from app.db.tables.accounts import (
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    holdings,
    import_batches,
    import_rows,
    trades,
)
from app.db.tables.market import daily_bars, quotes_snapshot
from app.db.read_snapshot import repeatable_read
from app.schemas.enums import MarketSession
from tests.backend.unit import test_be_1710a_s1_terminal as fixture

block_upstream = fixture.block_upstream
clock = fixture.clock
db_engine = fixture.db_engine
business_config = fixture.business_config
rows = fixture.rows

CODE = "999991.SH"


def test_read_snapshot_is_pinned_before_first_business_query(db_engine):
    visibility = text(
        "SELECT pg_visible_in_snapshot(CAST(:xid AS xid8), pg_current_snapshot())"
    )
    with db_engine.connect() as writer:
        xid = writer.exec_driver_sql("SELECT pg_current_xact_id()::text").scalar_one()
        with repeatable_read(db_engine) as reader:
            # The concurrent transaction finishes before any business SELECT on the reader.
            writer.commit()
            assert not reader.scalar(visibility, {"xid": xid})
            assert (
                reader.exec_driver_sql("SHOW transaction_isolation").scalar_one()
                == "repeatable read"
            )
            assert (
                reader.exec_driver_sql("SHOW transaction_read_only").scalar_one()
                == "on"
            )
        with repeatable_read(db_engine) as after:
            assert after.scalar(visibility, {"xid": xid})
        assert (
            writer.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "off"
        )


@pytest.fixture(autouse=True)
def synthetic_code(monkeypatch):
    monkeypatch.setattr(fixture, "CODE", CODE)


def test_terminal_pins_visibility_before_selecting_account(
    db_engine, clock, business_config, monkeypatch
):
    app = FastAPI()
    app.include_router(aggregates.router)
    owner = uuid4()
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=owner)
    app.dependency_overrides[deps.get_engine] = lambda: db_engine
    app.dependency_overrides[deps.get_settings] = lambda: fixture.slice1.settings_for(
        business_config, None
    )
    monkeypatch.setattr(
        aggregates,
        "market_clock",
        lambda *_: aggregates.models.MarketClock(
            trade_date=fixture.DAY,
            session=MarketSession.MORNING,
        ),
    )
    select_account = aggregates.service.select_account

    def concurrent_commit(reader, user, account):
        with db_engine.begin() as writer:
            xid = writer.exec_driver_sql(
                "SELECT pg_current_xact_id()::text"
            ).scalar_one()
        assert not reader.scalar(
            text(
                "SELECT pg_visible_in_snapshot(CAST(:xid AS xid8), pg_current_snapshot())"
            ),
            {"xid": xid},
        )
        return select_account(reader, user, account)

    monkeypatch.setattr(aggregates.service, "select_account", concurrent_commit)
    with TestClient(app) as client:
        first = client.get("/terminal")
        assert first.status_code == 200
        assert (
            client.get(
                "/terminal", headers={"If-None-Match": first.headers["etag"]}
            ).status_code
            == 304
        )


def snapshot(rows, day, time, version, qty, balance, available=None):
    batch, sid = uuid4(), uuid4()
    rows.conn.execute(
        insert(import_batches).values(
            id=batch,
            user_id=rows.owner,
            account_id=rows.account,
            status="committed",
            kind="positions",
            created_at=fixture.slice1.at(day, time),
            committed_at=fixture.slice1.at(day, time),
            snapshot_as_of=fixture.slice1.at(day, time),
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshots).values(
            id=sid,
            import_batch_id=batch,
            account_id=rows.account,
            as_of=fixture.slice1.at(day, time),
            created_at=fixture.slice1.at(day, time),
            version_no=version,
            cash_balance=balance,
            cash_available=available,
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshot_items).values(
            snapshot_id=sid,
            security_code=CODE,
            quantity=qty,
            sellable_quantity=qty,
        )
    )


@pytest.mark.parametrize(
    ("side", "balance", "qty"),
    [
        ("buy", 8900, 200),
        ("buy", None, 200),
        ("sell", 10600, 50),
    ],
)
def test_intraday_then_backfilled_snapshot(
    rows, clock, business_config, side, balance, qty
):
    day = fixture.DAY
    clock.now = fixture.slice1.at(day, "14:50")
    rows.conn.execute(
        insert(quotes_snapshot).values(
            code=CODE,
            ts=clock.now,
            fetched_at=clock.now,
            price=11,
            source="mairui",
            source_licence_id=rows.licence,
            batch_id=uuid4(),
        )
    )
    snapshot(rows, day, "10:00", 2, 100, 10000, 9800)
    rows.conn.execute(
        insert(trades).values(
            account_id=rows.account,
            user_id=rows.owner,
            security_code=CODE,
            side=side,
            quantity=100 if side == "buy" else 50,
            price=11 if side == "buy" else 12,
            source="manual",
            trade_date=day,
            traded_at=fixture.slice1.at(day, "14:40"),
            cash_balance_after=balance,
        )
    )
    rows.conn.execute(
        holdings.update()
        .where(holdings.c.account_id == rows.account)
        .values(quantity=qty)
    )
    body = fixture.api_get(rows, business_config, "/terminal")
    acc = body["account"]
    assert (
        body["session"] == "afternoon" and body["rows"][0]["quote"]["price"] is not None
    )
    assert acc["total_assets"] is None and acc["pnl_day"] is None
    assert acc["cash_available"] is None and acc["cash_available_basis"] is None
    assert acc["data_status"] == "partial"
    assert any(g["key"] == "cash" for g in body["gaps"])
    assert body["rows"][0]["holding"]["weight_pct"] is None
    # Same-day broker evidence restores a real available amount, including a verified zero.
    cash = balance if balance is not None else 8900
    snapshot(rows, day, "14:45", 3, qty, cash, 0)
    snapshot(rows, day, "09:40", 4, 100, 10001, 10000)
    # An older baseline statement entered later must not supersede the prior close either.
    snapshot(rows, fixture.PRIOR_DAY, "09:40", 5, 100, 10001, 10000)
    after = fixture.api_get(rows, business_config, "/terminal")
    assert Decimal(after["account"]["total_assets"]) == cash + qty * 11
    assert Decimal(after["account"]["cash_available"]) == 0
    assert after["account"]["cash_available_basis"] == "broker_available"
    assert after["account"]["pnl_day"] is None
    assert after["account"]["data_status"] == "partial"


@pytest.mark.parametrize("receipt", [None, "10050", "10500"])
def test_same_second_prior_cash_needs_matching_receipt_or_later_balance(
    rows, clock, business_config, receipt
):
    certify(rows, 11)
    prev, day = fixture.PRIOR_DAY, fixture.DAY
    stamp = fixture.slice1.at(prev, "16:15")
    batch = uuid4() if receipt is not None else None
    if batch is not None:
        rows.conn.execute(
            insert(import_batches).values(
                id=batch,
                user_id=rows.owner,
                account_id=rows.account,
                kind="cash_movements",
                status="committed",
                created_at=stamp,
                committed_at=stamp,
            )
        )
        rows.conn.execute(
            insert(import_rows).values(
                batch_id=batch,
                row_no=1,
                kind="cash_movement",
                status="ok",
                dedup_key="synth-1",
                normalized={
                    "occurred_on": str(prev),
                    "occurred_time": "16:15:00",
                    "amount": "500.00",
                    "kind": "deposit",
                    "balance_after": receipt,
                },
            )
        )
    rows.conn.execute(
        insert(cash_movements).values(
            import_batch_id=batch,
            dedup_key="synth-1",
            account_id=rows.account,
            kind="deposit",
            amount=500,
            occurred_at=fixture.slice1.at(prev, "16:15"),
        )
    )
    snapshot(rows, prev, "16:15", 2, 100, 10500, 10500)
    snapshot(rows, day, "16:00", 3, 100, 10500, 10500)
    rows.conn.execute(
        insert(quotes_snapshot).values(
            code=CODE,
            ts=clock.now,
            fetched_at=clock.now,
            price=11,
            source="mairui",
            source_licence_id=rows.licence,
            batch_id=uuid4(),
        )
    )
    first = fixture.api_get(rows, business_config, "/terminal")
    assert Decimal(first["account"]["total_assets"]) == 11600
    assert Decimal(first["account"]["cash_available"]) == 10500
    verified = receipt == "10500"
    assert first["account"]["pnl_day"] == ("0.00" if verified else None)
    assert first["account"]["data_status"] == ("fresh" if verified else "partial")
    assert any(gap["key"] == "account.pnl_day" for gap in first["gaps"]) != verified
    snapshot(rows, prev, "16:15:01", 4, 100, 10500, 10500)
    second = fixture.api_get(rows, business_config, "/terminal")
    assert second["account"]["pnl_day"] == "0.00"
    assert second["account"]["data_status"] == "fresh"

def certify(rows, close):
    rows.conn.execute(
        daily_bars.update().where(daily_bars.c.code == CODE, daily_bars.c.trade_date == fixture.DAY)
        .values(close=close, fetched_at=fixture.slice1.at(fixture.DAY, "17:10"))
    )
    rows.conn.execute(
        import_batches.update().where(import_batches.c.user_id == rows.owner,
                                      import_batches.c.coverage_source == "declared")
        .values(committed_at=fixture.QUERY_AT)
    )


@pytest.mark.parametrize("multiple", [False, True])
def test_projection_three_routes_and_frozen_revision(rows, clock, business_config, monkeypatch, multiple):
    import json
    from dataclasses import replace
    from app.api.v1 import daily_reports, portfolio
    from app.db.tables.accounts import accounts
    from app.reports import service
    from app.reports.models import ArchivedReport

    day, conn = fixture.DAY, rows.conn
    other, archived = uuid4(), uuid4()
    conn.execute(insert(accounts).values(
        id=archived, user_id=rows.owner, name="已归档", archived_at=clock.now,
    ))
    snapshot(rows, day, "16:00", 2, 100, 10000)
    if multiple:
        fixture.seed_account(conn, rows.owner, other)
        conn.execute(accounts.update().where(accounts.c.id == other)
                     .values(created_at=fixture.PRIOR_CLOSE_AT))
        snapshot(replace(rows, account=other), day, "16:10", 2, 100, 10000)
    certify(rows, 12)
    settings = fixture.slice1.settings_for(business_config, None)
    app = fixture.slice1.route_app(rows, settings)
    app.include_router(portfolio.router)
    app.include_router(daily_reports.router)
    app.dependency_overrides[deps.current_auth] = lambda: SimpleNamespace(user_id=rows.owner)
    monkeypatch.setattr(portfolio, "dt", fixture.slice1.aggregates.dt)
    monkeypatch.setattr(portfolio, "repeatable_read", lambda engine: engine.connect())
    url = f"/daily-reports/{day}"
    with TestClient(app) as client:
        def get(path):
            response = client.get(path)
            assert response.status_code == 200
            return response.json()

        first = service.build(conn, rows.owner, day, clock.now)
        frozen = service.latest(conn, rows.owner, day)
        ArchivedReport.model_validate_json(json.dumps(frozen.body))
        assert "combined_account" not in frozen.body and "cash_as_of" not in frozen.body["account"]
        terminal, report = get("/terminal"), get(url)
        for view, count in (
            (terminal["account"], 1), (report["account"], 1),
            (get(f"/portfolio?account_id={rows.account}"), 1),
            (get("/portfolio"), 1 + multiple),
            (terminal["combined_account"], 1 + multiple),
            (report["combined_account"], 1 + multiple),
        ):
            assert Decimal(view["cash"]) == count * 10000
            assert Decimal(view["total_assets"]) == count * 11200
            assert Decimal(view["position_pct"]) == Decimal(1200) / 11200 * 100
            assert Decimal(view["pnl_day"]) == count * 100
            assert view["cash_as_of"] == fixture.slice1.at(day, "16:00").isoformat()
            assert view["cash_verified_through"] == clock.now.isoformat()
            assert view.get("cash_available") is None
            mark, = view["marks"]
            assert mark["qty"] == str(100 * count) and Decimal(mark["value"]) == count * 1200
            assert mark["weight_pct"] == "10.71"
        if multiple:
            snapshot(replace(rows, account=other), day, "16:30", 3, 100, 10001)
            assert service.build(conn, rows.owner, day, clock.now) != first
            assert Decimal(get(url)["combined_account"]["cash"]) == 20001
            # An unmatched withdrawal affects the combined scope only.
            conn.execute(insert(cash_movements).values(
                account_id=other, occurred_at=fixture.slice1.at(day, "16:40"),
                kind="withdraw", amount=1,
            ))
            service.build(conn, rows.owner, day, clock.now)
            deficient = [get("/portfolio"), get("/terminal")["combined_account"],
                         get(url)["combined_account"]]
            gaps = []
            for view in deficient:
                assert all(view[k] is None for k in ("cash", "total_assets", "position_pct", "pnl_day"))
                gaps.append(next(g for g in view["gaps"] if g["key"] == "cash"))
            assert gaps[0] == gaps[1] == gaps[2]
            conn.execute(cash_movements.delete().where(cash_movements.c.account_id == other))
            conn.execute(accounts.update().where(accounts.c.id == rows.account)
                         .values(archived_at=clock.now))
            assert Decimal(get("/terminal")["account"]["cash"]) == 10001
            assert Decimal(get(url)["account"]["cash"]) == 10000
        monkeypatch.setattr(service, "latest", lambda *_: SimpleNamespace(
            body=frozen.body, summary={}, generated_at=frozen.generated_at,
        ))
        legacy = get(url)
        assert "combined_account" not in legacy and "cash_as_of" not in legacy["account"]

@pytest.mark.parametrize("case", ["rollback", "void", "late", "rebuilt"])
def test_projection_rejects_unreconstructable_ledger(rows, clock, case):
    from app.aggregates.account_valuation import value_account
    from app.reports import service

    day, conn = fixture.DAY, rows.conn
    snapshot(rows, day, "16:00", 2, 100, 10000)
    certify(rows, 12)
    late = fixture.slice1.at(day, "18:01")
    if case == "rollback":
        batch = conn.scalar(import_batches.select().with_only_columns(import_batches.c.id).where(
            import_batches.c.account_id == rows.account, import_batches.c.kind == "cash_movements"
        ))
        conn.execute(insert(cash_movements).values(
            account_id=rows.account, occurred_at=fixture.slice1.at(day, "15:30"),
            import_batch_id=batch, kind="deposit", amount=1,
        ))
        from app.importing.cash_movements import revert_cash
        revert_cash(conn, conn.execute(import_batches.select().where(import_batches.c.id == batch)).one(), late)
        assert conn.execute(cash_movements.select().where(cash_movements.c.account_id == rows.account)).first() is None
    elif case == "void":
        conn.execute(insert(trades).values(
            account_id=rows.account, user_id=rows.owner, trade_date=day, side="buy",
            price=11, quantity=100, security_code=CODE, source="manual", voided_at=late,
        ))
    elif case == "late":
        conn.execute(import_batches.update().where(import_batches.c.account_id == rows.account)
                     .values(committed_at=late))
    else:
        conn.execute(holdings.update().where(holdings.c.account_id == rows.account)
                     .values(rebuilt_at=late))
    account = value_account(conn, rows.owner, rows.account, day, clock.now)
    assert account.total is account.cash is account.pnl_day is None
    assert not account.positions
    service.build(conn, rows.owner, day, late, post_close_bar_recovery=True)
    row = service.latest(conn, rows.owner, day)
    assert row.body["account"] is None
    assert account.gaps[0] in row.body["gaps"]
    assert row.summary["account_valuation"]["combined_account"]["cash"] is None


@pytest.mark.parametrize("at,eligible", [("17:09", False), ("19:00", True), ("22:46", False)])
def test_projection_recovery_only_widens_same_day_close(rows, clock, at, eligible):
    from app.reports import service

    conn, day = rows.conn, fixture.DAY
    snapshot(rows, day, "16:00", 2, 100, 10000)
    certify(rows, 12)
    conn.execute(daily_bars.update().where(daily_bars.c.code == CODE, daily_bars.c.trade_date == day)
                 .values(fetched_at=fixture.slice1.at(day, at)))
    late = fixture.slice1.at(day, "23:00")
    service.build(conn, rows.owner, day, late)
    first = service.latest(conn, rows.owner, day)
    assert first.body["account"]["total_assets"] == "11100.00"
    assert first.body["account"]["pnl_day"] is None
    service.build(conn, rows.owner, day, late, post_close_bar_recovery=True)
    recovered = service.latest(conn, rows.owner, day)
    assert recovered.body["account"]["total_assets"] == ("11200.00" if eligible else "11100.00")
    assert recovered.body["account"]["pnl_day"] == ("100.00" if eligible else None)
    assert recovered.body["account"]["cash"] == first.body["account"]["cash"]


def test_projection_conflicting_snapshot_and_quantity_only(rows, clock):
    from app.aggregates.account_valuation import value_account

    def current():
        return value_account(rows.conn, rows.owner, rows.account, fixture.DAY, clock.now)

    snapshot(rows, fixture.DAY, "16:00", 2, 100, 0)
    snapshot(rows, fixture.DAY, "16:20", 3, 100, None)
    assert current().cash == 0
    assert current().cash_available is None
    assert current().cash_verified_through is None
    snapshot(rows, fixture.DAY, "16:00", 4, 100, 1)
    assert current().cash is None
