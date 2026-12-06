"""0056 structure, ownership and evidence fixed points of the financial report versions.

Step 2 of the preserved candidate (ffa2adcb, 87 cases): the three reader tables as ported from
the reviewed ledger 0047 (#630 Grok, #670 ai.3). Disposable loopback PostgreSQL migrated by
Alembic; every row is a synthetic fixture: fictional users and licences, a fictional issuer, the
fictitious codes 999991.SH / 999992.SH and made-up amounts.
"""


from __future__ import annotations
import datetime as dt
import json
import os
import uuid
from collections.abc import Iterator
from hashlib import sha256
from ipaddress import ip_address
from typing import Any
import psycopg
import pytest
import sqlalchemy as sa
from alembic import command
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    financial_report_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
)
from app.db.tables.users import users
from psycopg import Error as PgError
from psycopg import sql
from sqlalchemy import Connection, Engine, MetaData, Table, create_engine, select, text
from sqlalchemy.engine import Dialect, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError
from sqlalchemy.pool import ConnectionPoolEntry, NullPool
from tests.backend.unit.test_minute_bars_today_pg import _migration_config


SCHEMA = "market"
DB_PREFIX = "test_fin_versions_"
AT = dt.datetime(2026, 11, 30, 8, tzinfo=dt.UTC)
MINUTE = dt.timedelta(minutes=1)
THIS_PERIOD, LAST_PERIOD = dt.date(2026, 9, 30), dt.date(2025, 9, 30)
ANNOUNCED = {THIS_PERIOD: dt.date(2026, 10, 27), LAST_PERIOD: dt.date(2025, 10, 28)}
BATCH = "market.reader_ingest_batches"
RECEIPT = "market.reader_ingest_receipts"
FINANCIAL = "market.financial_report_versions"
TABLES = {
    FINANCIAL: financial_report_versions,
    BATCH: reader_ingest_batches,
    RECEIPT: reader_ingest_receipts,
}
LEDGER_KEY = ("source", "source_licence_id", "batch_id", "dataset", "window_start", "window_end")
ROW_TRIGGERS = {
    BATCH: {("trg_reader_ingest_batches_immutable", 27, "reject_mutation")},
    RECEIPT: {
        ("trg_reader_ingest_receipts_committed", 19, "reject_mutation"),
        ("trg_reader_ingest_receipts_immutable", 11, "reject_mutation"),
    },
    FINANCIAL: {("trg_financial_report_versions_immutable", 27, "reject_mutation")},
}
Owner = tuple[uuid.UUID, uuid.UUID]


def _loopback_url() -> Any:
    configured = os.environ.get("AIA_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置")
    try:
        url = make_url(configured)
        address = ip_address("127.0.0.1" if (url.host or "").lower() == "localhost" else url.host or "")
    except (ArgumentError, ValueError):
        pytest.fail("AIA_TEST_DATABASE_URL 必须指定回环 PostgreSQL 地址", pytrace=False)
    if url.query or not address.is_loopback:
        pytest.fail("AIA_TEST_DATABASE_URL 必须是无查询参数的回环 PostgreSQL 地址", pytrace=False)
    return url.set(drivername="postgresql", database="postgres")


@pytest.fixture(scope="module")
def ledger() -> Iterator[Engine]:
    """One disposable database for the module; every test rolls its own transaction back."""
    name = DB_PREFIX + uuid.uuid4().hex
    admin_url = _loopback_url()
    engine = create_engine(
        admin_url.set(drivername="postgresql+psycopg", database=name), poolclass=NullPool
    )

    @sa.event.listens_for(engine, "do_connect")
    def guarded(
        dialect: Dialect, _record: ConnectionPoolEntry, args: list[Any], kwargs: dict[str, Any]
    ) -> Any:
        raw = dialect.connect(*args, **kwargs)
        try:
            with raw.cursor() as cursor:
                cursor.execute("SELECT current_database()")
                if cursor.fetchone() != (name,):
                    raise RuntimeError("拒绝在非本次创建的一次性库执行 SQL")
            raw.rollback()
        except BaseException:
            raw.close()
            raise
        return raw

    with psycopg.connect(
        admin_url.render_as_string(hide_password=False), autocommit=True
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
        try:
            command.upgrade(_migration_config(engine), "head")
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def conn(ledger: Engine) -> Iterator[Connection]:
    with ledger.connect() as connection:
        yield connection


def _short(name: str) -> str:
    return name.split(".", 1)[1]


def _owner(conn: Connection) -> Owner:
    """A fictional approved user with one active licence."""
    uid, lid = uuid.uuid4(), uuid.uuid4()
    conn.execute(users.insert().values(
        id=uid, username=f"finv_{uid.hex[:16]}", role="user", status="approved",
        password_hash="unused",
    ))
    conn.execute(user_data_licences.insert().values(
        id=lid, user_id=uid, status="active", tier="free",
        seal_key_version=1, ciphertext=b"", licence_hmac=lid.bytes,
    ))
    return uid, lid


def _batch(lid: uuid.UUID, registered_at: dt.datetime = AT) -> dict[str, Any]:
    return {
        "source": "mairui", "source_licence_id": lid, "batch_id": uuid.uuid4(),
        "dataset": "financial_report", "window_start": registered_at.date(),
        "window_end": registered_at.date(), "registered_at": registered_at,
    }


def _receipt(
    batch: dict[str, Any],
    subject: str = "synthetic-subject",
    *,
    requested_at: dt.datetime = AT,
    committed_at: dt.datetime | None = AT + MINUTE,
) -> dict[str, Any]:
    """A receipt of ``batch``; ``committed_at=None`` leaves it open (nothing received yet)."""
    received = None if committed_at is None else requested_at + MINUTE
    return {
        **{key: batch[key] for key in LEDGER_KEY},
        "receipt_id": uuid.uuid4(), "endpoint_template": "/fixture/{subject}", "subject": subject,
        "requested_at": requested_at, "received_at": received,
        "raw_hash": None if received is None else "aB" * 32, "committed_at": committed_at,
    }


def _register(
    conn: Connection, lid: uuid.UUID, subject: str = "synthetic-subject", **receipt: Any
) -> dict[str, Any]:
    batch = _batch(lid)
    values = _receipt(batch, subject, **receipt)
    conn.execute(reader_ingest_batches.insert().values(batch))
    conn.execute(reader_ingest_receipts.insert().values(values))
    return values


def _version_row(receipt: dict[str, Any], **changes: Any) -> dict[str, Any]:
    payload = {"gsmgsyzzdjlr": "100"}
    values: dict[str, Any] = {
        **{key: receipt[key] for key in ("source", "source_licence_id", "batch_id", "receipt_id")},
        "revision": 1, "payload": payload,
        "payload_hash": sha256(json.dumps(payload).encode()).hexdigest(),
        "first_seen_at": AT, "fetched_at": AT, "ingested_at": AT + MINUTE,
        "available_from": AT + 2 * MINUTE, "observation_key": "synthetic-observation",
        "id": uuid.uuid4(), "code": "999991.SH", "issuer_id": "fictional-issuer",
        "security_class": "fixture-class", "report_type": "income", "report_period": "q3",
        "period_end": THIS_PERIOD, "announce_date": ANNOUNCED[THIS_PERIOD],
        "is_restated": False, "supersedes_id": None, "source_published_at": None,
        "currency": "CNY", "amount_unit": "yuan", "accounting_basis_id": None,
        "consolidation_scope_basis": None, "restatement_chain_id": None,
    }
    values.update(changes)
    return values


def _state(error: DBAPIError, sqlstate: str, constraint: str | None = None) -> None:
    assert isinstance(error.orig, PgError) and error.orig.sqlstate == sqlstate
    if constraint is not None:
        assert error.orig.diag.constraint_name == constraint


def _mutation(table: Table, operation: str) -> sa.Executable:
    if operation == "UPDATE":
        rewrite = {
            reader_ingest_batches: {"registered_at": AT + MINUTE},
            reader_ingest_receipts: {"committed_at": None},
            financial_report_versions: {"payload": {"rewritten": True}},
        }
        return table.update().values(rewrite[table])
    if operation == "DELETE":
        return table.delete()
    return text(f"TRUNCATE TABLE {table.fullname} CASCADE")


def _refused(error: DBAPIError, table: Table, operation: str) -> None:
    assert f"{SCHEMA}.{table.name} 只追加/不可变：禁止 {operation}" in str(error)
    _state(error, "23001")


@pytest.mark.parametrize("name", list(TABLES))
def test_structure_matches_metadata(conn: Connection, name: str) -> None:
    reflected = Table(_short(name), MetaData(), autoload_with=conn, schema=SCHEMA)
    declared = TABLES[name]
    inspector = sa.inspect(conn)
    assert reflected.c.keys() == declared.c.keys()
    for actual, expected in zip(reflected.c, declared.c, strict=True):
        assert actual.type.compile(conn.dialect) == expected.type.compile(conn.dialect)
        assert actual.nullable == expected.nullable
        assert actual.server_default is expected.server_default is None
    assert tuple(reflected.primary_key.columns.keys()) == tuple(declared.primary_key.columns.keys())
    foreign_keys = inspector.get_foreign_keys(_short(name), schema=SCHEMA)
    for fk in foreign_keys:
        # Keys into the ledger are checked at commit so a receipt and its versions land together.
        deferred = fk["referred_table"] in {reader_ingest_batches.name, reader_ingest_receipts.name}
        options = fk["options"]
        assert bool(options.get("deferrable")) == deferred
        assert options.get("initially") == ("DEFERRED" if deferred else None)
        if fk["referred_schema"] == "app":
            assert options["ondelete"] == "RESTRICT"
        else:
            assert options.get("ondelete", "NO ACTION") == "NO ACTION"
    assert {
        (
            tuple(fk["constrained_columns"]), fk["referred_schema"], fk["referred_table"],
            tuple(fk["referred_columns"]), fk["options"].get("ondelete"),
            bool(fk["options"].get("deferrable")), fk["options"].get("initially"),
        )
        for fk in foreign_keys
    } == {
        (
            tuple(fk.columns.keys()), fk.referred_table.schema, fk.referred_table.name,
            tuple(element.column.name for element in fk.elements), fk.ondelete,
            bool(fk.deferrable), fk.initially,
        )
        for fk in declared.foreign_key_constraints
    }
    assert {
        (constraint["name"], tuple(constraint["column_names"]))
        for constraint in inspector.get_unique_constraints(_short(name), schema=SCHEMA)
    } == {
        (constraint.name, tuple(constraint.columns.keys()))
        for constraint in declared.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert {
        check["name"] for check in inspector.get_check_constraints(_short(name), schema=SCHEMA)
    } == {
        check.name for check in declared.constraints if isinstance(check, sa.CheckConstraint)
    }
    assert {
        index["name"]
        for index in inspector.get_indexes(_short(name), schema=SCHEMA)
        if not index.get("duplicates_constraint")
    } == {index.name for index in declared.indexes}


@pytest.mark.parametrize("name", list(TABLES))
def test_triggers_match_the_reviewed_design(conn: Connection, name: str) -> None:
    rows = conn.execute(text(
        "SELECT t.tgname, t.tgtype, t.tgenabled, p.proname FROM pg_trigger t "
        "JOIN pg_proc p ON p.oid = t.tgfoid "
        "WHERE t.tgrelid = to_regclass(:name) AND NOT t.tgisinternal ORDER BY 1"
    ), {"name": name}).all()
    assert [tuple(row) for row in rows] == sorted([
        ("trg_no_truncate", 34, "O", "reject_truncate"),
        *[(trigger, kind, "O", function) for trigger, kind, function in ROW_TRIGGERS[name]],
    ])


@pytest.mark.parametrize("name", [*TABLES, f"{FINANCIAL}_p202612", f"{RECEIPT}_default"])
def test_purge_row_owner_maps_reader_rows_to_the_licence_user(conn: Connection, name: str) -> None:
    owner, other = _owner(conn), _owner(conn)
    licence_owner = text(
        "SELECT app.purge_row_owner(:tbl, "
        "jsonb_build_object('source_licence_id', CAST(:lid AS uuid)))"
    )
    assert conn.scalar(licence_owner, {"tbl": name, "lid": owner[1]}) == owner[0]
    assert conn.scalar(licence_owner, {"tbl": name, "lid": other[1]}) == other[0]
    # An unknown licence owns nothing, so no purge can ever claim such a row.
    assert conn.scalar(licence_owner, {"tbl": name, "lid": uuid.uuid4()}) is None
    # Tables outside this segment keep the chain that 0027 left in place.
    assert conn.scalar(text(
        "SELECT app.purge_row_owner('app.trades', "
        "jsonb_build_object('user_id', CAST(:uid AS text)))"
    ), {"uid": str(owner[0])}) == owner[0]


@pytest.mark.parametrize("column", ["batch_id", "receipt_id", "source_licence_id"])
def test_version_needs_its_own_licence_batch_and_receipt(conn: Connection, column: str) -> None:
    receipt = _register(conn, _owner(conn)[1])
    row = _version_row(receipt)
    # Another owner's receipt, or a receipt id from another batch, cannot back this version.
    row[column] = _owner(conn)[1] if column == "source_licence_id" else uuid.uuid4()
    conn.execute(financial_report_versions.insert().values(row))
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _state(rejected.value, "23503", "fk_financial_report_versions_receipt")


@pytest.mark.filterwarnings("ignore:Column 'market.financial_report_versions.:sqlalchemy.exc.SAWarning")
@pytest.mark.parametrize(
    "column", [column.name for column in financial_report_versions.columns if not column.nullable]
)
def test_missing_required_columns_are_rejected(conn: Connection, column: str) -> None:
    row = _version_row(_register(conn, _owner(conn)[1]))
    del row[column]
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(financial_report_versions.insert().values(row))
    error = rejected.value.orig
    assert isinstance(error, PgError)
    assert error.sqlstate == "23502" and error.diag.column_name == column


@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("first_seen_at", "time_order"),
        ("fetched_at", "time_order"),
        ("ingested_at", "time_order"),
        ("source_published_at", "source_published_at"),
    ],
)
def test_evidence_time_order_is_enforced(conn: Connection, column: str, constraint: str) -> None:
    receipt = _register(conn, _owner(conn)[1])
    conn.execute(financial_report_versions.insert().values(_version_row(receipt)))
    # Nothing is seen, fetched or ingested after the moment the version becomes readable, and
    # the source has not published it after that moment either.
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(financial_report_versions.insert().values(
            _version_row(receipt, revision=2, **{column: AT + 5 * MINUTE})
        ))
    _state(rejected.value, "23514", f"ck_financial_report_versions_{constraint}")


def test_cutoff_visibility_follows_the_stored_available_from(conn: Connection) -> None:
    # Announced 10-27, requested and received 10-29, receipt committed and version readable from
    # 10-30 00:20 UTC. A cutoff one second earlier does not see the row; stored times decide.
    lid = _owner(conn)[1]
    requested = dt.datetime(2026, 10, 29, 2, tzinfo=dt.UTC)
    available = dt.datetime(2026, 10, 30, 0, 20, tzinfo=dt.UTC)
    receipt = _register(conn, lid, requested_at=requested, committed_at=available - MINUTE)
    conn.execute(financial_report_versions.insert().values(_version_row(
        receipt, first_seen_at=requested + MINUTE, fetched_at=requested + MINUTE,
        ingested_at=available - 2 * MINUTE, available_from=available,
        source_published_at=dt.datetime(2026, 10, 27, 8, tzinfo=dt.UTC),
    )))

    def visible(as_of: dt.datetime) -> list[int]:
        return list(conn.scalars(
            select(financial_report_versions.c.revision)
            .where(financial_report_versions.c.source_licence_id == lid)
            .where(financial_report_versions.c.available_from <= as_of)
        ))

    assert visible(available - dt.timedelta(seconds=1)) == []
    assert visible(available) == [1]


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("source", "tdx_local", "source"),
        ("revision", 0, "revision_positive"),
        ("revision", -1, "revision_positive"),
        ("payload_hash", "zz" * 32, "payload_hash"),
        ("report_type", "guess", "report_type"),
        ("report_period", "q4", "report_period"),
        ("announce_date", THIS_PERIOD, "announce_date"),
        ("payload", [1], "payload_object"),
        ("is_restated", True, "restatement_supersedes"),
        ("issuer_id", "", "issuer_id_nonempty"),
        ("security_class", "", "security_class_nonempty"),
    ],
)
def test_invalid_values_are_rejected(
    conn: Connection, column: str, value: Any, constraint: str,
) -> None:
    row = _version_row(_register(conn, _owner(conn)[1]))
    row[column] = value
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(financial_report_versions.insert().values(row))
    _state(rejected.value, "23514", f"ck_financial_report_versions_{constraint}")


def test_licence_must_exist_and_cannot_be_removed_while_rows_exist(conn: Connection) -> None:
    with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
        conn.execute(reader_ingest_batches.insert().values(_batch(uuid.uuid4())))
    _state(rejected.value, "23503", "fk_reader_ingest_batches_licence")
    # The purge deletes reader rows before licence rows; the RESTRICT key enforces that order.
    lid = _owner(conn)[1]
    _register(conn, lid)
    with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
        conn.execute(user_data_licences.delete().where(user_data_licences.c.id == lid))
    _state(rejected.value, "23503")


def test_business_key_revision_and_id_are_unique(conn: Connection) -> None:
    receipt = _register(conn, _owner(conn)[1])
    row = _version_row(receipt)
    conn.execute(financial_report_versions.insert().values(row))
    for duplicate in (
        {**row, "id": uuid.uuid4()},
        _version_row(receipt, period_end=LAST_PERIOD, announce_date=ANNOUNCED[LAST_PERIOD], id=row["id"]),
    ):
        with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
            conn.execute(financial_report_versions.insert().values(duplicate))
        _state(rejected.value, "23505")


def test_primary_key_read_index_and_licence_fk(conn: Connection) -> None:
    table = financial_report_versions
    assert tuple(table.primary_key.columns.keys()) == (
        "source", "source_licence_id", "issuer_id", "security_class", "report_type",
        "period_end", "revision",
    )
    inspector = sa.inspect(conn)
    licence_fk = next(
        fk for fk in inspector.get_foreign_keys(table.name, schema=SCHEMA)
        if fk["constrained_columns"] == ["source_licence_id"]
    )
    assert (licence_fk["referred_schema"], licence_fk["referred_table"]) == (
        "app", "user_data_licences",
    )
    assert licence_fk["referred_columns"] == ["id"] and licence_fk["options"]["ondelete"] == "RESTRICT"
    read_index = next(
        index for index in inspector.get_indexes(table.name, schema=SCHEMA)
        if index["name"] == "ix_financial_report_versions_read"
    )
    assert read_index["column_names"][:5] == [
        "source", "source_licence_id", "code", "report_type", "period_end",
    ]
    sorting = read_index["column_sorting"]
    assert all("desc" in sorting[column] for column in ("period_end", "available_from", "revision"))


def test_restatement_stays_within_one_owner_and_business_key(conn: Connection) -> None:
    mine, theirs = _owner(conn), _owner(conn)
    receipt, foreign = _register(conn, mine[1]), _register(conn, theirs[1])
    first = _version_row(receipt)
    last_year = _version_row(receipt, period_end=LAST_PERIOD, announce_date=ANNOUNCED[LAST_PERIOD])
    their_version = _version_row(
        foreign, period_end=LAST_PERIOD, announce_date=ANNOUNCED[LAST_PERIOD]
    )
    conn.execute(financial_report_versions.insert().values([
        first,
        # A restatement points at the previous revision of the same key under the same licence.
        _version_row(receipt, revision=2, is_restated=True, supersedes_id=first["id"]),
        last_year,
        their_version,
    ]))
    for predecessor in (their_version["id"], last_year["id"]):
        with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
            conn.execute(financial_report_versions.insert().values(
                _version_row(receipt, revision=3, is_restated=True, supersedes_id=predecessor)
            ))
        _state(rejected.value, "23503", "fk_financial_report_versions_supersedes")


@pytest.mark.parametrize(
    ("column", "value", "sqlstate", "constraint"),
    [
        ("source", "tdx_local", "23514", "source"),
        ("source_licence_id", uuid.uuid4(), "23503", "licence"),
        ("dataset", "factor", "23514", "dataset"),
        ("window_end", AT.date() - dt.timedelta(days=1), "23514", "window_order"),
    ],
)
def test_batch_rejects_invalid_registration(
    conn: Connection, column: str, value: Any, sqlstate: str, constraint: str,
) -> None:
    row = _batch(_owner(conn)[1])
    row[column] = value
    prefix = "fk" if sqlstate == "23503" else "ck"
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(reader_ingest_batches.insert().values(row))
    _state(rejected.value, sqlstate, f"{prefix}_reader_ingest_batches_{constraint}")


@pytest.mark.parametrize(
    ("column", "value", "sqlstate", "constraint"),
    [
        ("batch_id", uuid.uuid4(), "23503", "batch"),
        ("received_at", AT - dt.timedelta(seconds=1), "23514", "received_at"),
        ("raw_hash", "a" * 63, "23514", "raw_hash"),
        ("raw_hash", "g" * 64, "23514", "raw_hash"),
        ("committed_at", AT, "23514", "committed_at"),
    ],
)
def test_receipt_rejects_invalid_evidence(
    conn: Connection, column: str, value: Any, sqlstate: str, constraint: str,
) -> None:
    batch = _batch(_owner(conn)[1])
    conn.execute(reader_ingest_batches.insert().values(batch))
    row = _receipt(batch, committed_at=None)
    row[column] = value
    prefix = "fk" if sqlstate == "23503" else "ck"
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(reader_ingest_receipts.insert().values(row))
        if sqlstate == "23503":
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    _state(rejected.value, sqlstate, f"{prefix}_reader_ingest_receipts_{constraint}")


def test_receipt_request_and_owner_receipt_are_unique(conn: Connection) -> None:
    lid = _owner(conn)[1]
    first = _register(conn, lid)
    second_batch = _batch(lid)
    conn.execute(reader_ingest_batches.insert().values(second_batch))
    # One request is recorded once, whatever the batch; a receipt id belongs to one owner once.
    replay = _receipt(second_batch)
    reused_id = {**_receipt(second_batch, "another-subject"), "receipt_id": first["receipt_id"]}
    for duplicate, constraint in (
        (replay, "uq_reader_ingest_receipts_request"),
        (reused_id, "uq_reader_ingest_receipts_owner_receipt"),
    ):
        with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
            conn.execute(reader_ingest_receipts.insert().values(duplicate))
        _state(rejected.value, "23505", constraint)


@pytest.mark.parametrize("name", [FINANCIAL, BATCH])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_versions_and_batches_are_append_only(conn: Connection, name: str, operation: str) -> None:
    table = TABLES[name]
    if name == FINANCIAL:
        conn.execute(table.insert().values(_version_row(_register(conn, _owner(conn)[1]))))
    else:
        conn.execute(table.insert().values(_batch(_owner(conn)[1])))
    if operation == "TRUNCATE":
        conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    with pytest.raises(DBAPIError) as rejected:
        conn.execute(_mutation(table, operation))
    _refused(rejected.value, table, operation)


def test_receipt_is_writable_until_committed(conn: Connection) -> None:
    batch = _batch(_owner(conn)[1])
    conn.execute(reader_ingest_batches.insert().values(batch))
    table = reader_ingest_receipts
    conn.execute(table.insert().values(_receipt(batch, committed_at=None)))
    conn.execute(table.update().values(received_at=AT + MINUTE, raw_hash="aB" * 32))
    conn.execute(table.update().values(committed_at=AT + 2 * MINUTE))
    assert conn.scalar(select(table.c.committed_at)) == AT + 2 * MINUTE
    for operation in ("UPDATE", "DELETE", "TRUNCATE"):
        if operation == "TRUNCATE":
            conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
            conn.execute(_mutation(table, operation))
        _refused(rejected.value, table, operation)
