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
    cash_movements,
    account_events,
    trades,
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


@pytest.fixture
def rows(db_engine: Engine) -> Iterator[Rows]:
    try:
        connection = db_engine.connect()
    except OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG", pytrace=False)
    with connection as conn:
        transaction = conn.begin()
        try:
            inspector = inspect(conn)
            required = (daily_bars, securities, users, user_data_licences, accounts, import_batches,
                        broker_position_snapshots, broker_position_snapshot_items)
            for table in required:
                if not inspector.has_table(table.name, schema=table.schema):
                    pytest.skip(f"隔离 PG 缺少验收所需表 {table.fullname}")
            owner, licence = uuid.uuid4(), uuid.uuid4()
            born = at(OLDER_DAY, 10)
            conn.execute(insert(users), dict(id=owner, username=f"pnlday_{owner.hex[:16]}",
                         password_hash="unused", role="user", status="approved"))
            conn.execute(insert(user_data_licences), dict(id=licence, user_id=owner, status="active",
                         ciphertext=b"x", licence_hmac=licence.bytes, seal_key_version=1, tier="annual",
                         created_at=born, updated_at=born, status_changed_at=born))
            names = [dict(code=x, type="stock", name="虚构证券", exchange="SH") for x in (CODE, OTHER_CODE)]
            seeding = pg_insert(securities).values(names)
            conn.execute(seeding.on_conflict_do_nothing(index_elements=[securities.c.code]))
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


def seed_base_snapshot(rows: Rows, *, cash=1000, qty=100, committed=None, created=None,
                       as_of=None, declared=True, assumed=False, uploaded=None, account=None, version=1):
    conn, user = rows.conn, rows.owner
    effective, stamp = as_of or at(BASE_DAY, 18), uploaded or at(BASE_DAY, 18)
    batch, snapshot = uuid.uuid4(), uuid.uuid4()
    if account is None:
        account = uuid.uuid4()
        conn.execute(insert(accounts), dict(id=account, user_id=user, name="虚构账户"))
    conn.execute(insert(import_batches), dict(
        id=batch, user_id=user, account_id=account, status="committed", kind="positions",
        created_at=stamp, committed_at=committed or stamp, snapshot_as_of=effective if declared else None,
        file_findings=[{"code": "IMPORT_SNAPSHOT_AS_OF_ASSUMED"}] if assumed else []))
    conn.execute(insert(broker_position_snapshots), dict(
        id=snapshot, account_id=account, import_batch_id=batch, as_of=effective,
        cash_balance=cash, version_no=version, created_at=created or stamp))
    item = dict(snapshot_id=snapshot, security_code=CODE, quantity=qty)
    conn.execute(insert(broker_position_snapshot_items), item)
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


@pytest.mark.parametrize(("cash", "qty", "expected"), [(1000, 100, 1000 + 100 * CLOSE), (0, 0, 0)])
def test_prior_total_only_from_visible_price_or_committed_cash(rows, cash, qty, expected):
    cutoff = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows, cash=cash, qty=qty, committed=None if qty else cutoff)
    if qty:
        seed_bar(rows, BASE_DAY, cutoff)
    def read(t):
        return pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, t)
    assert read(cutoff - dt.timedelta(microseconds=1)) is None
    assert read(cutoff) == expected


@pytest.mark.parametrize("mismatch", ["licence", "batch_owner", "batch_account", "future_snapshot"])
def test_previous_snapshot_rejects_foreign_or_late_inputs(rows, mismatch):
    now = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows, cash=77, qty=0,
        created=now + dt.timedelta(microseconds=1) if mismatch == "future_snapshot" else None)
    other, sibling = uuid.uuid4(), uuid.uuid4()
    person = dict(id=other, username=other.hex, password_hash="unused", role="user", status="approved")
    rows.conn.execute(insert(users), person)
    rows.conn.execute(insert(accounts), dict(id=sibling, user_id=other, name="虚构账户"))
    if mismatch == "licence":
        licence = user_data_licences.update().where(user_data_licences.c.id == rows.licence)
        rows.conn.execute(licence.values(user_id=other))
    elif mismatch in {"batch_owner", "batch_account"}:
        change = {"user_id": other} if mismatch == "batch_owner" else {"account_id": sibling}
        batch = import_batches.update().where(import_batches.c.account_id == account)
        rows.conn.execute(batch.values(**change))
    assert pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, now) is None


@pytest.mark.parametrize("bad", [Decimal(0), Decimal(-1), Decimal("NaN")])
def test_invalid_stock_close_cannot_create_a_cash_only_base(rows, bad):
    cutoff = at(NEXT_DAY, 9)
    account = seed_base_snapshot(rows, cash=0)
    seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 10))
    rows.conn.execute(daily_bars.update().where(daily_bars.c.code == CODE).values(close=bad))
    assert pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, cutoff) is None


@pytest.mark.parametrize(("case", "expected"), [
    ("morning_deposit", None), ("morning_sale", None), ("late_morning_revision", 12),
    ("earlier_close_revision", 12), ("assumed_time", None), ("implicit_upload", None),
    ("closing_deposit", None), ("closing_sale", None), ("at_close", 7), ("untimed_event", None),
    ("written_before_asof", None), ("committed_before_asof", None), ("future_trade", 7), ("unknown_source_after_upload", None),
])
def test_day_end_snapshot_provenance_and_business_order(rows, case, expected):
    closing = case.startswith("closing")
    now = at(NEXT_DAY, 10)
    when = at(BASE_DAY, 9, 40) if case.startswith("morning") else at(BASE_DAY, 15)
    if case in {"late_morning_revision", "earlier_close_revision"}:
        account = seed_base_snapshot(rows, as_of=at(BASE_DAY, 17), qty=0, cash=12)
        when = at(BASE_DAY, 9, 40) if case == "late_morning_revision" else at(BASE_DAY, 16)
        seed_base_snapshot(rows, as_of=when, account=account, version=2, cash=7, qty=0)
    else:
        account = seed_base_snapshot(rows, cash=7, qty=2 if "sale" in case else 0, as_of=when,
            uploaded=when if case == "implicit_upload" else at(BASE_DAY, 14) if case == "unknown_source_after_upload" else None,
            declared=case not in {"assumed_time", "implicit_upload", "unknown_source_after_upload"},
            assumed=case == "assumed_time", created=at(BASE_DAY, 14) if case == "written_before_asof" else at(BASE_DAY, 18),
            committed=at(BASE_DAY, 14) if case == "committed_before_asof" else at(BASE_DAY, 18))
    later = at(BASE_DAY, 16, 30) if closing else at(BASE_DAY, 14)
    if "deposit" in case:
        movement = dict(account_id=account, kind="deposit", amount=5, occurred_at=later)
        rows.conn.execute(insert(cash_movements), movement)
    if case == "untimed_event":
        event = dict(account_id=account, kind="transfer_in", occurred_on=BASE_DAY)
        rows.conn.execute(insert(account_events), event)
    if "sale" in case or case == "future_trade":
        seed_bar(rows, BASE_DAY, at(BASE_DAY, 17, 10))
        rows.conn.execute(insert(trades), dict(user_id=rows.owner, account_id=account, security_code=CODE,
            side="sell", quantity=2, price=6, cash_balance_after=19, source="manual",
            traded_at=later, trade_date=BASE_DAY,
            created_at=now + dt.timedelta(seconds=1) if case == "future_trade" else later))
    assert pnl_day.read_base_total(rows.conn, account, BASE_DAY, rows.licence, now) == expected
