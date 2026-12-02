"""P&L baseline acceptance with fictional fixtures in isolated PostgreSQL."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest
from app.aggregates import pnl_day
from app.aggregates.models import Gap
from app.db.tables.accounts import (
    accounts,
    broker_position_snapshot_items,
    broker_position_snapshots,
    import_batches,
)
from app.db.tables.licences import user_data_licences
from app.db.tables.market import daily_bars, securities
from app.db.tables.users import users
from app.marketdata.daily_bars import DailyBar, DailyBarsResult, upsert_daily_bars
from app.schemas.enums import GapReason
from sqlalchemy import Connection, Engine, create_engine, insert, inspect
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError

BEIJING = ZoneInfo("Asia/Shanghai")
BASE_DAY = dt.date(2026, 1, 5)
OLDER_DAY = dt.date(2026, 1, 2)
NEXT_DAY = dt.date(2026, 1, 6)
CODE = "999994.SH"
OTHER_CODE = "999995.SH"
CLOSE = Decimal(10)


def at(day: dt.date, hour: int, minute: int = 0, second: int = 0) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(hour, minute, second), BEIJING)


@dataclass(frozen=True)
class Rows:
    conn: Connection
    owner: uuid.UUID
    licence: uuid.UUID


@pytest.fixture(scope="module")
def db_engine() -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("未设置 AIA_TEST_DATABASE_URL，跳过隔离 PG 验收")
    try:
        url = make_url(dsn)
    except (ArgumentError, ValueError):
        pytest.skip("AIA_TEST_DATABASE_URL 格式无效，跳过隔离 PG 验收")
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        pytest.skip("AIA_TEST_DATABASE_URL 不是 PostgreSQL URL，跳过隔离 PG 验收")
    engine = create_engine(
        url.set(drivername="postgresql+psycopg"), connect_args={"connect_timeout": 2}
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def rows(db_engine: Engine) -> Iterator[Rows]:
    try:
        connection = db_engine.connect()
    except OperationalError:
        pytest.skip("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG")
    with connection as conn:
        transaction = conn.begin()
        try:
            inspector = inspect(conn)
            for table in (
                daily_bars,
                securities,
                users,
                user_data_licences,
                accounts,
                import_batches,
                broker_position_snapshots,
                broker_position_snapshot_items,
            ):
                if not inspector.has_table(table.name, schema=table.schema):
                    pytest.skip(f"隔离 PG 缺少验收所需表 {table.fullname}")
            owner, licence = uuid.uuid4(), uuid.uuid4()
            conn.execute(
                insert(users).values(
                    id=owner,
                    username=f"pnlday_{owner.hex[:16]}",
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
                    ciphertext=b"\x00",  # Placeholder bytes for the table constraint.
                    licence_hmac=uuid.uuid4().bytes,
                    seal_key_version=1,
                    tier="annual",
                    created_at=at(OLDER_DAY, 10),
                    updated_at=at(OLDER_DAY, 10),
                    status_changed_at=at(OLDER_DAY, 10),
                )
            )
            conn.execute(
                pg_insert(securities)
                .values(
                    [
                        {
                            "code": code,
                            "type": "stock",
                            "name": "虚构证券",
                            "exchange": "SH",
                        }
                        for code in (CODE, OTHER_CODE)
                    ]
                )
                .on_conflict_do_nothing(index_elements=[securities.c.code])
            )
            yield Rows(conn, owner, licence)
        finally:
            transaction.rollback()


def seed_bar(
    rows: Rows, day: dt.date, fetched_at: dt.datetime, code: str = CODE
) -> None:
    bar = DailyBar(
        code=code,
        trade_date=day,
        adj_type="none",
        open=CLOSE,
        high=CLOSE,
        low=CLOSE,
        close=CLOSE,
        pre_close=CLOSE,
        volume=Decimal(100),
        amount=Decimal(1000),
        is_suspended=False,
    )
    result = upsert_daily_bars(
        rows.conn,
        DailyBarsResult(bars=[bar]),
        source="mairui",
        licence_id=rows.licence,
        fetched_at=fetched_at,
    )
    assert result.inserted == 1


def seed_base_snapshot(
    rows: Rows,
    *,
    cash: int = 1000,
    qty: int = 100,
    committed: dt.datetime | None = None,
    created: dt.datetime | None = None,
) -> uuid.UUID:
    account, batch, snapshot = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    rows.conn.execute(
        insert(accounts).values(id=account, user_id=rows.owner, name="虚构账户")
    )
    rows.conn.execute(
        insert(import_batches).values(
            id=batch,
            user_id=rows.owner,
            account_id=account,
            status="committed",
            kind="positions",
            created_at=at(BASE_DAY, 18),
            committed_at=committed or at(BASE_DAY, 18),
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshots).values(
            id=snapshot,
            account_id=account,
            import_batch_id=batch,
            as_of=at(BASE_DAY, 18),
            cash_balance=Decimal(cash),
            created_at=created or at(BASE_DAY, 18),
            version_no=1,
        )
    )
    rows.conn.execute(
        insert(broker_position_snapshot_items).values(
            snapshot_id=snapshot, security_code=CODE, quantity=Decimal(qty)
        )
    )
    return account


def test_pnlday_early_row_1506_not_base(rows: Rows) -> None:
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 15, 6))
    closes = pnl_day._read_base_closes(
        rows.conn, {CODE}, BASE_DAY, rows.licence, at(NEXT_DAY, 10)
    )
    assert CODE not in closes


def test_pnlday_boundary_170959_excluded_171000_included(rows: Rows) -> None:
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 9, 59))
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 10), OTHER_CODE)
    closes = pnl_day._read_base_closes(
        rows.conn, {CODE, OTHER_CODE}, BASE_DAY, rows.licence, at(NEXT_DAY, 10)
    )
    assert closes == {OTHER_CODE: CLOSE}


def test_pnlday_final_row_after_1710_usable(rows: Rows) -> None:
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 30))
    visible = pnl_day._read_base_closes(
        rows.conn, {CODE}, BASE_DAY, rows.licence, at(BASE_DAY, 17, 31)
    )
    too_early = pnl_day._read_base_closes(
        rows.conn, {CODE}, BASE_DAY, rows.licence, at(BASE_DAY, 17, 20)
    )
    assert visible == {CODE: CLOSE}
    assert too_early == {}


def test_pnlday_no_final_does_not_fall_back_to_older_day(rows: Rows) -> None:
    now = at(NEXT_DAY, 10)
    seed_bar(rows, OLDER_DAY, at(OLDER_DAY, 17, 30))
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 15, 6))
    assert pnl_day._read_base_closes(
        rows.conn, {CODE}, OLDER_DAY, rows.licence, now
    ) == {CODE: CLOSE}
    account = seed_base_snapshot(rows)
    gaps: list[Gap] = []
    assert (
        pnl_day.read_base_total(
            rows.conn, account, BASE_DAY, rows.licence, now, gaps=gaps
        )
        is None
    )
    (gap,) = gaps
    assert (gap.key, gap.reason, gap.message) == (
        "account.pnl_day",
        GapReason.NO_SOURCE,
        "部分持仓缺少上一交易日的合格收盘价。",
    )


def test_pnlday_late_catchup_next_day_counts(rows: Rows) -> None:
    seed_bar(rows, BASE_DAY, at(NEXT_DAY, 1, 5))
    closes = pnl_day._read_base_closes(
        rows.conn, {CODE}, BASE_DAY, rows.licence, at(NEXT_DAY, 1, 6)
    )
    assert closes == {CODE: CLOSE}


def test_pnlday_base_closes_where_uses_row_finality() -> None:
    conn = Mock(spec=Connection)
    conn.execute.return_value.all.return_value = []
    pnl_day._read_base_closes(conn, {CODE}, BASE_DAY, uuid.uuid4(), at(NEXT_DAY, 10))
    (query,) = conn.execute.call_args.args
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    where = sql.split("WHERE ", 1)[1]
    assert "AT TIME ZONE" in where
    assert "15:00" not in where


def test_prior_total_becomes_known_when_the_final_price_arrives(rows: Rows) -> None:
    cutoff = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows)
    seed_bar(rows, BASE_DAY, cutoff)
    assert (
        pnl_day.read_base_total(
            rows.conn,
            account,
            BASE_DAY,
            rows.licence,
            cutoff - dt.timedelta(microseconds=1),
        )
        is None
    )
    assert (
        pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, cutoff)
        == 1000 + 100 * CLOSE
    )


def test_zero_cash_only_base_requires_visible_committed_snapshot(rows: Rows) -> None:
    cutoff = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows, cash=0, qty=0, committed=cutoff)
    assert (
        pnl_day.read_base_total(
            rows.conn,
            account,
            BASE_DAY,
            rows.licence,
            cutoff - dt.timedelta(microseconds=1),
        )
        is None
    )
    assert (
        pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, cutoff) == 0
    )


@pytest.mark.parametrize(
    "mismatch", ["licence", "batch_owner", "batch_account", "future_snapshot"]
)
def test_previous_snapshot_rejects_foreign_or_late_inputs(
    rows: Rows, mismatch: str
) -> None:
    now = at(NEXT_DAY, 9)
    account = seed_base_snapshot(
        rows,
        cash=77,
        qty=0,
        created=now + dt.timedelta(microseconds=1)
        if mismatch == "future_snapshot"
        else None,
    )
    other_owner = uuid.uuid4()
    other_account = uuid.uuid4()
    rows.conn.execute(
        insert(users).values(
            id=other_owner,
            username=other_owner.hex,
            password_hash="unused",
            role="user",
            status="approved",
        )
    )
    rows.conn.execute(
        insert(accounts).values(id=other_account, user_id=other_owner, name="虚构账户")
    )
    table = import_batches
    if mismatch == "licence":
        rows.conn.execute(
            user_data_licences.update()
            .where(user_data_licences.c.id == rows.licence)
            .values(user_id=other_owner)
        )
    elif mismatch in {"batch_owner", "batch_account"}:
        change = (
            {"user_id": other_owner}
            if mismatch == "batch_owner"
            else {"account_id": other_account}
        )
        rows.conn.execute(
            table.update().where(table.c.account_id == account).values(**change)
        )
    assert (
        pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, now) is None
    )


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1), Decimal("NaN")])
def test_invalid_stock_close_cannot_create_a_cash_only_base(
    rows: Rows, bad: Decimal
) -> None:
    cutoff = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows, cash=0)
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 10))
    rows.conn.execute(
        daily_bars.update().where(daily_bars.c.code == CODE).values(close=bad)
    )
    assert (
        pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, cutoff)
        is None
    )
