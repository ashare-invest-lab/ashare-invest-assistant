"""0056 key protections: the non-empty downgrade guard, append-only rows and the owner-scoped
purge policy of the delete-user-data CLI.

Disposable loopback PostgreSQL migrated by Alembic; every row is a synthetic fixture: fictional
users and licences, a fictional issuer, the fictitious code 999991.SH and made-up amounts. The
structure, constraint, concurrency and purge-detail fixed points of the reviewed reader ledger
(#630 / #670) follow in their own steps and import the helpers defined here.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.runtime.migration import MigrationStep
from app.cli import delete_user_data as cli
from app.db.migration_check import MigrationLineageError, require_safe_downgrade, script_directory
from app.db.tables.licences import user_data_licences
from app.db.tables.market import (
    financial_report_versions,
    reader_ingest_batches,
    reader_ingest_receipts,
)
from app.db.tables.users import users
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.backend.unit.test_minute_bars_today_pg import (
    _migration_config,
    isolated_pg,  # noqa: F401
)

REVISION, PARENT = "0056", "0055"
BATCH, RECEIPT, FINANCIAL = (
    f"market.{name}"
    for name in ("reader_ingest_batches", "reader_ingest_receipts", "financial_report_versions")
)
TABLES = {
    FINANCIAL: financial_report_versions,
    BATCH: reader_ingest_batches,
    RECEIPT: reader_ingest_receipts,
}
MAINT, SERVICE_ROLES = "aia_maint", ("aia_api", "aia_ingest")
AT = dt.datetime(2026, 11, 30, 8, tzinfo=dt.UTC)
MINUTE = dt.timedelta(minutes=1)
ROOT = Path(__file__).resolve().parents[3]


def _grants_block(tag: str) -> str:
    script = (ROOT / "deploy/db/roles/grants.sql").read_text(encoding="utf-8")
    start = script.index(f"DO ${tag}$")
    closing = f"\n${tag}$;"
    end = script.index(closing, start)
    return script[start : end + len(closing)]


@pytest.fixture
def purge_db(
    isolated_pg: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> Iterator[Engine]:
    """Service roles plus the production ACL blocks in their own order.

    $grants$ gives the service roles their DML, $purges$ takes the purge queue away from them and
    the other three are the purge CLI's own grants. Roles that already exist stay as they are.
    """
    monkeypatch.setenv("AIA_IMPORTS_DIR", str(tmp_path))
    with isolated_pg.begin() as conn:
        existing = set(conn.scalars(text("SELECT rolname FROM pg_roles")))
        for role in (*SERVICE_ROLES, MAINT):
            if role not in existing:
                conn.exec_driver_sql(
                    f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOREPLICATION NOBYPASSRLS NOINHERIT"
                )
        for tag in ("grants", "purges", "maint", "o33", "o60_gate_funcs"):
            conn.exec_driver_sql(_grants_block(tag), execution_options={"no_parameters": True})
    yield isolated_pg


def _revision(conn: Connection) -> str:
    return str(conn.scalar(text("SELECT version_num FROM public.alembic_version")))


def _step_0056() -> MigrationStep:
    script = script_directory()
    revision = script.get_revision(REVISION)
    assert revision is not None
    return MigrationStep.downgrade_from_script(script.revision_map, revision)


def _owner(conn: Connection) -> tuple[uuid.UUID, uuid.UUID]:
    """A fictional approved user and its active licence."""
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


def _register(conn: Connection, lid: uuid.UUID) -> dict[str, Any]:
    """One batch and its committed receipt of a financial report under ``lid``."""
    ledger = {
        "source": "mairui", "source_licence_id": lid, "batch_id": uuid.uuid4(),
        "dataset": "financial_report", "window_start": AT.date(), "window_end": AT.date(),
    }
    receipt = {
        **ledger, "receipt_id": uuid.uuid4(), "endpoint_template": "/fixture/{subject}",
        "subject": "synthetic-subject", "requested_at": AT, "received_at": AT,
        "raw_hash": "aB" * 32, "committed_at": AT + MINUTE,
    }
    conn.execute(reader_ingest_batches.insert().values({**ledger, "registered_at": AT}))
    conn.execute(reader_ingest_receipts.insert().values(receipt))
    return receipt


def _version(receipt: dict[str, Any]) -> dict[str, Any]:
    """One income version of the fictitious code, backed by ``receipt``."""
    payload = {"gsmgsyzzdjlr": "100"}
    return {
        **{key: receipt[key] for key in ("source", "source_licence_id", "batch_id", "receipt_id")},
        "revision": 1, "payload": payload,
        "payload_hash": sha256(str(payload).encode()).hexdigest(),
        "first_seen_at": AT, "fetched_at": AT, "ingested_at": AT + MINUTE,
        "available_from": AT + 2 * MINUTE, "observation_key": "synthetic-observation",
        "id": uuid.uuid4(), "code": "999991.SH", "issuer_id": "fictional-issuer",
        "security_class": "fixture-class", "report_type": "income", "report_period": "q3",
        "period_end": dt.date(2026, 9, 30), "announce_date": dt.date(2026, 10, 27),
        "is_restated": False, "supersedes_id": None, "source_published_at": None,
        "currency": "CNY", "amount_unit": "yuan",
    }


def _counts(conn: Connection, lid: uuid.UUID) -> dict[str, int]:
    return {
        name: conn.scalar(
            text(f"SELECT count(*) FROM {name} WHERE source_licence_id = :lid"), {"lid": lid}
        )
        for name in TABLES
    }


def _refused(error: DBAPIError, operation: str) -> None:
    assert f"只追加/不可变：禁止 {operation}" in str(error)
    assert error.orig.sqlstate == "23001"


# ---------------------------------------------------------------- downgrade guard


def test_downgrade_with_rows_is_refused_and_keeps_them(isolated_pg: Engine) -> None:
    cfg = _migration_config(isolated_pg)
    with isolated_pg.begin() as conn:
        head = _revision(conn)
        owner = _owner(conn)
        conn.execute(financial_report_versions.insert().values(_version(_register(conn, owner[1]))))
        before = _counts(conn, owner[1])
    assert sorted(before.values()) == [1, 1, 1]
    for target in (PARENT, "0054"):
        with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0056.*retained"):
            command.downgrade(cfg, target)
    with isolated_pg.connect() as conn:
        assert _revision(conn) == head
        assert _counts(conn, owner[1]) == before


def test_guard_fails_closed_without_transaction_lock_or_offline(
    isolated_pg: Engine,
) -> None:
    step = [_step_0056()]
    # An existing transaction is required; none is opened implicitly.
    with isolated_pg.connect() as conn:
        assert not conn.in_transaction()
        with pytest.raises(MigrationLineageError) as refused:
            require_safe_downgrade(conn, step)
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0056: migration transaction required"
        assert not conn.in_transaction()
    # A lock that cannot be taken in time fails closed without leaking SQL details.
    with isolated_pg.begin() as holder, isolated_pg.connect() as migration:
        holder.execute(text("SELECT 1 FROM market.reader_ingest_receipts LIMIT 1"))
        with pytest.raises(MigrationLineageError) as refused, migration.begin():
            migration.execute(text("SET LOCAL lock_timeout = '100ms'"))
            require_safe_downgrade(migration, step)
        assert str(refused.value) == "UNSAFE_DOWNGRADE_0056: financial report versions check failed"
        assert refused.value.__cause__ is None and refused.value.__suppress_context__
    # Offline SQL refuses before emitting any LOCK, DROP or ALTER.
    cfg = _migration_config(isolated_pg)
    cfg.output_buffer = StringIO()
    with pytest.raises(MigrationLineageError, match="UNSAFE_DOWNGRADE_0056: offline SQL"):
        command.downgrade(cfg, "0056:0055", sql=True)
    assert not any(ddl in str(cfg.output_buffer.getvalue()) for ddl in ("LOCK", "DROP", "ALTER"))


# ---------------------------------------------------------------- append-only rows


def test_rows_cannot_be_rewritten_deleted_or_truncated(isolated_pg: Engine) -> None:
    with isolated_pg.connect() as conn:
        lid = _owner(conn)[1]
        conn.execute(financial_report_versions.insert().values(_version(_register(conn, lid))))
        for operation, statement in (
            ("UPDATE", financial_report_versions.update().values(payload={"rewritten": True})),
            ("DELETE", financial_report_versions.delete()),
            ("UPDATE", reader_ingest_batches.update().values(registered_at=AT + MINUTE)),
            ("DELETE", reader_ingest_batches.delete()),
            ("UPDATE", reader_ingest_receipts.update().values(committed_at=None)),
            ("DELETE", reader_ingest_receipts.delete()),
            ("TRUNCATE", text("TRUNCATE market.reader_ingest_batches CASCADE")),
        ):
            if operation == "TRUNCATE":
                # PostgreSQL refuses TRUNCATE outright while deferred trigger events are pending.
                conn.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            with pytest.raises(DBAPIError) as refused, conn.begin_nested():
                conn.execute(statement)
            _refused(refused.value, operation)


# ---------------------------------------------------------- purge policy of the CLI


def test_purge_removes_only_the_purging_owners_rows(purge_db: Engine) -> None:
    with purge_db.begin() as conn:
        target, bystander = _owner(conn), _owner(conn)
        for owner in (target, bystander):
            receipt = _register(conn, owner[1])
            conn.execute(financial_report_versions.insert().values(_version(receipt)))
        kept = _counts(conn, bystander[1])
    assert sorted(kept.values()) == [1, 1, 1]
    with purge_db.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {MAINT}")
        plan = cli.build_plan(conn, target[0])
        # The CLI refuses to execute while an unregistered trigger sits on a table it must touch.
        assert plan.unknown_triggers == [] and plan.blockers == []
        cli.run_purge(conn, plan)
    with purge_db.connect() as conn:
        assert set(_counts(conn, target[1]).values()) == {0}
        assert _counts(conn, bystander[1]) == kept
        assert conn.scalar(users.select().where(users.c.id == target[0])) is None
        assert conn.scalar(users.select().where(users.c.id == bystander[0])) == bystander[0]
