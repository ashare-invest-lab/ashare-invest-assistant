# ruff: noqa: S101
"""P1 版本表迁移验收。虚构夹具只用于 127.0.0.1:55432 的回滚事务。"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from psycopg import Error as PgError
from sqlalchemy import Connection, DateTime, MetaData, Table, create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, OperationalError

from app.db.base import metadata
from app.db.migration_check import script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.users import users

REVISION = "0044"
SCHEMA = "market"
AT = dt.datetime(2026, 11, 30, 8, tzinfo=dt.UTC)
OWNERSHIP = ("source", "source_licence_id")
TIME_COLUMNS = ("first_seen_at", "fetched_at", "ingested_at")


@dataclass(frozen=True)
class VersionTable:
    name: str
    business_key: tuple[str, ...]
    available: str
    read_index: tuple[str, ...]


FUND_FLOW = VersionTable(
    "fund_flow_versions",
    ("code", "trade_date"),
    "available_at",
    ("code", "trade_date", "available_at", "revision"),
)
FINANCIAL = VersionTable(
    "financial_report_versions",
    ("issuer_id", "security_class", "report_type", "period_end"),
    "available_from",
    ("code", "report_type", "period_end", "available_from", "revision"),
)
VERSION_TABLES = (FUND_FLOW, FINANCIAL)


def test_offline_single_head() -> None:
    script = script_directory()
    assert len(script.get_heads()) == 1
    assert REVISION in {rev.revision for rev in script.walk_revisions()}
    revision = script.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == "0043"


@pytest.mark.parametrize("spec", VERSION_TABLES, ids=lambda spec: spec.name)
def test_metadata_declares_version_key(spec: VersionTable) -> None:
    table = metadata.tables[f"{SCHEMA}.{spec.name}"]
    assert tuple(table.primary_key.columns.keys()) == (*OWNERSHIP, *spec.business_key, "revision")


@pytest.fixture
def pg() -> Iterator[Connection]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("未指定 55432 测试 PG")
    try:
        url = make_url(dsn)
    except ArgumentError:
        pytest.fail("测试 PG 地址格式无效", pytrace=False)
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg"}
        or (url.host, url.port, url.database) != ("127.0.0.1", 55432, "aia")
        or url.query
    ):
        pytest.skip("仅使用 127.0.0.1:55432/aia 测试 PG")

    engine = create_engine(
        url.set(drivername="postgresql+psycopg"),
        connect_args={"connect_timeout": 3},
        hide_parameters=True,
    )
    try:
        try:
            conn = engine.connect()
        except OperationalError:
            pytest.skip("无法连接 55432 测试 PG")
        with conn:
            tx = conn.begin()
            try:
                yield conn
            finally:
                tx.rollback()
    finally:
        engine.dispose()


def _upgrade(pg: Connection) -> None:
    revision = script_directory().get_revision(REVISION)
    assert revision is not None
    with Operations.context(MigrationContext.configure(pg)):
        revision.module.upgrade()


@pytest.fixture
def migrated(pg: Connection) -> Connection:
    _upgrade(pg)
    return pg


@pytest.fixture
def licence_id(migrated: Connection) -> UUID:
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


@pytest.fixture(params=VERSION_TABLES, ids=lambda spec: spec.name)
def spec(request: pytest.FixtureRequest) -> VersionTable:
    version_table: VersionTable = request.param
    return version_table


@pytest.fixture
def table(migrated: Connection, spec: VersionTable) -> Table:
    return Table(spec.name, MetaData(), autoload_with=migrated, schema=SCHEMA)


@pytest.fixture
def row(spec: VersionTable, licence_id: UUID) -> dict[str, object]:
    values: dict[str, object] = {
        "source": "mairui",
        "source_licence_id": licence_id,
        "code": "689901.SH",
        "revision": 1,
        "payload": {"fixture": True},
        "payload_hash": sha256(b'{"fixture":true}').hexdigest(),
        "batch_id": uuid4(),
        "receipt_id": uuid4(),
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


def _assert_sqlstate(error: DBAPIError, expected: str) -> PgError:
    assert isinstance(error.orig, PgError)
    assert error.orig.sqlstate == expected
    return error.orig


@pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
def test_version_rows_are_append_only(
    migrated: Connection, table: Table, row: dict[str, object], operation: str
) -> None:
    migrated.execute(table.insert().values(row))
    statement = (
        table.update().values(payload=row["payload"]) if operation == "UPDATE" else table.delete()
    )
    with pytest.raises(DBAPIError, match="append-only") as rejected, migrated.begin_nested():
        migrated.execute(statement)
    _assert_sqlstate(rejected.value, "55000")
    assert migrated.execute(select(table.c.revision)).scalars().all() == [1]


@pytest.mark.parametrize("column", [*TIME_COLUMNS, "available", *OWNERSHIP])
def test_missing_required_evidence_is_rejected(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object], column: str
) -> None:
    column = spec.available if column == "available" else column
    del row[column]
    with pytest.raises(DBAPIError) as rejected, migrated.begin_nested():
        migrated.execute(table.insert().values(row))
    error = _assert_sqlstate(rejected.value, "23502")
    assert error.diag.column_name == column


@pytest.mark.parametrize("column", TIME_COLUMNS)
def test_out_of_order_time_is_rejected(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object], column: str
) -> None:
    row[column] = AT + dt.timedelta(minutes=5)
    with pytest.raises(DBAPIError) as rejected, migrated.begin_nested():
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
    with pytest.raises(DBAPIError) as rejected, migrated.begin_nested():
        migrated.execute(table.insert().values(row))
    _assert_sqlstate(rejected.value, sqlstate)


def test_business_key_and_revision_are_unique(
    migrated: Connection, spec: VersionTable, table: Table, row: dict[str, object]
) -> None:
    migrated.execute(table.insert().values(row))
    if spec is FINANCIAL:
        row.update(id=uuid4(), code="689902.SH")
    with pytest.raises(DBAPIError) as rejected, migrated.begin_nested():
        migrated.execute(table.insert().values(row))
    _assert_sqlstate(rejected.value, "23505")


def test_schema_declares_time_types_defaults_licence_fk_and_read_index(
    migrated: Connection, spec: VersionTable, table: Table
) -> None:
    inspector = inspect(migrated)
    assert tuple(table.primary_key.columns.keys()) == (*OWNERSHIP, *spec.business_key, "revision")
    declared = metadata.tables[table.fullname]
    assert table.columns.keys() == declared.columns.keys()
    for name in (*TIME_COLUMNS, spec.available, *OWNERSHIP):
        for column in (table.c[name], declared.c[name]):
            assert not column.nullable
            assert column.server_default is None
            assert column.default is None
            if name not in OWNERSHIP:
                assert isinstance(column.type, DateTime)
                assert column.type.timezone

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


def test_upgrade_downgrade_removes_tables_and_trigger_function(pg: Connection) -> None:
    for spec in VERSION_TABLES:
        assert not inspect(pg).has_table(spec.name, schema=SCHEMA)
    _upgrade(pg)
    function_oids = []
    for spec in VERSION_TABLES:
        assert inspect(pg).has_table(spec.name, schema=SCHEMA)
        function_oids.append(
            pg.execute(
                text("""
            SELECT tgfoid FROM pg_trigger WHERE tgrelid = to_regclass(:table) AND NOT tgisinternal
        """),
                {"table": f"{SCHEMA}.{spec.name}"},
            ).scalar_one()
        )

    revision = script_directory().get_revision(REVISION)
    assert revision is not None
    with Operations.context(MigrationContext.configure(pg)):
        revision.module.downgrade()
    for spec in VERSION_TABLES:
        assert not inspect(pg).has_table(spec.name, schema=SCHEMA)
    for oid in function_oids:
        assert (
            pg.execute(text("SELECT 1 FROM pg_proc WHERE oid = :oid"), {"oid": oid}).first() is None
        )
