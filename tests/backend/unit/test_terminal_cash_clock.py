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
from app.db.tables.market import quotes_snapshot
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

    def concurrent_commit(reader, user, account, *, at=None):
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
        return select_account(reader, user, account, at=at)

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
    ("side", "balance", "qty", "assets", "pnl"),
    [
        ("buy", 8900, 200, 11100, "0.00"),
        ("buy", None, 200, None, None),
        ("sell", 10600, 50, 11150, "50.00"),
    ],
)
def test_intraday_then_backfilled_snapshot(
    rows, clock, business_config, side, balance, qty, assets, pnl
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
    assert (
        None if acc["total_assets"] is None else Decimal(acc["total_assets"])
    ) == assets
    assert (acc["pnl_day"], acc["cash_available"], acc["cash_available_basis"]) == (
        pnl,
        None,
        None,
    )
    assert acc["data_status"] == "partial"
    gaps = {g["key"] for g in body["gaps"]}
    assert ("cash" if balance is None else "account.cash_available") in gaps
    assert (body["rows"][0]["holding"]["weight_pct"] is None) == (assets is None)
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
    assert after["account"]["pnl_day"] == (pnl or "0.00")
    assert after["account"]["data_status"] == "fresh"


@pytest.mark.parametrize("receipt", [None, "10050", "10500"])
def test_same_second_prior_cash_needs_matching_receipt_or_later_balance(
    rows, clock, business_config, receipt
):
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
