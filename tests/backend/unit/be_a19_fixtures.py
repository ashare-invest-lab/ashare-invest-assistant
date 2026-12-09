"""契约 §3–§5 共用的隔离 PostgreSQL、虚构数据和 ASGI 夹具。"""

import datetime as dt
import os
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.api.v1 import (
    accounts,
    aggregates,
    daily_reports,
    imports,
    risk_controls,
    trades,
)
from app.auth import deps
from app.auth.sessions import Session
from app.common.errors import install_exception_handlers
from app.config import BusinessConfig, Settings, load_yaml_dir
from app.db.tables import accounts as account_tables
from app.db.tables.market import securities, trading_calendar
from app.db.tables.users import users
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import create_engine, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError

from tests.backend.pg_drop_support import drop_database

BEIJING = ZoneInfo("Asia/Shanghai")
CODE = "999991.SH"


def isolated_url():
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    if not raw:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL，须提供隔离测试库", pytrace=False)
    try:
        url = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    database = (url.database or "").lower()
    if (
        url.get_backend_name() not in {"postgres", "postgresql"}
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or url.port in {55431, 55432, 8080}
        or url.query
        or "test" not in database.replace("-", "_").split("_")
    ):
        pytest.fail(
            "须使用非保留端口、库名含 test 的回环隔离 PostgreSQL", pytrace=False
        )
    return url.set(port=url.port or 5432)


@pytest.fixture
def a19_conn():
    """只在隔离库中写入虚构夹具，始终回滚。"""
    engine = create_engine(
        isolated_url().set(drivername="postgresql+psycopg"),
        connect_args={"connect_timeout": 3},
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.fail(
                "无法连接 AIA_TEST_DATABASE_URL 指定的隔离测试库", pytrace=False
            )
        with conn, conn.begin() as transaction:
            try:
                yield conn
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


@pytest.fixture
def a19_import_engine(monkeypatch, repo_root):
    """每例独立迁移库，允许真实提交、故障回滚和并发连接，结束时删除该虚构夹具库。"""
    url = isolated_url()
    name = "aia_test_be_a19_" + uuid4().hex
    try:
        admin = psycopg.connect(
            url.set(drivername="postgresql").render_as_string(hide_password=False),
            connect_timeout=3,
            autocommit=True,
        )
    except psycopg.OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离测试库", pytrace=False)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = create_engine(
            url.set(drivername="postgresql+psycopg", database=name),
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=15000",
            },
        )
        try:
            config = Config()
            config.set_main_option(
                "script_location", str(repo_root / "src/backend/migrations")
            )
            monkeypatch.setenv(
                "DATABASE_URL", engine.url.render_as_string(hide_password=False)
            )
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            drop_database(admin, name)


class RollbackEngine:
    def __init__(self, conn):
        self.connection = conn

    @contextmanager
    def connect(self) -> Iterator:
        yield self.connection

    @contextmanager
    def begin(self) -> Iterator:
        with self.connection.begin_nested():
            yield self.connection


@pytest.fixture
def a19_settings(repo_root, tmp_path):
    return Settings.model_construct(
        app_env="test",
        business=BusinessConfig.model_validate(load_yaml_dir(repo_root / "config")),
        import_storage_path=tmp_path,
    )


def seed_user(conn):
    uid = uuid4()
    return conn.execute(
        insert(users)
        .values(
            id=uid,
            username=f"a19_{uid.hex[:16]}",
            password_hash="fixture",
            role="user",
            status="approved",
        )
        .returning(users)
    ).one()


def seed_account(conn, owner, *, created_at=None, archived_at=None):
    return conn.execute(
        insert(account_tables.accounts)
        .values(
            id=uuid4(),
            user_id=owner.id,
            name="虚构验收账户",
            archived_at=archived_at,
            **({"created_at": created_at} if created_at else {}),
        )
        .returning(account_tables.accounts.c.id)
    ).scalar_one()


@contextmanager
def a19_client(engine, settings, owner, *, raise_server_exceptions=True):
    app = FastAPI()
    install_exception_handlers(app)
    for module in (accounts, aggregates, daily_reports, imports, risk_controls, trades):
        app.include_router(module.router)
    auth = deps.AuthContext(owner, Session("synthetic", str(owner.id), "synthetic", ""))
    app.dependency_overrides[deps.current_auth] = lambda: auth
    app.dependency_overrides[deps.get_engine] = lambda: engine
    app.dependency_overrides[deps.get_settings] = lambda: settings
    redis = Mock()
    redis.register_script.return_value.return_value = 0
    app.dependency_overrides[deps.get_redis] = lambda: redis
    if isinstance(engine, RollbackEngine):
        app.dependency_overrides[aggregates.terminal_connection] = lambda: (
            engine.connection
        )
    with TestClient(app, raise_server_exceptions=raise_server_exceptions) as client:
        yield client


def get_json(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, (path, response.text)  # 捕获正常入口报错
    return response.json()


def freeze_clock(monkeypatch, modules, instant):
    class FrozenDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return (
                instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)
            )

        # FastAPI 在请求匹配时才解析入口的参数注解；模块冻结期间 `dt.datetime` 求值成
        # 本类，而 pydantic 不给 datetime 子类建校验器。这里声明按普通 datetime 校验，
        # 否则同一路由器里带时间参数的入口会让请求报 500（如 /risk-controls/events）。
        @classmethod
        def __get_pydantic_core_schema__(cls, source_type, handler):
            return handler(dt.datetime)

    class ClockModule:
        datetime = FrozenDateTime

        def __getattr__(self, name):
            return getattr(dt, name)

    for module in modules:
        monkeypatch.setattr(module, "dt", ClockModule())


# §4.1 的股数、价格和余额取契约示例。具体交易日是合成夹具，实际开市未验证。
TRADE_DAY = dt.date(2026, 10, 20)
T1_BALANCES = (10000, 9100)
T2_BALANCES = (8100, 7200, 6300)
FINDING_CODE = "IMPORT_CASH_CHAIN_BREAK"


@pytest.fixture
def import_owner(a19_import_engine):
    with a19_import_engine.begin() as conn:
        for day in (TRADE_DAY, TRADE_DAY + dt.timedelta(days=1)):
            calendar = pg_insert(trading_calendar).values(date=day, is_open=True)
            conn.execute(
                calendar.on_conflict_do_update(
                    index_elements=["date"], set_={"is_open": True}
                )
            )
        stmt = pg_insert(securities).values(
            code=CODE,
            name="虚构证券",
            type="stock",
            exchange="SH",
            board="main",
            listing_status="listed",
        )
        conn.execute(stmt.on_conflict_do_nothing())
        owner = seed_user(conn)
        return owner, seed_account(conn, owner)


def _fixed_width(values):
    from app.importing.text import display_width

    return "".join(
        value + " " * (24 - display_width(value)) for value in values
    ).rstrip()


def trade_file(day, balances, *, memo="虚构成交"):
    from app.importing.parsers.tdx import TRADES

    unused = {"order_no", "declare_no", "seat", "holder"}
    columns = [column for column in TRADES.columns if column.field not in unused]
    lines = [_fixed_width(column.name for column in columns)]
    for index, balance in enumerate(balances):
        values = {
            "trade_date": day.strftime("%Y%m%d"),
            "trade_time": f"10:{index:02}:00",
            "security_code": CODE[:6],
            "name": "虚构证券",
            "biz": "证券买入",
            "qty": "100",
            "price": "10.00",
            "amount": "1000.00",
            "trade_no": f"SIM{index + 1}",
            "net_amount": "-1000.00",
            "balance": str(balance),
            "commission": "0",
            "stamp_tax": "0",
            "transfer_fee": "0",
            "other_fee": "0",
            "remark": memo,
        }
        lines.append(_fixed_width(values[column.field] for column in columns))
    return ("\r\n".join(lines) + "\r\n").encode()


def snapshot_file(quantity, cash):
    from app.importing.parsers.tdx import POSITIONS

    columns = [column for column in POSITIONS.columns if column.field != "holder"]
    values = (
        "1",
        CODE[:6],
        "虚构证券",
        str(quantity),
        str(quantity),
        "10.00",
        "10.00",
        str(quantity * 10),
        "0.00",
        "0.00",
    )
    lines = [
        f"人民币: 余额:{cash}.00  可用:{cash}.00",
        "-" * 80,
        "",
        _fixed_width(column.name for column in columns),
        _fixed_width(values),
    ]
    return ("\r\n".join(lines) + "\r\n").encode()


def stage(
    client, account, kind, content, *, expected_rows, expected_breaks, snapshot_day=None
):
    data = {"account_id": str(account), "kind": kind}
    if snapshot_day is not None:
        data["snapshot_as_of"] = dt.datetime.combine(
            snapshot_day, dt.time(15), BEIJING
        ).isoformat()
    uploaded = client.post(
        "/imports",
        data=data,
        files={"file": ("synthetic.txt", content, "text/plain")},
    )
    assert uploaded.status_code == 201, (
        uploaded.text
    )  # 夹具校验：真实上传入口可接收合成文件
    batch_id = uploaded.json()["batch_id"]
    preview = get_json(client, f"/imports/{batch_id}")
    assert preview["status"] == "previewed", preview  # 夹具校验：后台解析成功
    rows = get_json(client, f"/imports/{batch_id}/rows")["items"]
    assert len(rows) == expected_rows and all(
        row["status"] in {"ok", "warning"} for row in rows
    ), rows  # 夹具校验：无阻断或跳过行
    breaks = [
        finding
        for row in rows
        for finding in row["findings"]
        if finding["code"] == FINDING_CODE
    ]
    assert len(breaks) == expected_breaks, (
        rows
    )  # 夹具校验：复现表要求先验证真实预览断点数
    return batch_id, breaks


def stage_trades(client, account, day, balances, *, memo="虚构成交"):
    return stage(
        client,
        account,
        "trades",
        trade_file(day, balances, memo=memo),
        expected_rows=len(balances),
        expected_breaks=len(balances) - 1,
    )


def confirm(client, batch_id):
    return client.post(
        f"/imports/{batch_id}/confirm",
        json={"mode": "all", "acknowledge_warnings": True},
    )


def confirm_ok(client, batch_id):
    response = confirm(client, batch_id)
    assert response.status_code == 200, response.text  # 捕获本应成功的确认被拒绝
    assert response.json()["status"] == "committed"  # 捕获确认成功但响应状态未提交
    return response.json()


def confirm_snapshot(client, account, day, quantity, cash):
    batch_id, _ = stage(
        client,
        account,
        "positions",
        snapshot_file(quantity, cash),
        expected_rows=1,
        expected_breaks=0,
        snapshot_day=day,
    )
    return confirm_ok(client, batch_id)


def runs(engine, account):
    table = account_tables.reconciliation_runs
    with engine.connect() as conn:
        return conn.execute(
            select(table)
            .where(table.c.account_id == account)
            .order_by(table.c.created_at, table.c.id)
        ).all()


def chain_count(engine, run_id):
    table = account_tables.reconciliation_items
    with engine.connect() as conn:
        items = conn.execute(
            select(table).where(
                table.c.run_id == run_id, table.c.kind == "cash_chain_break"
            )
        ).all()
    if not items:
        return 0
    assert (
        len(items) == 1 and items[0].security_code is None
    )  # 捕获按证券拆出多个断点聚合项
    diff = items[0].diff["value"]
    assert (
        isinstance(diff, str) and diff.isdecimal() and int(diff) > 0
    )  # 捕获 diff 不再是正整数字符串
    assert diff == str(int(diff))  # 捕获非标准数字字符串，如前导零
    return int(diff)
