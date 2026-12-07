"""RV-01：离线与隔离 PostgreSQL 验收，所有证据均为虚构夹具。"""

from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from urllib.parse import parse_qsl, unquote, urlsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.auth import deps
from app.config import Settings, load_yaml_dir
from app.db.tables.accounts import accounts, import_batches, trades
from app.db.tables.market import daily_bars, securities, trading_calendar
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.main import create_app
from app.reviews import service
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Connection, create_engine, event, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.sql import Select
from tests.backend.pg_drop_support import drop_database

CODE = "999991.SH"
START = dt.date(2025, 1, 2)
END = dt.date(2025, 1, 3)
COMMITTED = dt.datetime(2025, 1, 4, tzinfo=dt.UTC)
CUTOFF = dt.datetime(2025, 1, 10, tzinfo=dt.UTC)
METRICS = {"holding_return", "benchmark_return", "excess_return", "max_drawdown"}
REVIEWS = "/api/v1/reviews"
PG_LOOPBACK = "127.0.0.1"
PG_CONNECTION_OVERRIDES = {"dbname", "host", "hostaddr", "port", "service"}
PG_ALLOWED_QUERY_OPTIONS = {"application_name", "connect_timeout", "sslmode"}


def _trade(
    owner: uuid.UUID, account: uuid.UUID, side: str, batch: uuid.UUID | None = None
) -> dict[str, Any]:
    identifier = uuid.uuid4()
    day = START if side == "buy" else END
    stamp = dt.datetime.combine(day, dt.time(6), tzinfo=dt.UTC)
    price = Decimal(10 if side == "buy" else 11)
    return {
        "id": identifier,
        "user_id": owner,
        "account_id": account,
        "security_code": CODE,
        "side": side,
        "quantity": Decimal(10),
        "price": price,
        "net_amount": price * (10 if side == "sell" else -10),
        "trade_date": day,
        "traded_at": stamp,
        "created_at": stamp + dt.timedelta(minutes=1),
        "import_batch_id": batch,
        "source": "import" if batch else "manual",
        "epistemic_type": "execution",
        "voided_at": None,
        "dedup_key": str(identifier),
    }


def _assert_empty(subject: dict[str, Any]) -> None:
    metrics = subject["outcome_metrics"]
    assert set(metrics) == METRICS
    for metric in metrics.values():
        assert set(metric) == {"value", "n", "window", "small_sample"}
        assert metric["window"] == f"{START.isoformat()}/{END.isoformat()}"
        assert metric["value"] is None
        assert metric["n"] == 0
        assert metric["small_sample"] is True
    assert sorted(
        (gap["key"], gap["reason"])
        for gap in subject["gaps"]
        if gap["key"].startswith("outcome_metrics.")
    ) == sorted((f"outcome_metrics.{name}", "no_source") for name in METRICS)


class EvidenceConnection:
    """只为 _snapshot_items 提供虚构 SQL 行，保留实际取证与行情查询路径。"""

    def __init__(self) -> None:
        self.owner, account, batch = (uuid.uuid4() for _ in range(3))
        self.trades = [
            SimpleNamespace(**_trade(self.owner, account, "buy")),
            SimpleNamespace(**_trade(self.owner, account, "sell", batch)),
        ]
        self.batch = SimpleNamespace(
            id=batch, user_id=self.owner, account_id=account, committed_at=COMMITTED
        )
        self.public_fetched_at: dt.datetime | None = None

    def execute(self, statement: Select[Any]) -> SimpleNamespace:
        table = statement.get_final_froms()[0]
        if table is trades:
            rows = self.trades
        elif table is import_batches:
            rows = [self.batch]
        elif table is trading_calendar:
            rows = [SimpleNamespace(date=END, is_open=True)]
        elif table is daily_bars:
            assert self.public_fetched_at is not None, "保存复盘查询了 daily_bars"
            code = statement.compile().params["code_1"]
            rows = (
                [
                    SimpleNamespace(
                        code=CODE,
                        adj_type="qfq",
                        close=Decimal(12),
                        trade_date=END,
                        fetched_at=self.public_fetched_at,
                        is_suspended=False,
                    )
                ]
                if code == CODE
                else []
            )
        else:
            pytest.fail(f"未预期的查询表 {table}")
        return SimpleNamespace(all=lambda: rows, first=lambda: next(iter(rows), None))

    def snapshot(self, calculation_as_of: dt.datetime = CUTOFF) -> dict[str, Any]:
        return service._snapshot_items(
            START,
            END,
            None,
            [],
            [],
            True,
            conn=cast(Connection, self),
            owner=self.owner,
            trade_ids=[row.id for row in self.trades],
            calculation_as_of=calculation_as_of,
        )


def _reject_market(*_args: object, **_kwargs: object) -> None:
    pytest.fail("指标关闭时调用了行情入口")


@pytest.mark.parametrize(
    "sentinel", ["_benchmark_and_drawdowns", "_market_rows", "daily_bars"]
)
def test_rv01_disabled_metrics_never_read_market_rows(
    monkeypatch: pytest.MonkeyPatch, sentinel: str
) -> None:
    assert service.OUTCOME_METRICS_ENABLED is False
    monkeypatch.setattr(service, "period_pending_state", _reject_market)
    if sentinel != "daily_bars":
        monkeypatch.setattr(service, sentinel, _reject_market)
    db = EvidenceConnection()
    snapshot = db.snapshot()
    assert snapshot["outcome_snapshot"]["trade_ids"] == [
        str(row.id) for row in db.trades
    ]
    assert snapshot["data_as_of"] == COMMITTED.isoformat()
    _assert_empty(snapshot)


def test_rv01_public_market_time_does_not_move_data_as_of() -> None:
    db = EvidenceConnection()
    db.public_fetched_at = COMMITTED + dt.timedelta(days=1)
    first = db.snapshot()
    db.public_fetched_at += dt.timedelta(days=1)
    revised = db.snapshot()
    assert first["data_as_of"] == revised["data_as_of"] == COMMITTED.isoformat()


def test_rv01_visible_trade_and_commit_times_determine_data_as_of() -> None:
    db = EvidenceConnection()
    db.public_fetched_at = COMMITTED + dt.timedelta(days=1)
    assert db.snapshot()["data_as_of"] == COMMITTED.isoformat()

    latest_trade = COMMITTED + dt.timedelta(hours=1)
    db.trades[0].created_at = latest_trade
    assert db.snapshot()["data_as_of"] == latest_trade.isoformat()


def test_rv01_metrics_are_empty_and_simulated_trade_is_excluded() -> None:
    db = EvidenceConnection()
    simulated = SimpleNamespace(**_trade(db.owner, db.batch.account_id, "sell"))
    simulated.epistemic_type = "simulation"
    late = SimpleNamespace(**_trade(db.owner, db.batch.account_id, "sell", db.batch.id))
    db.batch.committed_at = CUTOFF + dt.timedelta(seconds=1)
    db.trades = [db.trades[0], simulated, late]
    snapshot = db.snapshot()
    _assert_empty(snapshot)
    assert snapshot["outcome_snapshot"]["trade_ids"] == [str(db.trades[0].id)]
    assert snapshot["excluded_trades"] == [
        {"trade_id": str(simulated.id), "reason": "not_execution"},
        {"trade_id": str(late.id), "reason": "not_yet_available"},
    ]


@pytest.mark.parametrize("count", [1, 2, 3, 4, 5])
def test_rv01_enabled_metrics_freeze_excess_and_market_time(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    monkeypatch.setattr(service, "OUTCOME_METRICS_ENABLED", True)
    db = EvidenceConnection()
    first_buy = db.trades[0]
    first_buy.traded_at -= dt.timedelta(seconds=1)
    first_buy.quantity *= 2
    first_buy.net_amount *= 2
    db.trades.extend(
        SimpleNamespace(**_trade(db.owner, db.batch.account_id, side))
        for _ in range(count - 1)
        for side in ("buy", "sell")
    )
    fetched_at = COMMITTED + dt.timedelta(days=1)
    db.public_fetched_at = fetched_at
    read_market_rows = service._market_rows

    def market_rows(
        conn: Connection,
        code: str,
        start: dt.date,
        end: dt.date,
        adj_type: str,
        calculation_as_of: dt.datetime,
    ) -> list[Any]:
        if adj_type == "none":
            # 基准用虚构点位，个股继续走实际行情查询与收盘校验。
            return [
                SimpleNamespace(
                    trade_date=day, close=Decimal(close), fetched_at=COMMITTED
                )
                for day, close in [(START, 100), (END, 105)]
            ]
        return read_market_rows(conn, code, start, end, adj_type, calculation_as_of)

    monkeypatch.setattr(service, "_market_rows", market_rows)
    snapshot = db.snapshot()
    assert snapshot["data_as_of"] == fetched_at.isoformat()
    metrics = snapshot["outcome_metrics"]
    assert set(metrics) == METRICS
    for name, value in [
        ("holding_return", 10),
        ("benchmark_return", 5),
        ("excess_return", 5),
    ]:
        metric = metrics[name]
        assert metric["n"] == count
        if count < 5:
            assert metric["value"] is None
            assert metric["label"] == "未验证"
        else:
            assert Decimal(metric["value"]) == value
            assert "label" not in metric
    assert metrics["max_drawdown"]["n"] == 0
    assert "label" not in metrics["max_drawdown"]
    assert [(gap["key"], gap["reason"]) for gap in snapshot["gaps"]] == [
        ("outcome_metrics.holding_return", "user_input_missing"),
        ("outcome_metrics.max_drawdown", "no_source"),
    ]


@pytest.mark.parametrize(
    ("utc_time", "holding_gap"),
    [
        (dt.time(6, 59), "no_source"),
        (dt.time(7), "user_input_missing"),
    ],
    ids=["before-close", "at-close"],
)
def test_rv01_enabled_metrics_gaps_at_shanghai_close(
    monkeypatch: pytest.MonkeyPatch, utc_time: dt.time, holding_gap: str
) -> None:
    monkeypatch.setattr(service, "OUTCOME_METRICS_ENABLED", True)
    db = EvidenceConnection()
    db.batch.committed_at = None
    buy, unproven_sell = db.trades
    snapshot = db.snapshot(
        calculation_as_of=dt.datetime.combine(END, utc_time, tzinfo=dt.UTC)
    )

    assert snapshot["outcome_snapshot"]["trade_ids"] == [str(buy.id)]
    assert snapshot["excluded_trades"] == [
        {"trade_id": str(unproven_sell.id), "reason": "not_yet_available"}
    ]
    assert {gap["key"]: gap["reason"] for gap in snapshot["gaps"]} == {
        "outcome_metrics.holding_return": holding_gap,
        "outcome_metrics.benchmark_return": "no_source",
        "outcome_metrics.excess_return": "no_source",
        "outcome_metrics.max_drawdown": "no_source",
        "trades.import_commit_unproven": "no_source",
    }
    for metric in snapshot["outcome_metrics"].values():
        assert metric["n"] == 0
        assert metric["value"] is None
        assert "label" not in metric


def test_rv01_equivalent_timezones_keep_cutoff_and_evidence() -> None:
    db = EvidenceConnection()
    for utc, shanghai, visible in (
        ("2025-01-03T23:59:59Z", "2025-01-04T07:59:59+08:00", db.trades[:1]),
        ("2025-01-04T00:00:00Z", "2025-01-04T08:00:00+08:00", db.trades),
    ):
        from_utc = db.snapshot(dt.datetime.fromisoformat(utc))
        from_shanghai = db.snapshot(dt.datetime.fromisoformat(shanghai))
        assert from_utc["outcome_snapshot"] == from_shanghai["outcome_snapshot"]
        assert from_utc["data_as_of"] == from_shanghai["data_as_of"]
        assert from_utc["outcome_snapshot"]["trade_ids"] == [
            str(trade.id) for trade in visible
        ]


def _validated_pg_url() -> URL:
    raw = os.environ.get("AIA_TEST_DATABASE_URL")
    if not raw:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL")
    try:
        parts = urlsplit(raw, allow_fragments=False)
        query_items = parse_qsl(parts.query, keep_blank_values=True)
        url = make_url(raw)
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效")
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        pytest.fail("AIA_TEST_DATABASE_URL 不是 PostgreSQL URL")
    if url.host != PG_LOOPBACK:
        pytest.fail("隔离 PostgreSQL 验收仅允许回环地址 127.0.0.1")
    if url.port is not None and not 1 <= url.port <= 65535:
        pytest.fail("隔离 PostgreSQL URL 的端口必须在 1–65535 范围内")
    query = dict(query_items)
    if PG_CONNECTION_OVERRIDES.intersection(query):
        pytest.fail(
            "隔离 PostgreSQL URL 查询参数禁止指定 dbname、host、hostaddr、port 或 service"
        )
    if query.keys() - PG_ALLOWED_QUERY_OPTIONS:
        pytest.fail("隔离 PostgreSQL URL 含不允许的查询参数")
    if len(query) != len(query_items):
        pytest.fail("隔离 PostgreSQL URL 含重复的查询参数，每个键只能指定一次")
    for name in ("PGHOST", "PGHOSTADDR"):
        if os.environ.get(name) not in (None, "", PG_LOOPBACK):
            pytest.fail(f"{name} 指向非回环地址")
    # SQLAlchemy versions differ in whether make_url decodes the database path.
    return url.set(database=parts.path.removeprefix("/") or None, query=query)


def _isolated_pg_url(url: URL, database: str) -> URL:
    # Alembic 自行建连，固定的 hostaddr 也须随隔离 URL 传入。
    return (
        url.difference_update_query(["dbname"])
        .set(drivername="postgresql+psycopg", host=PG_LOOPBACK, database=database)
        .update_query_dict({"hostaddr": PG_LOOPBACK})
    )


def _connect_pg_admin(url: URL) -> psycopg.Connection[Any]:
    options = url.translate_connect_args(username="user", database="dbname")
    if "dbname" in options:
        try:
            dbname = unquote(options["dbname"], errors="strict")
        except UnicodeDecodeError:
            pytest.fail("PostgreSQL 管理库名不是合法 UTF-8")
        if "\x00" in dbname:
            pytest.fail("PostgreSQL 管理库名含 NUL")
        options["dbname"] = dbname
    options.update(url.query, hostaddr=PG_LOOPBACK, connect_timeout=3)
    try:
        return psycopg.connect(autocommit=True, **options)
    except psycopg.ProgrammingError:
        pytest.fail("PostgreSQL 管理连接的参数无效")
    except psycopg.OperationalError:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的实例")


@pytest.fixture
def pg_url_env(monkeypatch: pytest.MonkeyPatch) -> URL:
    monkeypatch.delenv("PGHOST", raising=False)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    url = URL.create(
        "postgresql", host=PG_LOOPBACK, port=54321, database="fixture_admin"
    )
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", url.render_as_string())
    return url


def test_rv01_pg_fails_when_dsn_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AIA_TEST_DATABASE_URL", raising=False)
    with pytest.raises(pytest.fail.Exception, match="未设置 AIA_TEST_DATABASE_URL"):
        _validated_pg_url()
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", "")
    with pytest.raises(pytest.fail.Exception, match="未设置 AIA_TEST_DATABASE_URL"):
        _validated_pg_url()


def test_rv01_pg_rejects_malformed_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, reason in (
        ("invalid", "格式无效"),
        ("sqlite:///fixture_admin", "不是 PostgreSQL"),
        ("postgresql://127.0.0.1:invalid/fixture_admin", "格式无效"),
        ("postgresql:///fixture_admin", "仅允许回环地址"),
        ("postgresql://127.0.0.1:0/fixture_admin", "端口必须"),
        ("postgresql://127.0.0.1:65536/fixture_admin", "端口必须"),
    ):
        monkeypatch.setenv("AIA_TEST_DATABASE_URL", raw)
        with pytest.raises(pytest.fail.Exception, match=reason):
            _validated_pg_url()


@pytest.mark.parametrize("dbname", ["fixture_admin", ""])
def test_rv01_pg_rejects_dbname_override(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL, dbname: str
) -> None:
    url = pg_url_env.update_query_dict({"dbname": dbname})
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", url.render_as_string())
    with pytest.raises(pytest.fail.Exception, match="禁止指定 dbname"):
        _validated_pg_url()

    isolated = _isolated_pg_url(url, "rv01_fixture")
    assert isolated.database == "rv01_fixture"
    assert "dbname" not in isolated.query


@pytest.mark.parametrize("name", ["PGHOST", "PGHOSTADDR"])
def test_rv01_pg_rejects_non_loopback_environment(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL, name: str
) -> None:
    monkeypatch.setenv(name, "192.0.2.1")
    with pytest.raises(pytest.fail.Exception, match=f"{name} 指向非回环地址"):
        _validated_pg_url()


def test_rv01_pg_rejects_unknown_query_option(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL
) -> None:
    url = pg_url_env.update_query_dict({"unknown_option": "synthetic"})
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", url.render_as_string())
    with pytest.raises(pytest.fail.Exception, match="含不允许的查询参数"):
        _validated_pg_url()


@pytest.mark.parametrize(
    ("option", "values"),
    [
        ("sslmode", ("require", "disable")),
        ("connect_timeout", ("2", "5")),
    ],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_rv01_pg_rejects_duplicate_query_option(
    monkeypatch: pytest.MonkeyPatch,
    pg_url_env: URL,
    option: str,
    values: tuple[str, str],
    reverse: bool,
) -> None:
    url = pg_url_env.update_query_dict({option: values[::-1] if reverse else values})
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", url.render_as_string())
    with pytest.raises(pytest.fail.Exception, match="含重复的查询参数"):
        _validated_pg_url()


@pytest.mark.parametrize("explicit_loopback_env", [False, True])
def test_rv01_pg_accepts_loopback_url(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL, explicit_loopback_env: bool
) -> None:
    if explicit_loopback_env:
        monkeypatch.setenv("PGHOST", PG_LOOPBACK)
        monkeypatch.setenv("PGHOSTADDR", PG_LOOPBACK)
    url = _validated_pg_url()
    assert url == pg_url_env

    isolated = _isolated_pg_url(url, "rv01_fixture")
    assert isolated.host == PG_LOOPBACK
    assert isolated.port == url.port
    assert isolated.query["hostaddr"] == PG_LOOPBACK


@pytest.mark.parametrize(
    ("encoded_dbname", "dbname"),
    [
        ("fixture%20admin", "fixture admin"),
        ("fixture%2520admin", "fixture%20admin"),
        ("fixture_admin", "fixture_admin"),
    ],
)
def test_rv01_pg_decodes_admin_dbname_once(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL, encoded_dbname: str, dbname: str
) -> None:
    connection = object()

    def connect(**options: object) -> object:
        assert options["dbname"] == dbname
        return connection

    monkeypatch.setattr(psycopg, "connect", connect)
    # SQLAlchemy 2.0.30 can leave the database name encoded in the URL object.
    assert _connect_pg_admin(pg_url_env.set(database=encoded_dbname)) is connection

    base_url = pg_url_env.set(database="").render_as_string()
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", f"{base_url}{encoded_dbname}")
    assert _connect_pg_admin(_validated_pg_url()) is connection


@pytest.mark.parametrize(
    ("encoded_dbname", "reason"),
    [
        ("fixture%00admin", "管理库名含 NUL"),
        ("fixture%FF", "管理库名不是合法 UTF-8"),
    ],
)
def test_rv01_pg_rejects_invalid_admin_dbname(
    monkeypatch: pytest.MonkeyPatch, pg_url_env: URL, encoded_dbname: str, reason: str
) -> None:
    connect = Mock()
    monkeypatch.setattr(psycopg, "connect", connect)

    with pytest.raises(pytest.fail.Exception, match=reason):
        _connect_pg_admin(pg_url_env.set(database=encoded_dbname))
    connect.assert_not_called()

    base_url = pg_url_env.set(database="").render_as_string()
    monkeypatch.setenv("AIA_TEST_DATABASE_URL", f"{base_url}{encoded_dbname}")
    url = _validated_pg_url()
    with pytest.raises(pytest.fail.Exception, match=reason):
        _connect_pg_admin(url)
    connect.assert_not_called()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (psycopg.ProgrammingError, "管理连接的参数无效"),
        (psycopg.OperationalError, "无法连接"),
    ],
)
def test_rv01_pg_fails_on_admin_connection_errors(
    monkeypatch: pytest.MonkeyPatch,
    pg_url_env: URL,
    error: type[Exception],
    reason: str,
) -> None:
    def fail_connect(**options: object) -> None:
        assert options["host"] == options["hostaddr"] == PG_LOOPBACK
        assert options["port"] == pg_url_env.port
        raise error

    monkeypatch.setattr(psycopg, "connect", fail_connect)
    with pytest.raises(pytest.fail.Exception, match=reason):
        _connect_pg_admin(_validated_pg_url())


@pytest.fixture(scope="module")
def pg() -> Iterator[Engine]:
    url = _validated_pg_url()
    admin = _connect_pg_admin(url)
    db_label = f"rv01_{uuid.uuid4().hex}"
    db_name = sql.Identifier(db_label)
    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(db_name))
        try:
            isolated = _isolated_pg_url(url, db_label)
            backend = Path(__file__).resolve().parents[3] / "src" / "backend"
            config = Config(str(backend / "alembic.ini"))
            config.cmd_opts = SimpleNamespace(
                x=[f"url={isolated.render_as_string(hide_password=False)}"]
            )
            command.upgrade(config, "head")
            engine = create_engine(isolated, hide_parameters=True)
            try:
                with engine.begin() as conn:
                    conn.execute(
                        insert(securities).values(
                            code=CODE,
                            type="stock",
                            name="虚构复盘证券",
                            exchange="SH",
                            listing_status="listed",
                        )
                    )
                    conn.execute(
                        pg_insert(trading_calendar)
                        .values(date=END, is_open=True)
                        .on_conflict_do_nothing()
                    )
                yield engine
            finally:
                engine.dispose()
        finally:
            drop_database(admin, db_label)


@pytest.fixture
def owner(pg: Engine) -> uuid.UUID:
    identifier = uuid.uuid4()
    with pg.begin() as conn:
        conn.execute(
            insert(users).values(
                id=identifier,
                username=f"rv01_{identifier.hex[:8]}",
                password_hash="synthetic-password-hash",
                role="user",
                status="approved",
            )
        )
    return identifier


@pytest.fixture
def http(
    pg: Engine, owner: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setattr(service, "_now", lambda: CUTOFF)
    config_dir = Path(__file__).resolve().parents[3] / "config"
    monkeypatch.setattr(
        Settings,
        "settings_customise_sources",
        classmethod(
            lambda cls, settings_cls, init_settings, **kwargs: (init_settings,)
        ),
    )
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=SecretStr(pg.url.render_as_string(hide_password=False)),
        redis_url=None,
        app_master_key=None,
        session_cookie_secure=False,
        api_prefix="/api/v1",
        config_dir=config_dir,
        business=load_yaml_dir(config_dir),
    )
    app = create_app(settings)
    app.dependency_overrides.update(
        {
            deps.current_auth: lambda: SimpleNamespace(user_id=owner),
            deps.get_engine: lambda: pg,
            # These requests omit idempotency keys, so the Redis dependency is unused.
            deps.get_redis: object,
            deps.get_settings: lambda: settings,
        }
    )
    client = TestClient(app)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def paired_trades(pg: Engine, owner: uuid.UUID) -> list[uuid.UUID]:
    account, batch = uuid.uuid4(), uuid.uuid4()
    pair = [_trade(owner, account, "buy"), _trade(owner, account, "sell", batch)]
    with pg.begin() as conn:
        conn.execute(
            insert(accounts).values(id=account, user_id=owner, name="虚构账户")
        )
        conn.execute(
            insert(import_batches).values(
                id=batch,
                user_id=owner,
                account_id=account,
                status="committed",
                committed_at=COMMITTED,
            )
        )
        conn.execute(insert(trades), pair)
    return [row["id"] for row in pair]


@pytest.fixture
def no_market_reads(pg: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(service, "_benchmark_and_drawdowns", _reject_market)
    monkeypatch.setattr(service, "_market_rows", _reject_market)

    def reject_sql(
        _conn: object, _cursor: object, statement: str, *_args: object
    ) -> None:
        forbidden = re.search(r"\b(daily_bars|trading_calendar)\b", statement, re.IGNORECASE)
        if forbidden is not None:
            pytest.fail(f"指标关闭时查询了 {forbidden.group(1)}")

    event.listen(pg, "before_cursor_execute", reject_sql)
    try:
        yield
    finally:
        event.remove(pg, "before_cursor_execute", reject_sql)


def _save(
    http: TestClient,
    path: str = REVIEWS,
    trade_ids: tuple[uuid.UUID, ...] = (),
    **extra: object,
) -> dict[str, Any]:
    response = http.post(
        path,
        json={
            "security_code": CODE,
            "period_start": START.isoformat(),
            "period_end": END.isoformat(),
            "trade_ids": [str(identifier) for identifier in trade_ids],
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_rv01_save_first_and_next_paired_versions_without_market_reads(
    http: TestClient, pg: Engine, paired_trades: list[uuid.UUID], no_market_reads: None
) -> None:
    configured = urlsplit(os.environ["AIA_TEST_DATABASE_URL"], allow_fragments=False)
    assert pg.url.host == configured.hostname
    assert pg.url.port == configured.port
    pair = tuple(paired_trades)
    first = _save(http, trade_ids=pair)
    revised = _save(http, f"{REVIEWS}/{first['id']}/versions", pair, base_version_no=1)
    for version_no, detail in enumerate((first, revised), start=1):
        version = detail["current_version"]
        assert version["version_no"] == version_no
        assert version["trade_ids"] == [str(identifier) for identifier in pair]
        assert version["data_as_of"] == COMMITTED.isoformat()
        assert detail["data_as_of"] == COMMITTED.isoformat()
        _assert_empty(version)


def test_rv01_public_bar_changes_do_not_move_saved_data_as_of(
    http: TestClient, pg: Engine, paired_trades: list[uuid.UUID]
) -> None:
    fetched_at = COMMITTED + dt.timedelta(days=1)
    # 仅在一次性隔离库构造虚构公共行情，用于检测跨边界时间污染。
    with pg.begin() as conn:
        conn.execute(
            insert(daily_bars).values(
                code=CODE,
                trade_date=END,
                adj_type="qfq",
                close=Decimal(12),
                fetched_at=fetched_at,
                source="fake",
            )
        )
    pair = tuple(paired_trades)
    first = _save(http, trade_ids=pair)
    with pg.begin() as conn:
        conn.execute(
            update(daily_bars)
            .where(
                daily_bars.c.code == CODE,
                daily_bars.c.trade_date == END,
                daily_bars.c.adj_type == "qfq",
            )
            .values(fetched_at=fetched_at + dt.timedelta(days=1))
        )
    revised = _save(http, f"{REVIEWS}/{first['id']}/versions", pair, base_version_no=1)
    assert first["data_as_of"] == revised["data_as_of"] == COMMITTED.isoformat()


def test_rv01_excluded_refs_and_old_version_stay_frozen(
    http: TestClient,
    pg: Engine,
    paired_trades: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    no_market_reads: None,
) -> None:
    buy, sell = paired_trades
    before_commit = COMMITTED - dt.timedelta(seconds=1)
    monkeypatch.setattr(service, "_now", lambda: before_commit)
    first = _save(http, trade_ids=(sell, buy, sell))
    path = f"{REVIEWS}/{first['id']}/versions"
    v1 = first["current_version"]
    assert v1["trade_ids"] == [str(buy)]
    assert v1["excluded_trade_ids"] == [str(sell)]
    with pg.begin() as conn:
        conn.execute(
            update(trades)
            .where(trades.c.id == buy)
            .values(
                voided_at=COMMITTED,
                void_reason="synthetic",
            )
        )
    monkeypatch.setattr(service, "_now", lambda: COMMITTED)
    v2 = _save(http, path, (sell, buy, buy), base_version_no=1)["current_version"]
    assert v2["trade_ids"] == [str(sell)]
    assert v2["excluded_trade_ids"] == [str(buy)]
    assert v2["data_as_of"] == COMMITTED.isoformat() != v1["data_as_of"]
    assert v1["evidence"]
    assert v1["evidence"] != v2["evidence"]
    _assert_empty(v1)
    _assert_empty(v2)
    with pg.connect() as conn:
        for version, identifier, reason in (
            (v1, sell, "not_yet_available"),
            (v2, buy, "voided_by_cutoff"),
        ):
            stored = conn.execute(
                select(data_snapshots.c["items"]).where(
                    data_snapshots.c.id == uuid.UUID(version["snapshot_id"])
                )
            ).scalar_one()
            assert stored["excluded_trades"] == [
                {"trade_id": str(identifier), "reason": reason}
            ]
    old = http.get(f"{path}/1")
    assert old.status_code == 200, old.text
    assert old.json() == v1


def test_rv01_security_note_without_account_or_trades_survives_detail_refresh(
    http: TestClient, no_market_reads: None
) -> None:
    note = "只记录虚构证券的复盘想法。\n刷新后保留原文。"
    created = _save(http, lessons=note)
    path = f"{REVIEWS}/{created['id']}"
    for _ in range(2):
        response = http.get(path)
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["current_version"] == created["current_version"]
        assert detail["current_version"]["lessons"] == note
        assert detail["current_version"]["trade_ids"] == []
        assert detail["evidence"] == []
        assert detail["data_as_of"] is None
        _assert_empty(detail["current_version"])
        assert detail["gaps"] == detail["current_version"]["gaps"]
