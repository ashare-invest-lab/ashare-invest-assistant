"""持仓退役验收，authdb 在隔离 PostgreSQL 上创建独立库，账户和流水均为虚构。"""

# ruff: noqa: ANN001, ANN003, ANN201, ANN202, S101
from __future__ import annotations

import datetime as dt
import itertools
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import event, insert, select, text
from tests.backend.api_app.test_auth_t_b03 import app_client as app_client
from tests.backend.api_app.test_auth_t_b03 import authdb as authdb
from tests.backend.api_app.test_auth_t_b03 import mkuser as mkuser
from tests.backend.api_app.test_auth_t_b03 import session as session
from tests.backend.api_app.test_auth_t_b03 import sql as sql

from app.api.v1 import portfolio
from app.auth.deps import get_engine
from app.common.errors import AppError, ErrorCode
from app.db.tables.accounts import holdings, import_batches, import_rows, opening_positions, trades
from app.db.tables.market import securities
from app.features.horizon_sources import EmptyEvidenceProvider
from app.importing import pipeline
from app.reports import service as reports
from app.research import content
from app.strategy.horizon import inputs
from app.strategy.instances.service import attach_system

pytestmark = pytest.mark.integration
CODE = "699901.SH"
OTHER = "699902.SH"
DAY = dt.date(2026, 2, 3)
BIZ = ("quantity", "avg_cost", "realized_pnl", "last_trade_at")


@pytest.fixture(scope="module", autouse=True)
def forbid_delete(authdb):
    with authdb.engine.begin() as conn:
        conn.execute(
            text("""
            CREATE FUNCTION app.test_forbid_holdings_delete() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION 'holdings rows must survive rebuild'; END; $$;
            CREATE TRIGGER test_forbid_holdings_delete BEFORE DELETE ON app.holdings
            FOR EACH STATEMENT EXECUTE FUNCTION app.test_forbid_holdings_delete();
        """)
        )
        conn.execute(
            insert(securities),
            [
                {
                    "code": code,
                    "type": "stock",
                    "name": "虚构证券",
                    "exchange": "SH",
                    "board": "main",
                }
                for code in (CODE, OTHER)
            ],
        )


@pytest.fixture
def case(authdb, session, monkeypatch):
    owner, other = session(), session()
    for user in (owner, other):
        user.client.app.dependency_overrides[get_engine] = lambda: authdb.engine
    start = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)
    ticks = itertools.count()

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
            return (start + dt.timedelta(seconds=next(ticks))).astimezone(tz)

    monkeypatch.setattr(pipeline, "dt", SimpleNamespace(**(vars(dt) | {"datetime": Clock})))
    return authdb.engine, owner, account(owner), other, account(other)


def post(user, path, body=None, *, status=200):
    response = user.client.post(f"/api/v1{path}", json=body, headers={"X-CSRF-Token": user.csrf})
    assert response.status_code == status, response.text
    return response.json()


def account(user):
    body = {"alias": "虚构账户", "broker_name": "虚构券商"}
    return uuid.UUID(post(user, "/accounts", body, status=201)["id"])


def trade(user, aid, side, qty, price, *, when="09:30", **fields):
    body = {
        "account_id": str(aid),
        "security_code": CODE,
        "trade_date": str(DAY),
        "trade_time": when,
        "side": side,
        "qty": str(qty),
        "price": str(price),
        **fields,
    }
    return post(user, "/trades", body, status=201)["id"]


def void(user, trade_id):
    post(user, f"/trades/{trade_id}/void", {"reason": "虚构作废"})


def position(conn, aid):
    return conn.execute(select(holdings).filter_by(account_id=aid, security_code=CODE)).one()


def state(engine, aid):
    with engine.connect() as conn:
        return position(conn, aid)


def business(row):
    return tuple(row._mapping[key] for key in BIZ)


def batch(engine, user, aid, kind, rows, *, summary=None):
    bid = uuid.uuid4()
    with engine.begin() as conn:
        conn.execute(
            insert(import_batches).values(
                id=bid,
                user_id=user.user.id,
                account_id=aid,
                status="previewed",
                kind=kind,
                summary=summary,
            )
        )
        conn.execute(
            insert(import_rows),
            [
                {
                    "batch_id": bid,
                    "row_no": n,
                    "kind": row_kind,
                    "status": "ok",
                    "dedup_key": f"fiction-{bid}-{n}",
                    "dedup_status": "new",
                    "normalized": values,
                }
                for n, (row_kind, values) in enumerate(rows, 1)
            ],
        )
    return bid


def imported_trade(side, qty, price, when, *, code=CODE):
    return "trade", {
        "security_code": code,
        "trade_date": str(DAY),
        "trade_time": when,
        "side": side,
        "qty": str(qty),
        "price": str(price),
    }


def confirm(user, bid, *, status=200):
    body = {"mode": "all", "acknowledge_warnings": True}
    return post(user, f"/imports/{bid}/confirm", body, status=status)


def derive(conn, user, at):
    name = "user.has_position"
    got = inputs.collect(
        conn, user.user.id, CODE, [name], as_of=at, evidence_provider=EmptyEvidenceProvider()
    )
    return got.values[name], got.sources.get(name)


@pytest.fixture
def current_sql_null(authdb, session):
    owner = session()
    aid = account(owner)
    with authdb.engine.begin() as conn:
        conn.execute(
            insert(holdings).values(account_id=aid, security_code=CODE, quantity=37, rebuilt_at=None)
        )
    return owner


def visible_zero(conn, aid, as_of):
    conn.execute(
        insert(holdings).values(
            account_id=aid,
            security_code=CODE,
            quantity=0,
            rebuilt_at=as_of - dt.timedelta(seconds=1),
        )
    )


def test_horizon_current_sql_null_with_visible_zero(authdb, current_sql_null):
    owner = current_sql_null
    aid = account(owner)
    as_of = dt.datetime.now(dt.UTC)
    feature = "user.has_position"
    with authdb.engine.begin() as conn:
        visible_zero(conn, aid, as_of)
        got = inputs.collect(
            conn,
            owner.user.id,
            CODE,
            [feature],
            as_of=as_of,
            evidence_provider=EmptyEvidenceProvider(),
        )
    assert got.values[feature] is None
    assert got.sources == {}


@pytest.mark.parametrize("with_zero", [False, True], ids=["sole", "with_visible_zero"])
def test_rc2_current_sql_null(authdb, current_sql_null, make_settings, with_zero):
    owner = current_sql_null
    aid = account(owner) if with_zero else None
    as_of = dt.datetime.now(dt.UTC)
    settings = make_settings()
    assert settings.business.risk_controls.rc2_position_cap.enabled is True
    audit = content._Ev(as_of)
    with authdb.engine.begin() as conn:
        if aid is not None:
            visible_zero(conn, aid, as_of)
        fit = content._fit(conn, settings, owner.user.id, CODE, audit, as_of=as_of)
    assert fit["holdings_available"] is True
    assert fit["warnings"] == []
    assert all(item["key"] != "user.position_qty" for item in audit.items)


def test_retirement_and_revival_through_all_entries(case, make_settings):
    engine, owner, aid, other, other_id = case
    trade(other, other_id, "buy", 50, 17)
    untouched = state(engine, other_id)
    buy = trade(owner, aid, "buy", 100, 11)
    sell = trade(owner, aid, "sell", 100, 13, when="10:30")
    closed = state(engine, aid)
    assert business(closed) == (0, None, 200, dt.datetime(2026, 2, 3, 2, 30, tzinfo=dt.UTC))
    assert closed.retired_at is None
    with engine.connect() as conn:
        value, source = derive(conn, owner, closed.rebuilt_at)
        assert value is False
        assert source is not None
        assert CODE not in portfolio._account(conn, aid, DAY).positions
    void(owner, sell)
    positive = state(engine, aid)
    assert business(positive)[:3] == (100, 11, 0)
    void(owner, buy)
    retired = state(engine, aid)
    assert retired.retired_at == retired.rebuilt_at > positive.rebuilt_at
    assert retired.rebuild_batch_id is None
    assert business(retired) == business(positive)

    # 零数量期初让估值走账本分支，该证券本身从未进入保留集。
    with engine.begin() as conn:
        conn.execute(
            insert(opening_positions).values(
                account_id=aid, security_code=OTHER, quantity=0, cost_price=0, as_of_date=DAY
            )
        )
    snapshot = batch(
        engine,
        owner,
        aid,
        "positions",
        [("snapshot_position", {"security_code": OTHER, "qty": "9"})],
        summary={"snapshot": {"cash_balance": "50"}},
    )
    assert confirm(owner, snapshot)["written"]["snapshot_positions"] == 1
    repeated = state(engine, aid)
    assert repeated.retired_at == retired.retired_at
    assert business(repeated) == business(retired)
    assert repeated.rebuilt_at > retired.rebuilt_at
    assert repeated.rebuild_batch_id == snapshot
    assert state(engine, other_id) == untouched
    settings = make_settings()
    with engine.begin() as conn:
        assert portfolio._ledger_as_of(conn, [aid]) == repeated.rebuilt_at
        assert portfolio._account(conn, aid, DAY).positions == {}
        assert set(portfolio._account(conn, other_id, DAY).positions) == {CODE}
        assert conn.execute(select(holdings).filter_by(account_id=aid)).all() == [repeated]
        assert derive(conn, owner, repeated.rebuilt_at) == (None, None)
        reports.build(conn, owner.user.id, DAY, repeated.rebuilt_at)
        report = reports.latest(conn, owner.user.id, DAY).body
        assert report["stocks"] == []
        assert report["account"]["total_assets"] == "50.00"
        assert Decimal(report["account"]["position_pct"]) == 0
        assert report["account"]["pnl_day"] is None
        assert "account.pnl_day" in {gap["key"] for gap in report["gaps"]}
        audit = content._Ev(repeated.rebuilt_at)
        fit = content._fit(conn, settings, owner.user.id, CODE, audit, as_of=repeated.rebuilt_at)
        assert fit["holdings_available"]
        assert fit["warnings"] == []
        assert audit.items == []
        with pytest.raises(AppError) as exc:
            attach_system(
                conn, owner.user.id, aid, CODE, uuid.uuid4(), horizon="swing", risk_settings={}
            )
        assert exc.value.code is ErrorCode.INSTANCE_SCOPE_INVALID

    post(owner, f"/imports/{snapshot}/revert")
    newer = state(engine, aid)
    assert newer.rebuilt_at > repeated.rebuilt_at
    assert newer.rebuild_batch_id == snapshot
    assert newer.retired_at == retired.retired_at
    assert business(newer) == business(retired)
    imported = batch(
        engine,
        owner,
        aid,
        "trades",
        [imported_trade("buy", 20, 5, "09:35"), imported_trade("sell", 20, 8, "10:35")],
    )
    assert confirm(owner, imported)["written"]["trades"] == 2
    zero = state(engine, aid)
    assert zero.retired_at is None
    assert zero.rebuild_batch_id == imported
    assert business(zero) == (0, None, 60, dt.datetime(2026, 2, 3, 2, 35, tzinfo=dt.UTC))
    post(owner, f"/imports/{imported}/revert")
    vanished_again = state(engine, aid)
    assert vanished_again.retired_at == vanished_again.rebuilt_at > retired.retired_at
    assert business(vanished_again) == business(zero)
    assert vanished_again.rebuild_batch_id == imported

    fresh = trade(owner, aid, "buy", 42, 7, when="09:40")
    live = state(engine, aid)
    assert live.retired_at is None
    assert live.rebuild_batch_id is None
    assert business(live) == (42, 7, 0, dt.datetime(2026, 2, 3, 1, 40, tzinfo=dt.UTC))
    trade(owner, aid, "buy", 43, 9, when="09:41", corrects_trade_id=fresh, reason="虚构更正")
    corrected = state(engine, aid)
    assert corrected.retired_at is None
    assert corrected.rebuild_batch_id is None
    assert business(corrected) == (43, 9, 0, dt.datetime(2026, 2, 3, 1, 41, tzinfo=dt.UTC))
    side_account = account(owner)
    void(owner, trade(owner, side_account, "buy", 999, 10))
    assert state(engine, side_account).retired_at > corrected.rebuilt_at
    with engine.connect() as conn:
        assert derive(conn, owner, vanished_again.rebuilt_at) == (None, None)
        value, source = derive(conn, owner, corrected.rebuilt_at)
        assert value is True
        assert source is not None
        assert portfolio._account(conn, aid, DAY).positions[CODE].qty == 43
        audit = content._Ev(corrected.rebuilt_at)
        fit = content._fit(conn, settings, owner.user.id, CODE, audit, as_of=corrected.rebuilt_at)
        assert fit["holdings_available"]
        assert len(fit["warnings"]) == 1
        assert audit.items[0]["value"] == "43"
    assert state(engine, other_id) == untouched


@pytest.mark.parametrize("operation", ["confirm", "revert"])
def test_import_rolls_back_ledger_batch_and_holdings_after_upsert(case, operation):
    engine, owner, aid, _, _ = case
    trade(owner, aid, "buy", 10, 12)
    bid = batch(engine, owner, aid, "trades", [imported_trade("buy", 5, 12, "09:40")])
    reverting = operation == "revert"
    if reverting:
        confirm(owner, bid)

    def snapshot():
        with engine.connect() as conn:
            return (
                conn.execute(select(trades).filter_by(account_id=aid)).all(),
                conn.execute(select(import_batches).filter_by(id=bid)).one(),
                conn.execute(select(import_rows).filter_by(batch_id=bid)).all(),
                position(conn, aid),
            )

    before = snapshot()
    injected = []

    def fail_retirement(conn, _cursor, _sql, _params, context, _many):
        statement = context.compiled.statement if context.compiled is not None else None
        if statement is not None and statement.is_update and statement.table.name == holdings.name:
            assert position(conn, aid).quantity == (10 if reverting else 15)
            imported = conn.execute(select(trades).filter_by(import_batch_id=bid)).one()
            assert (imported.voided_at is not None) == reverting
            assert (
                conn.execute(select(import_rows).filter_by(batch_id=bid)).one().committed_trade_id
            )
            current_batch = conn.execute(select(import_batches).filter_by(id=bid)).one()
            assert current_batch.status == ("reverted" if reverting else "previewed")
            injected.append(True)
            raise RuntimeError("synthetic retirement failure")

    event.listen(engine, "before_cursor_execute", fail_retirement)
    try:
        if reverting:
            post(owner, f"/imports/{bid}/revert", status=500)
        else:
            confirm(owner, bid, status=500)
    finally:
        event.remove(engine, "before_cursor_execute", fail_retirement)
    assert injected == [True]
    assert snapshot() == before
    if reverting:
        assert post(owner, f"/imports/{bid}/revert")["status"] == "reverted"
    else:
        assert confirm(owner, bid)["written"]["trades"] == 1
    assert state(engine, aid).quantity == (10 if reverting else 15)


def test_trade_waits_for_import_through_commit(case, monkeypatch):
    engine, owner, aid, _, _ = case
    bid = batch(engine, owner, aid, "trades", [imported_trade("buy", 10, 12, "09:40")])
    entered, contender, release = Event(), Event(), Event()
    rebuild = pipeline.rebuild_holdings
    blocked_pids = []
    early_trade_writes = []

    def pause_after_rebuild(conn, account_id, *, batch_id=None):
        result = rebuild(conn, account_id, batch_id=batch_id)
        if batch_id == bid:
            entered.set()
            assert release.wait(10)
        return result

    def watch_lock(conn, _cursor, sql, _params, context, _many):
        if entered.is_set() and "FOR NO KEY UPDATE" in sql:
            blocked_pids.append(conn.connection.driver_connection.info.backend_pid)
            contender.set()
        if entered.is_set() and not release.is_set() and context.compiled is not None:
            statement = context.compiled.statement
            if statement.is_insert and statement.table.name == trades.name:
                early_trade_writes.append(True)

    monkeypatch.setattr(pipeline, "rebuild_holdings", pause_after_rebuild)
    event.listen(engine, "before_cursor_execute", watch_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            confirming = pool.submit(confirm, owner, bid)
            try:
                assert entered.wait(10)
                writing = pool.submit(trade, owner, aid, "buy", 5, 12)
                assert contender.wait(10)
                deadline = time.monotonic() + 5
                with engine.connect() as conn:
                    while not conn.scalar(
                        text("SELECT pg_blocking_pids(:pid)"), {"pid": blocked_pids[0]}
                    ):
                        assert time.monotonic() < deadline
                        time.sleep(0.01)
                    assert conn.execute(select(holdings).filter_by(account_id=aid)).first() is None
                    assert early_trade_writes == []
            finally:
                release.set()
            assert confirming.result(timeout=10)["written"]["trades"] == 1
            assert writing.result(timeout=10)
    finally:
        event.remove(engine, "before_cursor_execute", watch_lock)
    final = state(engine, aid)
    assert business(final) == (15, 12, 0, dt.datetime(2026, 2, 3, 1, 40, tzinfo=dt.UTC))
    assert final.retired_at is None
    assert final.rebuild_batch_id is None
