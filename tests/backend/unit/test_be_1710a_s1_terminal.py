"""G-BE-1710-A §S1 acceptance with fictional rows in isolated PostgreSQL."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import pytest
from app.aggregates import service
from app.aggregates.calendar import market_clock
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    cash_movements,
    holdings,
    import_batches,
    opening_positions,
)
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, quotes_snapshot, securities, trading_calendar
from app.db.tables.ops import ingest_request_log
from app.db.tables.realtime import user_realtime_prefs
from app.db.tables.research import watchlist_items
from app.db.tables.users import users
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from psycopg.errors import UndefinedTable
from sqlalchemy import Connection, Engine, create_engine, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError, ProgrammingError

from tests.backend.unit import test_slice1_dailyuse as slice1

block_upstream = slice1.block_upstream
business_config = slice1.business_config
clock = slice1.clock

CODE = "999993.SH"
DAY, PRIOR_DAY = slice1.DAY, slice1.PREVIOUS
QUERY_AT = slice1.at(DAY, "17:30")
PRIOR_CLOSE_AT = slice1.at(PRIOR_DAY, "15:00")
EARLY_PRICE = Decimal(12)
PRIOR_PRICE = Decimal(11)
REALTIME_PRICE = Decimal(14)
CASH = Decimal(10000)
QUANTITY = Decimal(100)
COST = Decimal(9)


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL", pytrace=False)
    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        pytest.fail("AIA_TEST_DATABASE_URL 不是 PostgreSQL URL", pytrace=False)
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"), connect_args={"connect_timeout": 2}
    )
    try:
        yield engine
    finally:
        engine.dispose()


@contextmanager
def skip_missing_tables() -> Iterator[None]:
    try:
        yield
    except ProgrammingError as exc:
        if isinstance(exc.orig, UndefinedTable):
            pytest.skip("隔离 PG 缺少验收所需表")
        raise


def seed_account(conn: Connection, owner: uuid.UUID, account: uuid.UUID) -> None:
    conn.execute(insert(accounts).values(id=account, user_id=owner, name="虚构账户"))
    conn.execute(
        insert(opening_positions).values(
            account_id=account,
            security_code=CODE,
            quantity=QUANTITY,
            cost_price=COST,
            as_of_date=PRIOR_DAY,
        )
    )
    conn.execute(
        insert(holdings).values(
            account_id=account, security_code=CODE, quantity=QUANTITY, avg_cost=COST
        )
    )
    batch, snapshot = uuid.uuid4(), uuid.uuid4()
    conn.execute(
        insert(import_batches).values(
            id=batch,
            user_id=owner,
            account_id=account,
            status="committed",
            kind="positions",
            snapshot_as_of=PRIOR_CLOSE_AT,
            created_at=PRIOR_CLOSE_AT,
            committed_at=PRIOR_CLOSE_AT,
        )
    )
    conn.execute(
        insert(broker_position_snapshots).values(
            id=snapshot,
            account_id=account,
            import_batch_id=batch,
            as_of=PRIOR_CLOSE_AT,
            created_at=PRIOR_CLOSE_AT,
            cash_balance=CASH,
            cash_available=CASH,
            version_no=1,
        )
    )
    conn.execute(
        insert(broker_position_snapshot_items).values(
            snapshot_id=snapshot, security_code=CODE, quantity=QUANTITY
        )
    )
    # The prior snapshot establishes the baseline. A covered day with no movements
    # proves zero net flow so a same-day quote can produce P&L.
    conn.execute(
        insert(import_batches).values(
            user_id=owner,
            account_id=account,
            status="committed",
            kind="cash_movements",
            coverage_from=DAY,
            coverage_to=DAY,
            coverage_source="declared",
        )
    )
    conn.execute(select(cash_movements.c.id).limit(0))


def seed_daily(conn: Connection, licence: uuid.UUID) -> None:
    for day, fetched, close in (
        (PRIOR_DAY, "17:10", PRIOR_PRICE),
        (DAY, "16:00", EARLY_PRICE),
    ):
        bar = DailyBar(
            code=CODE,
            trade_date=day,
            adj_type="none",
            open=Decimal(10),
            high=Decimal(13),
            low=Decimal(9),
            close=close,
            pre_close=Decimal(10),
            volume=Decimal(1000),
            amount=Decimal(12000),
            is_suspended=False,
        )
        result = upsert_daily_bars(
            conn,
            DailyBarsResult(bars=[bar]),
            source="mairui",
            licence_id=licence,
            fetched_at=slice1.at(day, fetched),
        )
        assert result.inserted == 1, result


@pytest.fixture
def rows(db_engine: Engine, clock: slice1.Clock) -> Iterator[slice1.Rows]:
    clock.now = QUERY_AT
    try:
        connection = db_engine.connect()
    except OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG", pytrace=False)
    with connection as conn:
        transaction = conn.begin()
        try:
            owner, licence, account = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
            with skip_missing_tables():
                conn.execute(
                    insert(users).values(
                        id=owner,
                        username=f"be_1710a_{owner.hex[:16]}",
                        password_hash="unused",
                        role="user",
                        status="approved",
                    )
                )
                conn.execute(
                    insert(user_data_licences).values(
                        id=licence,
                        user_id=owner,
                        status="active",
                        ciphertext=b"\x00",
                        licence_hmac=uuid.uuid4().bytes,
                        seal_key_version=1,
                        tier="annual",
                    )
                )
                conn.execute(
                    pg_insert(securities)
                    .values(
                        code=CODE,
                        type="stock",
                        name="虚构证券",
                        exchange="SH",
                        listing_status="listed",
                    )
                    .on_conflict_do_nothing(index_elements=[securities.c.code])
                )
                for day in (PRIOR_DAY, DAY):
                    calendar = pg_insert(trading_calendar).values(
                        date=day, is_open=True
                    )
                    conn.execute(
                        calendar.on_conflict_do_update(
                            index_elements=[trading_calendar.c.date],
                            set_={"is_open": True},
                        )
                    )
                seed_account(conn, owner, account)
                conn.execute(
                    insert(watchlist_items).values(user_id=owner, security_code=CODE)
                )
                conn.execute(
                    insert(user_realtime_prefs).values(
                        user_id=owner, focus_codes=[CODE]
                    )
                )
                seed_daily(conn, licence)
            yield slice1.Rows(conn, slice1.FixtureEngine(conn), owner, licence, account)
        finally:
            transaction.rollback()


def api_get(rows, business_config, path):
    with skip_missing_tables():
        return slice1.api_get(
            rows,
            slice1.settings_for(business_config, None),
            path,
            account_id=str(rows.account),
        )


def test_today_quote_uses_the_page_cutoff_when_reader_runs_later(rows, business_config, clock):
    later = QUERY_AT + dt.timedelta(minutes=1)
    clock.now = later
    rows.conn.execute(insert(quotes_snapshot).values(
        code=CODE, ts=QUERY_AT, fetched_at=later, price=REALTIME_PRICE,
        source="mairui", source_licence_id=rows.licence, batch_id=uuid.uuid4(),
    ))

    def read_price(cutoff):
        market = market_clock(rows.conn, cutoff, business_config.market_rules)
        data = service.today(
            rows.conn, rows.owner, rows.account, market, cutoff, interval_s=15, stale_threshold_s=30,
        )
        row = next(item for item in data.focus.items if item.security_code == CODE)
        assert row.quote is not None
        return Decimal(row.quote.price)

    assert read_price(QUERY_AT) == PRIOR_PRICE
    assert read_price(later) == REALTIME_PRICE


def test_terminal_early_row_falls_back_to_prior_final_stale(rows, business_config):
    body = api_get(rows, business_config, "/terminal")
    row = next(row for row in body["rows"] if row["security_code"] == CODE)
    assert row["holding"] is not None, row
    assert Decimal(row["quote"]["price"]) == PRIOR_PRICE, row
    assert dt.datetime.fromisoformat(row["quote"]["t"]) == PRIOR_CLOSE_AT, row
    assert row["data_as_of"] == row["quote"]["t"], row
    assert row["data_status"] == "stale", row
    assert Decimal(body["account"]["cash_available"]) == CASH, body["account"]
    assert body["account"]["pnl_day"] is None, body["account"]
    (day_gap,) = [gap for gap in body["gaps"] if gap["key"] == "account.pnl_day"]
    assert "部分持仓缺少当日现价" in day_gap["message"], day_gap


def test_today_focus_early_row_matches_terminal(rows, business_config):
    terminal = api_get(rows, business_config, "/terminal")
    today = api_get(rows, business_config, "/today")
    row = next(row for row in terminal["rows"] if row["security_code"] == CODE)
    focus = next(
        item for item in today["focus"]["items"] if item["security_code"] == CODE
    )
    assert focus["focus"] is True, focus
    assert focus["quote"]["price"] == row["quote"]["price"]
    assert focus["quote"]["t"] == row["quote"]["t"]
    assert focus["data_status"] == row["data_status"] == "stale"
    assert today["account_id"] == terminal["account_id"] == str(rows.account)
    (terminal_gap,) = [
        gap for gap in terminal["gaps"] if gap["key"] == "account.pnl_day"
    ]
    (today_gap,) = [gap for gap in today["gaps"] if gap["key"] == "account.pnl_day"]
    assert today_gap == terminal_gap


@pytest.mark.parametrize(("query_time", "status"), [("14:00", "fresh"), ("17:30", "stale")])
def test_terminal_snapshot_wins_over_unfinalized_daily_row(
    rows, business_config, clock, query_time, status,
):
    clock.now = slice1.at(DAY, query_time)
    tick = clock.now - dt.timedelta(seconds=2)
    with skip_missing_tables():
        rows.conn.execute(
            insert(quotes_snapshot).values(
                code=CODE,
                ts=tick,
                fetched_at=clock.now,
                price=REALTIME_PRICE,
                source="mairui",
                source_licence_id=rows.licence,
                batch_id=uuid.uuid4(),
            )
        )
    body = api_get(rows, business_config, "/terminal")
    row = next(row for row in body["rows"] if row["security_code"] == CODE)
    assert Decimal(row["quote"]["price"]) == REALTIME_PRICE, row
    assert dt.datetime.fromisoformat(row["quote"]["t"]) == tick, row
    assert row["data_status"] == status, row
    # The same account can calculate P&L once a quote has today's trade date.
    assert body["account"]["pnl_day"] == "300.00", body["gaps"]
    assert all(gap["key"] != "account.pnl_day" for gap in body["gaps"]), body["gaps"]


@pytest.mark.parametrize("transition", ["next_session", "formal_close", "nontrading_day_close"])
def test_terminal_carries_verified_closing_observation(rows, business_config, clock, transition):
    stamp = slice1.at(DAY, "15:30") + dt.timedelta(seconds=27)
    batch = uuid.uuid4()
    received = stamp + dt.timedelta(seconds=1)
    clock.now = received + dt.timedelta(seconds=1)
    rows.conn.execute(insert(ingest_request_log).values(
        id=batch, requested_at=stamp, finished_at=clock.now, requester="market.close",
        licence_id=rows.licence, endpoint_key="mairui.ssjy_all", dataset="quotes_snapshot",
        priority="P0", status="done", http_status=200,
    ))
    rows.conn.execute(insert(quotes_snapshot).values(
        code=CODE, ts=stamp, fetched_at=received, price=REALTIME_PRICE,
        source="mairui", source_licence_id=rows.licence, batch_id=batch,
        payload={"endpoint": "mairui.ssjy_all"},
    ))

    def quote_row(expected_count):
        body = api_get(rows, business_config, "/terminal")
        assert body["account"]["post_close_snapshot_holdings"] == expected_count
        return next(row for row in body["rows"] if row["security_code"] == CODE)

    pending = quote_row(1)
    assert pending["data_status"] == "stale"
    assert pending["quote"].get("closing_snapshot_at") == pending["quote"]["t"]
    assert dt.datetime.fromisoformat(pending["quote"]["t"]) == stamp

    if transition == "next_session":
        next_day = DAY + dt.timedelta(days=1)
        rows.conn.execute(
            pg_insert(trading_calendar).values(date=next_day, is_open=True).on_conflict_do_nothing()
        )
        clock.now = slice1.at(next_day, "08:00")
        expired = quote_row(1)
        assert expired["data_status"] == "stale"
        assert expired["quote"]["t"] == pending["quote"]["t"]
        assert expired["quote"]["closing_snapshot_at"] == pending["quote"]["closing_snapshot_at"]
    else:
        clock.now = slice1.at(DAY, "17:10")
        if transition == "nontrading_day_close":
            next_day = DAY + dt.timedelta(days=1)
            rows.conn.execute(
                pg_insert(trading_calendar).values(date=next_day, is_open=False)
                .on_conflict_do_update(
                    index_elements=[trading_calendar.c.date], set_={"is_open": False},
                )
            )
            clock.now = slice1.at(next_day, "00:29")
        rows.conn.execute(update(daily_bars).where(
            daily_bars.c.code == CODE, daily_bars.c.trade_date == DAY,
        ).values(fetched_at=clock.now))
        if transition == "nontrading_day_close":
            visible_at = clock.now
            clock.now -= dt.timedelta(seconds=1)
            assert quote_row(1)["quote"] == pending["quote"]
            clock.now = visible_at
        formal = quote_row(0)
        assert formal["data_status"] == "fresh"
        assert Decimal(formal["quote"]["price"]) == EARLY_PRICE
        assert dt.datetime.fromisoformat(formal["quote"]["t"]) == slice1.at(DAY, "15:00")
        assert formal["quote"]["formal_close_at"] == formal["quote"]["t"]
        assert "closing_snapshot_at" not in formal["quote"]


def test_n11_risk_uses_two_clocks_and_rejects_future_evidence(rows, business_config):
    # 会让它失败的错误实现：用当天未定稿收盘或将补证实收时间伪写成收盘时刻。
    from app.risk.evaluation import inputs

    at = slice1.at(DAY, "17:10")
    corrected = DailyBar(
        CODE, DAY, "none", Decimal(10), Decimal(13), Decimal(9), Decimal(12),
        Decimal(10), Decimal(1000), Decimal(12000), False,
    )
    upsert_daily_bars(
        rows.conn, DailyBarsResult(bars=[corrected]), source="mairui",
        licence_id=rows.licence, fetched_at=at,
    )
    for point, day, price in (
        (at - dt.timedelta(microseconds=1), PRIOR_DAY, PRIOR_PRICE),
        (at, DAY, Decimal(12)),
    ):
        result = inputs(
            rows.conn, rows.owner, CODE, rows.account, slice1.settings_for(business_config, None),
            point,
        )
        quote = result.context.observations["price"]
        assert Decimal(quote.value) == price
        assert quote.data_as_of == slice1.at(day, "15:00")
        assert quote.fetched_at == slice1.at(day, "17:10")

        from app.risk.rc1 import load

        rc1 = load(
            rows.conn, rows.owner, None, CODE, slice1.settings_for(business_config, None),
            point, stops_at=point, position_known=False,
        )
        assert rc1.fetched_at == (at if point == at else None)
        assert rc1.high == (corrected.high if point == at else None)
