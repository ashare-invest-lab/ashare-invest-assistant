# ruff: noqa: S101
"""P1 迁移验收。所有数据均为虚构夹具，仅写入本次创建的一次性测试库。"""

from __future__ import annotations

import datetime as dt
import os
import re
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from psycopg import Cursor, sql
from psycopg import Error as PgError
from sqlalchemy import (
    Connection,
    Engine,
    MetaData,
    Table,
    create_engine,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Dialect, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError
from sqlalchemy.pool import ConnectionPoolEntry, NullPool

from app.db.base import metadata
from app.db.migration_check import script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.users import users

REVISION = "0047"
PARENT = "0046"
SCHEMA = "market"
DB_PREFIX = "aia_t_readers4c_"
AT = dt.datetime(2026, 11, 30, 8, tzinfo=dt.UTC)
OWNERSHIP = ("source", "source_licence_id")
TIME_COLUMNS = ("first_seen_at", "fetched_at", "ingested_at")
BATCH = "reader_ingest_batches"
RECEIPT = "reader_ingest_receipts"
FUND_OBSERVATION = "fund_flow_version_observations"
FINANCIAL_OBSERVATION = "financial_report_version_observations"
BATCH_KEY = (*OWNERSHIP, "batch_id")
RECEIPT_KEY = (*BATCH_KEY, "receipt_id")
RECEIPT_OWNER_KEY = (*OWNERSHIP, "receipt_id")
REQUEST_KEY = (*OWNERSHIP, "dataset", "endpoint_template", "subject", "window_start", "window_end")


@dataclass(frozen=True)
class VersionTable:
    name: str
    business_key: tuple[str, ...]
    observation: str
    available: str
    read_index: tuple[str, ...]


FUND_FLOW = VersionTable(
    "fund_flow_versions",
    ("code", "trade_date"),
    FUND_OBSERVATION,
    "available_at",
    ("code", "trade_date", "available_at", "revision"),
)
FINANCIAL = VersionTable(
    "financial_report_versions",
    ("issuer_id", "security_class", "report_type", "period_end"),
    FINANCIAL_OBSERVATION,
    "available_from",
    ("code", "report_type", "period_end", "available_from", "revision"),
)
VERSION_TABLES = (FUND_FLOW, FINANCIAL)


TABLES = (
    BATCH,
    RECEIPT,
    *(spec.name for spec in VERSION_TABLES),
    FUND_OBSERVATION,
    FINANCIAL_OBSERVATION,
)


def _require_database(actual: str | None, expected: str) -> None:
    if re.fullmatch(DB_PREFIX + r"[0-9a-f]{16}", expected) is None or actual != expected:
        raise RuntimeError("拒绝在非本次创建的一次性库执行 SQL")


def _guard_cursor(cursor: Cursor[tuple[Any, ...]], name: str) -> None:
    cursor.execute("SELECT current_database()")
    row = cursor.fetchone()
    _require_database(row[0] if row else None, name)


@pytest.mark.parametrize("actual", ["aia", DB_PREFIX + "0" * 16])
def test_database_guard_rejects_other_database(actual: str) -> None:
    with pytest.raises(RuntimeError, match="非本次创建"):
        _require_database(actual, DB_PREFIX + "1" * 16)


def test_database_guard_requires_prefix_and_allows_created_database() -> None:
    with pytest.raises(RuntimeError, match="非本次创建"):
        _require_database("aia", "aia")
    _require_database(DB_PREFIX + "1" * 16, DB_PREFIX + "1" * 16)


def _migrate(engine: Engine, direction: str, revision: str) -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    # 让 Alembic env.py 复用带库名守卫的测试引擎。
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATABASE_URL", engine.url.render_as_string())
        patch.setattr(sa, "engine_from_config", lambda *args, **kwargs: engine)
        migration = command.upgrade if direction == "upgrade" else command.downgrade
        migration(config, revision)


@contextmanager
def disposable_database(
    record_testsuite_property: Callable[[str, str], None],
) -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("AIA_TEST_DATABASE_URL 未设置", pytrace=False)
    try:
        url = make_url(dsn)
    except ArgumentError:
        pytest.fail("AIA_TEST_DATABASE_URL 格式无效", pytrace=False)
    if url.get_backend_name() != "postgresql" or not url.database:
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定 PostgreSQL 数据库", pytrace=False)

    name = DB_PREFIX + secrets.token_hex(8)
    _require_database(name, name)
    maintenance = url.set(drivername="postgresql", database="postgres")
    with psycopg.connect(
        maintenance.render_as_string(hide_password=False), autocommit=True
    ) as admin:
        if admin.execute("SELECT current_database()").fetchone() != ("postgres",):
            raise RuntimeError("维护连接未指向 postgres")
        identifier = sql.Identifier(name)
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(identifier))
        try:
            record_testsuite_property("readers4c_migration_database", name)
            engine = create_engine(
                url.set(drivername="postgresql+psycopg", database=name),
                hide_parameters=True,
                poolclass=NullPool,  # 回滚／提交后的核验使用独立 PG 会话
            )

            @event.listens_for(engine, "do_connect")
            def guard_new_connection(
                dialect: Dialect,
                _record: ConnectionPoolEntry,
                args: list[Any],
                kwargs: dict[str, Any],
            ) -> psycopg.Connection[tuple[Any, ...]]:
                raw = cast(psycopg.Connection[tuple[Any, ...]], dialect.connect(*args, **kwargs))
                try:
                    with raw.cursor() as cursor:
                        _guard_cursor(cursor, name)
                    raw.rollback()
                except BaseException:
                    raw.close()
                    raise
                return raw

            @event.listens_for(engine, "before_cursor_execute")
            def guard_statement(conn: Connection, *_args: object) -> None:
                raw = cast(psycopg.Connection[tuple[Any, ...]], conn.connection.driver_connection)
                with raw.cursor() as cursor:
                    _guard_cursor(cursor, name)

            try:
                _migrate(engine, "upgrade", PARENT)
                yield engine
            finally:
                engine.dispose()
        finally:
            _require_database(name, name)
            if admin.execute("SELECT current_database()").fetchone() != ("postgres",):
                raise RuntimeError("维护连接未指向 postgres")
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))
            assert (
                admin.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
                is None
            )
            record_testsuite_property("readers4c_dropped_database", name)


@pytest.fixture(scope="module")
def isolated_database(record_testsuite_property: Callable[[str, str], None]) -> Iterator[Engine]:
    with disposable_database(record_testsuite_property) as engine:
        yield engine


@pytest.fixture(scope="module")
def upgraded_database(isolated_database: Engine) -> Iterator[Engine]:
    _migrate(isolated_database, "upgrade", REVISION)
    try:
        yield isolated_database
    finally:
        _migrate(isolated_database, "downgrade", PARENT)


@pytest.fixture
def migrated(upgraded_database: Engine) -> Iterator[Connection]:
    with upgraded_database.connect() as conn:
        yield conn
        # 关闭连接时回滚该用例的夹具和失败语句。


def _table(conn: Connection, name: str) -> Table:
    return Table(name, MetaData(), autoload_with=conn, schema=SCHEMA)


def _version(conn: Connection) -> str:
    return cast(
        str, conn.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one()
    )


def _licence(migrated: Connection) -> UUID:
    owner_id, licence_id = uuid4(), uuid4()
    migrated.execute(
        users.insert().values(
            id=owner_id,
            username=f"p1fixture_{owner_id.hex[:20]}",
            password_hash="!",  # noqa: S106  无效的占位值，用于虚构禁用用户
            role="user",
            status="disabled",
        )
    )
    # FK 验收只需有被引用的许可行。虚构软删除行无需任何证书材料。
    migrated.execute(
        user_data_licences.insert().values(
            id=licence_id,
            user_id=owner_id,
            tier="free",
            seal_key_version=1,
            status="invalid",
            deleted_at=AT,
        )
    )
    return licence_id


@pytest.fixture
def licence_id(migrated: Connection) -> UUID:
    return _licence(migrated)


def _batch_values(licence_id: UUID, dataset: str = "fund_flow") -> dict[str, object]:
    return {
        "source": "mairui",
        "source_licence_id": licence_id,
        "batch_id": uuid4(),
        "dataset": dataset,
        "window_start": AT.date(),
        "window_end": AT.date(),
        "registered_at": AT,
    }


def _receipt_values(batch: dict[str, object]) -> dict[str, object]:
    return {
        **{key: batch[key] for key in (*BATCH_KEY, "dataset", "window_start", "window_end")},
        "receipt_id": uuid4(),
        "endpoint_template": "/fixture/{subject}",
        "subject": "synthetic-subject",
        "requested_at": AT,
    }


def _register(conn: Connection, licence_id: UUID, dataset: str) -> dict[str, object]:
    batch = _batch_values(licence_id, dataset)
    receipt = _receipt_values(batch)
    conn.execute(_table(conn, BATCH).insert().values(batch))
    conn.execute(_table(conn, RECEIPT).insert().values(receipt))
    return receipt


def _observation_values(spec: VersionTable, version: dict[str, object]) -> dict[str, object]:
    return {
        **{
            key: version[key]
            for key in (
                *RECEIPT_KEY,
                *spec.business_key,
                "revision",
                "observation_key",
                "payload_hash",
            )
        },
        "observed_at": AT,
    }


@pytest.fixture(params=VERSION_TABLES, ids=lambda spec: spec.name)
def spec(request: pytest.FixtureRequest) -> VersionTable:
    version_table: VersionTable = request.param
    return version_table


@pytest.fixture
def table(migrated: Connection, spec: VersionTable) -> Table:
    return _table(migrated, spec.name)


def _version_values(spec: VersionTable, receipt: dict[str, object]) -> dict[str, object]:
    values: dict[str, object] = {
        **{key: receipt[key] for key in RECEIPT_KEY},
        "code": "999991.SH",
        "revision": 1,
        "payload": {"fixture": True},
        "payload_hash": sha256(b'{"fixture":true}').hexdigest(),
        "observation_key": "synthetic-observation",
        "first_seen_at": AT,
        "fetched_at": AT,
        "ingested_at": AT + dt.timedelta(minutes=1),
        spec.available: AT + dt.timedelta(minutes=2),
    }
    if spec is FUND_FLOW:
        values.update(trade_date=AT.date(), is_final=False, is_suspended=False, is_correction=False)
    else:
        values.update(
            id=uuid4(),
            issuer_id="fictional-issuer",
            security_class="fixture-class",
            report_type="income",
            report_period="q3",
            period_end=dt.date(2026, 9, 30),
            announce_date=AT.date(),
            is_restated=False,
        )
    return values


def _version_receipt(conn: Connection, licence_id: UUID, spec: VersionTable) -> dict[str, object]:
    dataset = "fund_flow" if spec is FUND_FLOW else "financial_report"
    if inspect(conn).has_table(RECEIPT, schema=SCHEMA):
        return _register(conn, licence_id, dataset)
    # 在原迁移上复验时，版本表约束测试仍可独立执行，账本缺失由结构测试检出。
    return _receipt_values(_batch_values(licence_id, dataset))


@pytest.fixture
def row(migrated: Connection, spec: VersionTable, licence_id: UUID) -> dict[str, object]:
    return _version_values(spec, _version_receipt(migrated, licence_id, spec))


def _assert_sqlstate(error: DBAPIError, expected: str) -> PgError:
    assert isinstance(error.orig, PgError)
    assert error.orig.sqlstate == expected
    return error.orig


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_version_rows_are_append_only(
    migrated: Connection, table: Table, row: dict[str, object], operation: str
) -> None:
    migrated.execute(table.insert().values(row))
    statement = _mutation(table, operation, {"revision": row["revision"]})
    if operation == "TRUNCATE":
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(
        DBAPIError, match=rf"market\.{table.name} 只追加/不可变：禁止 {operation}"
    ) as rejected:
        migrated.execute(statement)
    _assert_sqlstate(rejected.value, "23001")


@pytest.mark.parametrize("column", [*TIME_COLUMNS, "available", *OWNERSHIP])
def test_missing_required_evidence_is_rejected(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object], column: str
) -> None:
    column = spec.available if column == "available" else column
    if column in OWNERSHIP:
        row[column] = None
    else:
        del row[column]
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(table.insert().values(row))
    error = _assert_sqlstate(rejected.value, "23502")
    assert error.diag.column_name == column


@pytest.mark.parametrize("column", TIME_COLUMNS)
def test_out_of_order_time_is_rejected(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object], column: str
) -> None:
    row[column] = AT + dt.timedelta(minutes=5)
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(table.insert().values(row))
    error = _assert_sqlstate(rejected.value, "23514")
    assert error.diag.constraint_name == f"ck_{spec.name}_time_order"


@pytest.mark.parametrize(
    ("column", "value", "sqlstate"),
    [
        ("source", "tdx_local", "23514"),
        ("source_licence_id", None, "23503"),
        ("revision", 0, "23514"),
        ("revision", -1, "23514"),
    ],
)
def test_invalid_source_licence_or_revision_is_rejected(
    migrated: Connection,
    table: Table,
    row: dict[str, object],
    column: str,
    value: object,
    sqlstate: str,
) -> None:
    row[column] = uuid4() if column == "source_licence_id" else value
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(table.insert().values(row))
    _assert_sqlstate(rejected.value, sqlstate)


def test_business_key_and_revision_are_unique(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object]
) -> None:
    migrated.execute(table.insert().values(row))
    if spec is FINANCIAL:
        row.update(id=uuid4(), code="999992.SH")
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(table.insert().values(row))
    _assert_sqlstate(rejected.value, "23505")


def test_version_read_index_and_licence_fk(
    migrated: Connection, spec: VersionTable, table: Table
) -> None:
    inspector = inspect(migrated)
    assert tuple(table.primary_key.columns.keys()) == (*OWNERSHIP, *spec.business_key, "revision")
    fks = inspector.get_foreign_keys(spec.name, schema=SCHEMA)
    licence_fk = next(fk for fk in fks if fk["constrained_columns"] == ["source_licence_id"])
    assert licence_fk["referred_schema"] == "app"
    assert licence_fk["referred_table"] == "user_data_licences"
    assert licence_fk["referred_columns"] == ["id"]
    assert licence_fk["options"]["ondelete"] == "RESTRICT"

    indexes = inspector.get_indexes(spec.name, schema=SCHEMA)
    index = next(
        index for index in indexes if index["column_names"] == [*OWNERSHIP, *spec.read_index]
    )
    sorting = index["column_sorting"]
    assert all("desc" in sorting[name] for name in spec.read_index[-3:])


def _mutation(table: Table, operation: str, update: dict[str, object]) -> sa.Executable:
    if operation == "UPDATE":
        return table.update().values(update)
    if operation == "DELETE":
        return table.delete()
    return text(f"TRUNCATE TABLE {table.fullname} CASCADE")


def _assert_constraint(error: DBAPIError, sqlstate: str, constraint: str) -> None:
    assert _assert_sqlstate(error, sqlstate).diag.constraint_name == constraint


@pytest.mark.parametrize("name", TABLES)
def test_structure_matches_metadata(migrated: Connection, name: str) -> None:
    reflected = _table(migrated, name)
    declared = metadata.tables[reflected.fullname]
    inspector = inspect(migrated)
    assert reflected.c.keys() == declared.c.keys()
    dialect = migrated.dialect
    for actual, expected in zip(reflected.c, declared.c, strict=True):
        assert actual.type.compile(dialect) == expected.type.compile(dialect)
        assert actual.nullable == expected.nullable
        assert actual.server_default is expected.server_default is None
        assert actual.default is expected.default is None
    assert tuple(reflected.primary_key.columns.keys()) == tuple(declared.primary_key.columns.keys())
    foreign_keys = inspector.get_foreign_keys(name, schema=SCHEMA)
    for fk in foreign_keys:
        options = fk["options"]
        ledger_reference = fk["referred_schema"] == SCHEMA and fk["referred_table"] != name
        assert bool(options.get("deferrable")) == ledger_reference
        assert options.get("initially") == ("DEFERRED" if ledger_reference else None)
        if fk["referred_schema"] == "app":
            assert options["ondelete"] == "RESTRICT"
        else:
            assert options.get("ondelete", "NO ACTION") == "NO ACTION"
    assert {
        (
            tuple(fk["constrained_columns"]),
            fk["referred_schema"],
            fk["referred_table"],
            tuple(fk["referred_columns"]),
            fk["options"].get("ondelete"),
            bool(fk["options"].get("deferrable")),
            fk["options"].get("initially"),
        )
        for fk in foreign_keys
    } == {
        (
            tuple(fk.columns.keys()),
            fk.referred_table.schema,
            fk.referred_table.name,
            tuple(element.column.name for element in fk.elements),
            fk.ondelete,
            bool(fk.deferrable),
            fk.initially,
        )
        for fk in declared.foreign_key_constraints
    }
    unique_keys = {
        (constraint["name"], tuple(constraint["column_names"]))
        for constraint in inspector.get_unique_constraints(name, schema=SCHEMA)
    }
    assert unique_keys == {
        (constraint.name, tuple(constraint.columns.keys()))
        for constraint in declared.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    if name == BATCH:
        assert tuple(reflected.primary_key.columns.keys()) == BATCH_KEY
    if name == RECEIPT:
        assert tuple(reflected.primary_key.columns.keys()) == RECEIPT_KEY
        assert {key for _, key in unique_keys} == {RECEIPT_OWNER_KEY, REQUEST_KEY}
    assert {check["name"] for check in inspector.get_check_constraints(name, schema=SCHEMA)} == {
        check.name for check in declared.constraints if isinstance(check, sa.CheckConstraint)
    }
    assert {
        index["name"]
        for index in inspector.get_indexes(name, schema=SCHEMA)
        if not index.get("duplicates_constraint")
    } == {index.name for index in declared.indexes}


@pytest.mark.parametrize("name", TABLES)
def test_trigger_events_and_granularity(migrated: Connection, name: str) -> None:
    events = migrated.execute(
        text("""
            SELECT event_manipulation, action_timing, action_orientation
            FROM information_schema.triggers
            WHERE event_object_schema = 'market' AND event_object_table = :name
            UNION ALL
            SELECT 'TRUNCATE', 'BEFORE', 'STATEMENT'
            FROM pg_trigger
            WHERE tgrelid = to_regclass(:qualified)
                AND NOT tgisinternal AND tgtype = 34 AND tgenabled = 'O'
        """),
        {"name": name, "qualified": f"{SCHEMA}.{name}"},
    ).all()
    assert sorted(events) == [
        ("DELETE", "BEFORE", "ROW"),
        ("TRUNCATE", "BEFORE", "STATEMENT"),
        ("UPDATE", "BEFORE", "ROW"),
    ]


def test_upgrade_downgrade_restores_tables_and_purge_row_owner(
    upgraded_database: Engine,
) -> None:
    with upgraded_database.connect() as conn:
        assert _version(conn) == REVISION
        head_tables = set(inspect(conn).get_table_names(schema=SCHEMA))
        assert set(TABLES) <= head_tables
        previous = conn.scalar(
            text("SELECT 'app.purge_row_owner_pre0044(text,jsonb)'::regprocedure::oid")
        )
        assert previous is not None
        assert (
            conn.scalar(text("SELECT to_regprocedure('market.reject_reader_version_mutation()')"))
            is None
        )

    _migrate(upgraded_database, "downgrade", PARENT)
    try:
        with upgraded_database.connect() as conn:
            assert _version(conn) == PARENT
            assert set(inspect(conn).get_table_names(schema=SCHEMA)) == head_tables - set(TABLES)
            assert (
                conn.scalar(text("SELECT 'app.purge_row_owner(text,jsonb)'::regprocedure::oid"))
                == previous
            )
            assert (
                conn.scalar(
                    text("SELECT to_regprocedure('app.purge_row_owner_pre0044(text,jsonb)')")
                )
                is None
            )
    finally:
        _migrate(upgraded_database, "upgrade", REVISION)
    with upgraded_database.connect() as conn:
        assert _version(conn) == REVISION
        assert set(inspect(conn).get_table_names(schema=SCHEMA)) == head_tables


@pytest.mark.parametrize("column", ["batch_id", "receipt_id", "source_licence_id"])
def test_version_requires_same_batch_receipt_and_licence(
    migrated: Connection,
    spec: VersionTable,
    table: Table,
    row: dict[str, object],
    column: str,
) -> None:
    row[column] = _licence(migrated) if column == "source_licence_id" else uuid4()
    migrated.execute(table.insert().values(row))
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _assert_constraint(rejected.value, "23503", f"fk_{spec.name}_receipt")


def test_finality_receipt_must_belong_to_version_licence(
    migrated: Connection,
    licence_id: UUID,
) -> None:
    receipt = _register(migrated, licence_id, "fund_flow")
    other = _register(migrated, _licence(migrated), "fund_flow")
    row = _version_values(FUND_FLOW, receipt)
    row.update(is_final=True, finality_receipt_id=other["receipt_id"])
    migrated.execute(_table(migrated, FUND_FLOW.name).insert().values(row))
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _assert_constraint(rejected.value, "23503", "fk_fund_flow_versions_finality_receipt")


def test_source_publication_may_be_unknown_but_not_after_availability(
    migrated: Connection,
    spec: VersionTable,
    table: Table,
    row: dict[str, object],
) -> None:
    migrated.execute(table.insert().values(row))
    row["revision"] = 2
    if spec is FINANCIAL:
        row["id"] = uuid4()
    migrated.execute(table.insert().values(**row, source_published_at=row[spec.available]))
    row["revision"] = 3
    if spec is FINANCIAL:
        row["id"] = uuid4()
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(
            table.insert().values(**row, source_published_at=AT + dt.timedelta(minutes=3))
        )
    _assert_constraint(rejected.value, "23514", f"ck_{spec.name}_source_published_at")


@pytest.mark.parametrize("after_close", [True, False], ids=["at_15", "before_15"])
def test_fund_flow_finality_uses_beijing_trade_date_close(
    migrated: Connection,
    licence_id: UUID,
    after_close: bool,
) -> None:
    receipt = _version_receipt(migrated, licence_id, FUND_FLOW)
    row = _version_values(FUND_FLOW, receipt)
    fetched = AT.replace(hour=7) - dt.timedelta(seconds=int(not after_close))
    row.update(
        is_final=True,
        finality_receipt_id=receipt["receipt_id"],
        first_seen_at=fetched,
        fetched_at=fetched,
    )
    statement = _table(migrated, FUND_FLOW.name).insert().values(row)
    if after_close:
        migrated.execute(statement)
    else:
        with pytest.raises(DBAPIError) as rejected:
            migrated.execute(statement)
        _assert_constraint(rejected.value, "23514", "ck_fund_flow_versions_final_after_close")


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("supersedes_id", "supersedes_not_self"),
        ("issuer_id", "issuer_id_nonempty"),
        ("security_class", "security_class_nonempty"),
    ],
)
def test_financial_identity_and_predecessor(
    migrated: Connection,
    licence_id: UUID,
    column: str,
    constraint: str,
) -> None:
    row = _version_values(FINANCIAL, _version_receipt(migrated, licence_id, FINANCIAL))
    row[column] = row["id"] if column == "supersedes_id" else ""
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(_table(migrated, FINANCIAL.name).insert().values(row))
    _assert_constraint(rejected.value, "23514", f"ck_financial_report_versions_{constraint}")


@pytest.mark.parametrize(
    ("column", "value", "state", "constraint"),
    [
        ("source", "tdx_local", "23514", "source"),
        ("source_licence_id", uuid4(), "23503", "licence"),
        ("dataset", "factor", "23514", "dataset"),
        ("window_end", AT.date() - dt.timedelta(days=1), "23514", "window_order"),
    ],
)
def test_batch_rejects_invalid_registration(
    migrated: Connection,
    licence_id: UUID,
    column: str,
    value: object,
    state: str,
    constraint: str,
) -> None:
    row = _batch_values(licence_id)
    row[column] = value
    prefix = "fk" if state == "23503" else "ck"
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(_table(migrated, BATCH).insert().values(row))
    _assert_constraint(rejected.value, state, f"{prefix}_{BATCH}_{constraint}")


@pytest.mark.parametrize(
    ("column", "value", "state", "constraint"),
    [
        ("batch_id", uuid4(), "23503", "batch"),
        ("received_at", AT - dt.timedelta(seconds=1), "23514", "received_at"),
        ("raw_hash", "a" * 63, "23514", "raw_hash"),
        ("raw_hash", "g" * 64, "23514", "raw_hash"),
        ("committed_at", AT, "23514", "committed_at"),
    ],
)
def test_receipt_rejects_invalid_evidence(
    migrated: Connection,
    licence_id: UUID,
    column: str,
    value: object,
    state: str,
    constraint: str,
) -> None:
    batch = _batch_values(licence_id)
    migrated.execute(_table(migrated, BATCH).insert().values(batch))
    row = _receipt_values(batch)
    row[column] = value
    prefix = "fk" if state == "23503" else "ck"
    statement: sa.Executable = _table(migrated, RECEIPT).insert().values(row)
    if state == "23503":
        migrated.execute(statement)
        statement = text("SET CONSTRAINTS ALL IMMEDIATE")
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(statement)
    _assert_constraint(rejected.value, state, f"{prefix}_{RECEIPT}_{constraint}")


def test_receipt_request_is_idempotent_across_batches(
    migrated: Connection,
    licence_id: UUID,
) -> None:
    first = _register(migrated, licence_id, "fund_flow")
    second_batch = _batch_values(licence_id)
    migrated.execute(_table(migrated, BATCH).insert().values(second_batch))
    second = _receipt_values(second_batch)
    assert second["receipt_id"] != first["receipt_id"]
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(_table(migrated, RECEIPT).insert().values(second))
    _assert_constraint(rejected.value, "23505", f"uq_{RECEIPT}_request")


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_receipt_commit_and_mutation_rules(
    migrated: Connection,
    licence_id: UUID,
    operation: str,
) -> None:
    _register(migrated, licence_id, "fund_flow")
    table = _table(migrated, RECEIPT)
    if operation == "UPDATE":
        migrated.execute(table.update().values(received_at=AT, raw_hash="aB" * 32))
        migrated.execute(table.update().values(committed_at=AT + dt.timedelta(seconds=1)))
        assert migrated.scalar(select(table.c.committed_at)) == AT + dt.timedelta(seconds=1)
    if operation == "TRUNCATE":
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(
        DBAPIError, match=rf"market\.{table.name} 只追加/不可变：禁止 {operation}"
    ) as rejected:
        migrated.execute(_mutation(table, operation, {"committed_at": None}))
    _assert_sqlstate(rejected.value, "23001")


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_batch_is_append_only(migrated: Connection, licence_id: UUID, operation: str) -> None:
    table = _table(migrated, BATCH)
    migrated.execute(table.insert().values(_batch_values(licence_id)))
    if operation == "TRUNCATE":
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(
        DBAPIError, match=rf"market\.{table.name} 只追加/不可变：禁止 {operation}"
    ) as rejected:
        migrated.execute(_mutation(table, operation, {"registered_at": AT}))
    _assert_sqlstate(rejected.value, "23001")


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_observation_is_append_only(
    migrated: Connection,
    spec: VersionTable,
    table: Table,
    row: dict[str, object],
    operation: str,
) -> None:
    migrated.execute(table.insert().values(row))
    observation = _table(migrated, spec.observation)
    migrated.execute(observation.insert().values(_observation_values(spec, row)))
    if operation == "TRUNCATE":
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(
        DBAPIError, match=rf"market\.{observation.name} 只追加/不可变：禁止 {operation}"
    ) as rejected:
        migrated.execute(_mutation(observation, operation, {"observed_at": AT}))
    _assert_sqlstate(rejected.value, "23001")


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("revision", "version"),
        ("receipt_id", "receipt"),
    ],
)
def test_observation_requires_same_version_and_receipt(
    migrated: Connection,
    spec: VersionTable,
    table: Table,
    row: dict[str, object],
    column: str,
    constraint: str,
) -> None:
    migrated.execute(table.insert().values(row))
    observation = _table(migrated, spec.observation)
    values = _observation_values(spec, row)
    values[column] = 2 if column == "revision" else uuid4()
    migrated.execute(observation.insert().values(values))
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _assert_constraint(rejected.value, "23503", f"fk_{spec.observation}_{constraint}")


def test_observation_key_is_unique_across_versions(
    migrated: Connection,
    spec: VersionTable,
    table: Table,
    row: dict[str, object],
) -> None:
    migrated.execute(table.insert().values(row))
    observation = _table(migrated, spec.observation)
    migrated.execute(observation.insert().values(_observation_values(spec, row)))
    row["revision"] = 2
    if spec is FINANCIAL:
        row["id"] = uuid4()
    migrated.execute(table.insert().values(row))
    with pytest.raises(DBAPIError) as rejected:
        migrated.execute(observation.insert().values(_observation_values(spec, row)))
    _assert_constraint(rejected.value, "23505", f"pk_{spec.observation}")


@pytest.mark.parametrize("name", TABLES)
def test_downgrade_rejects_each_nonempty_table(
    migrated: Connection,
    licence_id: UUID,
    name: str,
) -> None:
    table = _table(migrated, name)
    # 暂移指向本迁移新表的外键，使六张表中恰好一张非空。DDL 与夹具均随事务回滚。
    for fk in inspect(migrated).get_foreign_keys(name, schema=SCHEMA):
        if fk["referred_schema"] == SCHEMA and fk["referred_table"] in TABLES:
            constraint = fk["name"]
            assert constraint is not None
            with Operations.context(MigrationContext.configure(migrated)) as operations:
                operations.drop_constraint(constraint, name, schema=SCHEMA, type_="foreignkey")
    batch = _batch_values(licence_id)
    receipt = _receipt_values(batch)
    if name in (BATCH, RECEIPT):
        row = batch if name == BATCH else receipt
    else:
        spec = FUND_FLOW if name in (FUND_FLOW.name, FUND_OBSERVATION) else FINANCIAL
        version = _version_values(spec, receipt)
        row = version if name == spec.name else _observation_values(spec, version)
    migrated.execute(table.insert().values(row))
    for peer in TABLES:
        if peer == name or inspect(migrated).has_table(peer, schema=SCHEMA):
            assert migrated.scalar(select(sa.func.count()).select_from(_table(migrated, peer))) == (
                1 if peer == name else 0
            )
    revision = script_directory().get_revision(REVISION)
    assert revision is not None
    with (
        Operations.context(MigrationContext.configure(migrated)),
        pytest.raises(DBAPIError, match=f"{name}.*nonempty") as rejected,
    ):
        revision.module.downgrade()
    _assert_sqlstate(rejected.value, "55000")
