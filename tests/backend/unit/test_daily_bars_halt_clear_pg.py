"""Halt-clear permissions and fictional replay in a disposable PostgreSQL database."""

from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.cli import daily_bars_halt_clear as cli_module
from app.cli.daily_bars_halt_clear import main as halt_clear
from app.db.tables.daily_bars import (
    halt_clear_audit,
    halt_clear_freeze,
    halt_relatch_audit,
    outbox,
)
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from app.ingest.daily_bars import KIND
from app.ingest.daily_bars_consumer import ITEMS, RESUME_PENDING
from psycopg import sql
from sqlalchemy import Engine, create_engine, event, insert, select, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError

from tests.backend.milestone.tt21_head import expected_main_head

ROOT = Path(__file__).resolve().parents[3]
SIGNATURE = "ops.daily_bars_halt_clear(text,uuid,integer)"
UNFREEZE_SIGNATURE = "ops.daily_bars_halt_clear_unfreeze(text,uuid)"
RELATCH_SIGNATURE = "ops.daily_bars_halt_relatch(text,uuid,text)"
CALL = text("SELECT ops.daily_bars_halt_clear(:approval, :id, :expected_frozen)")
UNFREEZE = text("SELECT ops.daily_bars_halt_clear_unfreeze(:approval, :id)")
RELATCH = text("SELECT ops.daily_bars_halt_relatch(:approval, :id, :reason)")
STEP = "daily_bars.halt_clear"
AUDIT = "app.daily_bars_halt_clear_audit"
FREEZE = "app.daily_bars_halt_clear_freeze"
RELATCH_AUDIT = "app.daily_bars_halt_relatch_audit"
FROZEN = "daily_bars_halt_clear_frozen"
APPROVAL = "fictional-halt-clear-card"
DAY = dt.date(2026, 11, 18)
STAMP = dt.datetime(2026, 11, 18, 11, tzinfo=dt.UTC)
LOGIN_ROLES = ("aia_api", "aia_ingest", "aia_maint")
OWNER_ROLE = "aia_halt_clear_owner"
ROLE_PATTERN = re.compile(r"\baia_(api|ingest|maint|halt_clear_owner)\b")


@dataclass(frozen=True)
class HaltClearDB:
    engine: Engine
    roles: dict[str, str]
    migrate: Callable[[str], None]
    apply_grants: Callable[[], None]


@contextmanager
def _halt_clear_database() -> Iterator[HaltClearDB]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL", "").strip()
    if not preset:
        pytest.fail("未设置 AIA_TEST_DATABASE_URL，须使用隔离 PG", pytrace=False)
    try:
        url = make_url(preset)
        if url.get_backend_name() not in {"postgresql", "postgres"}:
            raise ValueError("PostgreSQL required")
        if url.port == 55432:
            pytest.fail("HALTCLR 夹具须指向独立实例，禁止使用共享 PG 55432", pytrace=False)
        # Use the explicitly provided DSN without probing a user's password file.
        url = url.update_query_dict({
            "connect_timeout": "3", "passfile": f"/tmp/haltclr-unused-{uuid.uuid4().hex}",
        })
        admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
        psycopg.conninfo.conninfo_to_dict(admin_url)
    except (ArgumentError, ValueError, psycopg.ProgrammingError):
        pytest.fail("AIA_TEST_DATABASE_URL 不是有效的 PostgreSQL DSN", pytrace=False)
    try:
        admin = psycopg.connect(admin_url, autocommit=True)
    except psycopg.Error:
        pytest.fail("无法连接 AIA_TEST_DATABASE_URL 指定的隔离 PG", pytrace=False)

    run_id = uuid.uuid4().hex
    db_name = "halt_clear_test_" + run_id
    database = sql.Identifier(db_name)
    ci = os.environ.get("GITHUB_ACTIONS") == "true"
    # CI uses the real role names on the isolated job-level PG. Local runs use unique names
    # on a dedicated instance (never the shared 55432 cluster).
    roles = {role: role if ci else f"{role}_{run_id}" for role in (*LOGIN_ROLES, OWNER_ROLE)}
    created_roles: list[str] = []

    def substitute_roles(statement: str) -> str:
        return ROLE_PATTERN.sub(lambda match: roles[match.group()], statement)

    def migration_sql(
        conn: Connection,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> tuple[str, object]:
        if conn.engine.url.database == db_name:
            statement = substitute_roles(statement)
        return statement, parameters

    with admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            if not ci:
                # 0046 creates this owner itself. Reserve only an unused temporary name.
                owner = roles[OWNER_ROLE]
                if admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (owner,)).fetchone():
                    pytest.fail("隔离 PG 的临时清闩属主重名", pytrace=False)
                created_roles.append(owner)
            for key in LOGIN_ROLES:
                role = roles[key]
                existing = admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if existing.fetchone() is None:
                    admin.execute(
                        sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOINHERIT").format(
                            sql.Identifier(role)
                        )
                    )
                    created_roles.append(role)
            test_url = url.difference_update_query(["dbname"]).set(database=db_name)
            engine = create_engine(test_url.set(drivername="postgresql+psycopg"))

            def migrate(revision: str) -> None:
                if not ci:
                    event.listen(Engine, "before_cursor_execute", migration_sql, retval=True)
                try:
                    with pytest.MonkeyPatch.context() as env:
                        env.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
                        action = command.downgrade if revision in {"0043", "base"} else command.upgrade
                        action(Config(str(ROOT / "src/backend/alembic.ini")), revision)
                finally:
                    if not ci:
                        event.remove(Engine, "before_cursor_execute", migration_sql)

            def apply_grants() -> None:
                grants = (ROOT / "deploy/db/roles/grants.sql").read_text(encoding="utf-8")
                try:
                    grant_conn = psycopg.connect(
                        test_url.set(drivername="postgresql").render_as_string(hide_password=False)
                    )
                except psycopg.Error:
                    pytest.fail("无法连接为清闩夹具创建的一次性 PG 库", pytrace=False)
                with grant_conn as conn:
                    # Run the database ACLs after the cluster-level role setup section.
                    conn.execute(
                        substitute_roles(grants[grants.index("DO $grants$") :]), prepare=False
                    )
                    conn.execute("GRANT USAGE ON SCHEMA app, ops TO pg_read_all_stats")

            try:
                migrate("head")
                apply_grants()
                yield HaltClearDB(engine, roles, migrate, apply_grants)
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(database))
            for role in created_roles:
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


@pytest.fixture(scope="module")
def halt_clear_db() -> Iterator[HaltClearDB]:
    with _halt_clear_database() as db:
        yield db


@pytest.fixture
def roundtrip_db() -> Iterator[HaltClearDB]:
    with _halt_clear_database() as db:
        yield db


@contextmanager
def _maint_engine(db: HaltClearDB) -> Iterator[Engine]:
    engine = create_engine(db.engine.url)

    @event.listens_for(engine, "connect")
    def authorize(conn: psycopg.Connection[Any], _record: object) -> None:
        # SET ROLE would leave session_user set to the fixture administrator.
        with conn.transaction():
            conn.execute(
                sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(db.roles["aia_maint"]))
            )

    try:
        yield engine
    finally:
        engine.dispose()


def _seed_user(conn: Connection) -> uuid.UUID:
    return conn.execute(
        insert(users)
        .values(
            username=f"fictional_halt_{uuid.uuid4().hex[:16]}",
            password_hash="unusable",
            role="user",
            status="approved",
        )
        .returning(users.c.id)
    ).scalar_one()


def _seed_intent(
    conn: Connection,
    owner: uuid.UUID,
    seq: int,
    *,
    status: str = "pending",
    error: str | None = None,
    hard_marker: bool = False,
    batch_kind: str = "backfill",
    created_at: dt.datetime = STAMP,
    attempted_at: dt.datetime | None = None,
    finished_at: dt.datetime | None = None,
) -> uuid.UUID:
    item = uuid.uuid4()
    run = conn.scalar(
        insert(pipeline_runs)
        .values(
            kind="daily_batch",
            run_date=DAY,
            status="failed" if status in ("failed", "halted") else "ok",
            stats={
                "recovery_hard_halt": hard_marker,
                "codes_filter": [f"99999{seq % 5 + 1}.SH"],
            },
        )
        .returning(pipeline_runs.c.id)
    )
    conn.execute(
        insert(outbox).values(
            id=item,
            pipeline_run_id=run,
            idempotency_key=f"fictional-halt-{item}",
            kind=KIND,
            trade_date=DAY,
            user_id=owner,
            batch_kind=batch_kind,
            batch_seq=seq,
            source_licence_id=uuid.uuid4(),
            receipt_id=uuid.uuid4(),
            receipt_digest="fictional-digest",
            status=status,
            error_code=error,
            created_at=created_at,
            attempted_at=attempted_at,
            finished_at=finished_at,
        )
    )
    return item


def _seed(conn: Connection) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    owner = _seed_user(conn)
    return (
        _seed_intent(conn, owner, 0, status="failed", error="fictional_recovery_halt",
                     hard_marker=True, attempted_at=STAMP, finished_at=STAMP),
        _seed_intent(conn, owner, 1, status="halted", error="fictional_stop",
                     attempted_at=STAMP, finished_at=STAMP),
        _seed_intent(conn, owner, 2, status="failed", attempted_at=STAMP, finished_at=STAMP),
    )


def _facts(conn: Connection) -> tuple[dict, list]:
    rows = {r.id: dict(r) for r in conn.execute(select(outbox)).mappings()}
    runs = conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.id)).all()
    return rows, runs


def test_halt_clear_one_row_and_idempotent(
    halt_clear_db: HaltClearDB, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = halt_clear_db.engine
    role = halt_clear_db.roles["aia_maint"]
    with db.begin() as conn:
        target, other_hard, soft = _seed(conn)
        # Both shapes could previously spoof an already_cleared result.
        for key in ({"id": str(target)}, {"ids": [str(target)]}):
            conn.execute(
                insert(pipeline_runs).values(
                    kind="daily_batch",
                    run_date=DAY,
                    step=STEP,
                    status="ok",
                    stats={"approval_id": APPROVAL, **key},
                )
            )
        started = conn.scalar(text("SELECT pg_catalog.clock_timestamp()"))
        before, original_runs = _facts(conn)
    with _maint_engine(halt_clear_db) as maint:
        def cli(*args: str) -> int:
            return halt_clear(list(args), engine=maint, stop=tmp_path / "STOP", halt=tmp_path / "HALT")

        approval = ("--approval", APPROVAL)
        apply = (*approval, "--apply", "--expect-frozen", "0", "--id", str(target))
        assert cli(*approval) == 0
        assert {row.split()[0] for row in capsys.readouterr().out.splitlines()} == {
            str(target),
            str(other_hard),
        }
        assert cli(*approval, "--apply") == 6
        assert cli(*apply, "--id", str(target)) == 6
        assert cli(*apply, "--scope", "routine") == 6
        assert cli(*approval, "--apply", "--expect-frozen", "0", "--id", str(soft)) == 6
        with db.connect() as conn:
            assert _facts(conn) == (before, original_runs)
        assert cli(*apply) == 0
        with db.connect() as conn:
            after, runs = _facts(conn)
        assert after == {
            **before,
            target: {**before[target], "status": "failed", "error_code": "daily_bars_halt_cleared"},
        }
        assert runs == original_runs
        with db.connect() as conn:
            audit = conn.execute(
                text(f"SELECT * FROM {AUDIT} WHERE outbox_id = :id"), {"id": target}
            ).one()
            assert audit.actor == role
            assert started <= audit.cleared_at <= conn.scalar(text("SELECT clock_timestamp()"))
        assert audit.id.version == 4
        assert audit.approval == APPROVAL
        assert audit.reason == "daily_bars_halt_cleared"
        assert (audit.old_status, audit.old_error_code) == ("failed", "fictional_recovery_halt")
        assert (audit.frozen_count, audit.frozen_ids) == (0, [])
        assert cli(*apply) == 0
        assert cli(*apply[2:], "--approval", "fictional-other-card") == 6
        with maint.begin() as conn:
            assert (
                conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 0})
                == "already_cleared"
            )
        with db.begin() as conn:
            assert _facts(conn) == (after, runs)
            # The database owner has DML privileges, so these failures exercise the triggers.
            for statement in (
                f"UPDATE {AUDIT} SET reason = 'fictional-edit' WHERE id = :id",
                f"DELETE FROM {AUDIT} WHERE id = :id",
                f"TRUNCATE {AUDIT}",
            ):
                with pytest.raises(DBAPIError) as guarded, conn.begin_nested():
                    conn.execute(text(statement), {"id": audit.id})
                assert guarded.value.orig.sqlstate == "23001"
            assert conn.execute(
                text(f"SELECT * FROM {AUDIT} WHERE outbox_id = :id"), {"id": target}
            ).one() == audit


def _expect_denied(engine: Engine, role: str, statement: str) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        with pytest.raises(DBAPIError) as denied, conn.begin_nested():
            conn.exec_driver_sql(statement)
        assert denied.value.orig.sqlstate == "42501"


def test_maint_role_cannot_update_outbox_directly(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    role = halt_clear_db.roles["aia_maint"]
    for change in ("status = 'failed'", "error_code = NULL"):
        _expect_denied(db, role, f"UPDATE app.daily_bars_outbox SET {change} WHERE false")
    _expect_denied(db, role, "INSERT INTO app.pipeline_runs DEFAULT VALUES")


def test_halt_clear_execute_boundary_and_owner(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    roles = halt_clear_db.roles
    for role in (roles["aia_api"], roles["aia_ingest"], "pg_read_all_stats"):
        _expect_denied(db, role, "SELECT ops.daily_bars_halt_clear('fictional', NULL, 0)")
        _expect_denied(db, role, "SELECT ops.daily_bars_halt_clear_unfreeze('fictional', NULL)")
        _expect_denied(db, role, "SELECT ops.daily_bars_halt_relatch('fictional', NULL, 'manual_stop')")
    _expect_denied(
        db,
        "pg_read_all_stats",
        "UPDATE app.daily_bars_outbox SET status = 'failed' WHERE false",
    )
    with db.begin() as conn:
        for signature in (SIGNATURE, UNFREEZE_SIGNATURE, RELATCH_SIGNATURE):
            acl = conn.execute(
                text("""
                    SELECT has_function_privilege(:maint, p.oid, 'EXECUTE'),
                           has_function_privilege('public', p.oid, 'EXECUTE'),
                           p.prosecdef, p.proconfig, r.rolname, r.rolsuper, r.rolcanlogin
                    FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
                    WHERE p.oid = to_regprocedure(:signature)
                """),
                {"signature": signature, "maint": roles["aia_maint"]},
            ).one()
            assert acl == (
                True,
                False,
                True,
                ["search_path=pg_catalog, pg_temp"],
                roles[OWNER_ROLE],
                False,
                False,
            )
        assert conn.scalar(text("""
            SELECT count(*) FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'ops' AND p.proname = 'daily_bars_halt_clear'
        """)) == 1
        conn.exec_driver_sql(f"SET LOCAL ROLE {roles['aia_maint']}")
        with pytest.raises(DBAPIError) as invalid, conn.begin_nested():
            conn.scalar(CALL, {"approval": " \t\n", "id": uuid.UUID(int=0), "expected_frozen": 0})
        assert invalid.value.orig.sqlstate == "22023"


def test_audit_write_permissions(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    for role in (*LOGIN_ROLES, "pg_read_all_stats"):
        actor = halt_clear_db.roles.get(role, role)
        for log_table in (AUDIT, FREEZE, RELATCH_AUDIT):
            _expect_denied(db, actor, f"SELECT * FROM {log_table}")
            for statement in (
                f"INSERT INTO {log_table} (approval) VALUES ('fictional')",
                f"UPDATE {log_table} SET reason = 'fictional-edit' WHERE false",
                f"DELETE FROM {log_table} WHERE false",
                f"TRUNCATE {log_table}",
            ):
                _expect_denied(db, actor, statement)


def test_halt_clear_ignores_caller_search_path(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    with db.connect() as conn:
        target, _, _ = _seed(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        conn.exec_driver_sql("""
            CREATE TEMP TABLE daily_bars_outbox (
              id uuid PRIMARY KEY, kind text, status text, error_code text, pipeline_run_id uuid
            ) ON COMMIT DROP
        """)
        conn.execute(
            text("""
                INSERT INTO pg_temp.daily_bars_outbox VALUES (:id, 'mairui_daily_bars', 'halted')
            """),
            {"id": target},
        )
        conn.exec_driver_sql("CREATE TYPE pg_temp.jsonb AS ENUM ('fictional')")
        conn.exec_driver_sql("GRANT SELECT, UPDATE ON pg_temp.daily_bars_outbox TO PUBLIC")
        conn.exec_driver_sql("SET LOCAL search_path = pg_temp, pg_catalog")
        assert conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 0}) == (
            "cleared"
        )
        assert conn.scalar(text("SELECT status FROM pg_temp.daily_bars_outbox")) == "halted"
        assert conn.scalar(select(outbox.c.error_code).where(outbox.c.id == target)) == (
            "daily_bars_halt_cleared"
        )
        conn.exec_driver_sql("RESET ROLE")
        assert conn.execute(
            text(f"SELECT old_status, old_error_code FROM {AUDIT} WHERE outbox_id = :id"),
            {"id": target},
        ).one() == ("failed", "fictional_recovery_halt")


def test_halt_clear_rejects_missing_uuid(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    with db.connect() as conn:
        _seed(conn)
        before = _facts(conn)
        audit_count = conn.scalar(text(f"SELECT count(*) FROM {AUDIT}"))
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        with pytest.raises(DBAPIError) as missing, conn.begin_nested():
            conn.scalar(CALL, {"approval": APPROVAL, "id": uuid.uuid4(), "expected_frozen": 0})
        assert missing.value.orig.sqlstate == "P0460"
        conn.exec_driver_sql("RESET ROLE")
        assert conn.scalar(text(f"SELECT count(*) FROM {AUDIT}")) == audit_count
        assert _facts(conn) == before


def test_halt_clear_requires_exactly_one_updated_row(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    with db.connect() as conn:
        _, target, _ = _seed(conn)
        _seed_intent(conn, _seed_user(conn), 0)
        facts, logs = _facts(conn), _audit_rows(conn)
        conn.exec_driver_sql("""
            CREATE FUNCTION app.fictional_suppress_outbox_update() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$
        """)
        conn.exec_driver_sql("""
            CREATE TRIGGER fictional_suppress_outbox_update BEFORE UPDATE ON app.daily_bars_outbox
              FOR EACH ROW WHEN (OLD.status = 'halted')
              EXECUTE FUNCTION app.fictional_suppress_outbox_update()
        """)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        with pytest.raises(DBAPIError, match="expected to update one outbox row, updated 0"), (
            conn.begin_nested()
        ):
            conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 1})
        conn.exec_driver_sql("RESET ROLE")
        assert (_facts(conn), _audit_rows(conn)) == (facts, logs)


TICK_ITEMS = ITEMS.where(outbox.c.kind == KIND, outbox.c.status.in_(["pending", "running"]))
WAKE_ITEMS = ITEMS.where(
    outbox.c.kind == KIND,
    (outbox.c.status == "pending") | (outbox.c.error_code == RESUME_PENDING),
)


def _seed_november_backfills(conn: Connection) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    owner = _seed_user(conn)
    target = _seed_intent(conn, owner, 0, status="halted", attempted_at=STAMP, finished_at=STAMP)
    first_day = STAMP - dt.timedelta(days=2)
    pending = [
        _seed_intent(
            conn, owner, seq, created_at=first_day + dt.timedelta(days=offset),
            error=RESUME_PENDING if seq == 1 else None,
        )
        for seq, offset in enumerate((0, 1, 2, 3, 4, 5, 8, 10, 11), start=1)
    ]
    return owner, target, sorted(pending)


def _audit_rows(conn: Connection) -> tuple[list, list]:
    return (
        conn.execute(select(halt_clear_audit).order_by(halt_clear_audit.c.id)).all(),
        conn.execute(select(halt_clear_freeze).order_by(halt_clear_freeze.c.id)).all(),
    )


@pytest.mark.parametrize(("status", "error"), [
    ("pending", None), ("running", None), ("done", RESUME_PENDING),
])
def test_cli_clear_retry_checks_current_work_without_refreezing(
    roundtrip_db: HaltClearDB, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    status: str, error: str | None,
) -> None:
    db = roundtrip_db.engine
    with db.begin() as conn:
        owner, target, _ = _seed_november_backfills(conn)
        _seed_intent(conn, owner, 10, batch_kind="daily")
    with _maint_engine(roundtrip_db) as maint:
        def clear(expected: int) -> int:
            return halt_clear(
                ["--apply", "--approval", APPROVAL, "--id", str(target),
                 "--expect-frozen", str(expected)],
                engine=maint, stop=tmp_path / "STOP", halt=tmp_path / "HALT",
            )
        assert clear(8) == 7
        assert clear(9) == 0
        with db.connect() as conn:
            original = _facts(conn), _audit_rows(conn)
        for count in (9, 0):
            assert clear(count) == 0
            notice = capsys.readouterr().out
            assert "already_cleared" in notice and "未复核原冻结数" in notice
        with db.begin() as conn:
            assert (_facts(conn), _audit_rows(conn)) == original
            _seed_intent(conn, owner, 11, status=status, error=error)
            before = _facts(conn), _audit_rows(conn)
        assert clear(9) == 7
        assert clear(0) == 7
        with db.connect() as conn:
            assert (_facts(conn), _audit_rows(conn)) == before


def test_cli_clear_postcondition_failure_rolls_back_nine_and_audit(
    roundtrip_db: HaltClearDB, tmp_path: Path,
) -> None:
    db = roundtrip_db.engine
    with db.begin() as conn:
        owner, target, _ = _seed_november_backfills(conn)
        _seed_intent(conn, owner, 10, status="running", attempted_at=STAMP)
        before = _facts(conn), _audit_rows(conn)
    with _maint_engine(roundtrip_db) as maint:
        assert halt_clear(
            ["--apply", "--approval", APPROVAL, "--id", str(target), "--expect-frozen", "9"],
            engine=maint, stop=tmp_path / "STOP", halt=tmp_path / "HALT",
        ) == 7
    with db.connect() as conn:
        assert (_facts(conn), _audit_rows(conn)) == before


def test_old_backfills_are_frozen_and_new_pending_is_picked_up(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        owner, target, pending = _seed_november_backfills(conn)
        before, runs = _facts(conn)
        assert {row.id for row in conn.execute(TICK_ITEMS)} == set(pending)
        assert {row.id for row in conn.execute(WAKE_ITEMS)} == set(pending)
        approval = "fictional-nine-backfills"
        params = {"approval": approval, "id": target, "expected_frozen": 9}
        role = halt_clear_db.roles["aia_maint"]
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        assert conn.scalar(CALL, params) == "cleared"
        conn.exec_driver_sql("RESET ROLE")
        audit = conn.execute(
            select(halt_clear_audit).where(halt_clear_audit.c.approval == approval)
        ).one()
        assert (audit.outbox_id, audit.frozen_count, audit.frozen_ids) == (target, 9, pending)
        frozen = conn.execute(
            select(halt_clear_freeze)
            .where(halt_clear_freeze.c.approval == approval)
            .order_by(halt_clear_freeze.c.outbox_id)
        ).all()
        assert [row.outbox_id for row in frozen] == pending
        actor = conn.scalar(text("SELECT session_user"))
        for row in frozen:
            assert (row.action, row.old_status, row.old_error_code) == (
                "frozen", "pending", before[row.outbox_id]["error_code"],
            )
            assert (row.actor, row.at, row.halt_outbox_id, row.reason) == (
                actor, audit.cleared_at, target, FROZEN,
            )
        assert conn.execute(TICK_ITEMS).all() == []
        assert conn.execute(WAKE_ITEMS).all() == []
        after, after_runs = _facts(conn)
        expected = {
            **before,
            target: {**before[target], "status": "failed", "error_code": "daily_bars_halt_cleared"},
        }
        for item in pending:
            expected[item] = {**before[item], "status": "failed", "error_code": FROZEN}
        assert (after, after_runs) == (expected, runs)

        created_at = conn.execute(text("SELECT pg_catalog.clock_timestamp()")).scalar_one()
        new = _seed_intent(conn, owner, 10, created_at=created_at)
        assert created_at > audit.cleared_at
        assert [row.id for row in conn.execute(TICK_ITEMS)] == [new]
        assert [row.id for row in conn.execute(WAKE_ITEMS)] == [new]
        facts, logs = _facts(conn), _audit_rows(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        assert conn.scalar(CALL, {**params, "expected_frozen": 0}) == "already_cleared"
        conn.exec_driver_sql("RESET ROLE")
        assert (_facts(conn), _audit_rows(conn)) == (facts, logs)


def test_freeze_preserves_outbox_rows_outside_candidate_scope(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        owner = _seed_user(conn)
        target = _seed_intent(conn, owner, 0, status="halted")
        candidate = _seed_intent(conn, owner, 1)
        others = [
            _seed_intent(conn, owner, seq, status=status)
            for seq, status in enumerate(("done", "failed", "halted", "running"), start=2)
        ]
        others.append(_seed_intent(conn, owner, 6, attempted_at=STAMP))
        others.append(_seed_intent(conn, owner, 7, batch_kind="daily"))
        future = conn.execute(text("SELECT clock_timestamp() + interval '1 day'")).scalar_one()
        others.append(_seed_intent(conn, owner, 8, created_at=future))
        before, runs = _facts(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        assert conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 1}) == (
            "cleared"
        )
        conn.exec_driver_sql("RESET ROLE")
        after, after_runs = _facts(conn)
        assert {item: after[item] for item in others} == {item: before[item] for item in others}
        assert after[candidate] == {**before[candidate], "status": "failed", "error_code": FROZEN}
        assert after_runs == runs


@pytest.mark.parametrize("expected", [8, 10])
def test_wrong_frozen_count_rolls_back(halt_clear_db: HaltClearDB, expected: int) -> None:
    with halt_clear_db.engine.connect() as conn:
        _, target, _ = _seed_november_backfills(conn)
        facts, logs = _facts(conn), _audit_rows(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        message = rf"found 9 freeze candidates, expected {expected}"
        with pytest.raises(DBAPIError, match=message) as mismatch, conn.begin_nested():
            conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": expected})
        assert mismatch.value.orig.sqlstate == "P0461"
        conn.exec_driver_sql("RESET ROLE")
        assert (_facts(conn), _audit_rows(conn)) == (facts, logs)


def test_freeze_refuses_to_create_a_new_hard_halt(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        owner = _seed_user(conn)
        target = _seed_intent(conn, owner, 0, status="halted")
        _seed_intent(conn, owner, 1)
        _seed_intent(conn, owner, 2, hard_marker=True)
        facts, logs = _facts(conn), _audit_rows(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        with pytest.raises(DBAPIError, match="recovery hard halt") as blocked, conn.begin_nested():
            conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 2})
        assert blocked.value.orig.sqlstate == "P0461"
        conn.exec_driver_sql("RESET ROLE")
        assert (_facts(conn), _audit_rows(conn)) == (facts, logs)


def test_clear_rejects_invalid_expected_count(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        target, _, _ = _seed(conn)
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        for count in (None, -1):
            with pytest.raises(DBAPIError, match="nonnegative") as invalid, conn.begin_nested():
                conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": count})
            assert invalid.value.orig.sqlstate == "22023"


def test_unfreeze_restores_pending_and_records_action_once(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        owner = _seed_user(conn)
        target = _seed_intent(conn, owner, 0, status="halted")
        item = _seed_intent(conn, owner, 1, error="fictional-prior-error")
        before, _ = _facts(conn)
        role = halt_clear_db.roles["aia_maint"]
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        assert conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 1}) == (
            "cleared"
        )
        conn.exec_driver_sql("RESET ROLE")
        assert conn.execute(TICK_ITEMS).all() == []
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        params = {"approval": "fictional-unfreeze-card", "id": item}
        for state, invalid_params in (
            ("P0461", {**params, "id": target}),
            ("P0461", {**params, "id": uuid.uuid4()}),
            ("22023", {**params, "approval": " \t"}),
            ("22023", {**params, "id": None}),
        ):
            with pytest.raises(DBAPIError) as invalid, conn.begin_nested():
                conn.scalar(UNFREEZE, invalid_params)
            assert invalid.value.orig.sqlstate == state
        assert conn.scalar(UNFREEZE, params) == "unfrozen"
        assert conn.scalar(UNFREEZE, params) == "already_unfrozen"
        conn.exec_driver_sql("RESET ROLE")
        logs = conn.execute(
            select(halt_clear_freeze)
            .where(halt_clear_freeze.c.outbox_id == item)
            .order_by(halt_clear_freeze.c.action)
        ).all()
        assert [log.action for log in logs] == ["frozen", "unfrozen"]
        unfrozen = logs[1]
        assert (unfrozen.approval, unfrozen.halt_outbox_id, unfrozen.actor) == (
            params["approval"], target, conn.scalar(text("SELECT session_user")),
        )
        assert (unfrozen.old_status, unfrozen.old_error_code, unfrozen.reason) == (
            "failed", FROZEN, "daily_bars_halt_clear_unfrozen",
        )
        assert [row.id for row in conn.execute(TICK_ITEMS)] == [item]
        assert [row.id for row in conn.execute(WAKE_ITEMS)] == [item]
        assert _facts(conn)[0][item] == before[item]
        # The database owner can reach the triggers, independent of role ACLs.
        for statement in (
            f"UPDATE {FREEZE} SET reason = 'fictional-edit' WHERE id = :id",
            f"DELETE FROM {FREEZE} WHERE id = :id",
            f"TRUNCATE {FREEZE}",
        ):
            with pytest.raises(DBAPIError) as guarded, conn.begin_nested():
                conn.execute(text(statement), {"id": unfrozen.id})
            assert guarded.value.orig.sqlstate == "23001"
        assert conn.execute(
            select(halt_clear_freeze).where(halt_clear_freeze.c.id == unfrozen.id)
        ).one() == unfrozen


def test_cli_requires_approval_id_and_expected_freeze_count(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    engine = MagicMock(spec=Engine)
    stop, halt = tmp_path / "STOP", tmp_path / "HALT"
    target = ["--id", str(uuid.uuid4())]
    approval = ["--approval", APPROVAL]
    assert halt_clear(["--unfreeze", *target], engine=engine, stop=stop, halt=halt) == 4
    assert halt_clear([*approval, "--unfreeze"], engine=engine, stop=stop, halt=halt) == 6
    assert halt_clear(
        [*approval, "--unfreeze", *target, *target], engine=engine, stop=stop, halt=halt,
    ) == 6
    for count in ([], ["--expect-frozen", "-1"]):
        assert halt_clear(
            [*approval, "--apply", *target, *count], engine=engine, stop=stop, halt=halt,
        ) == 6
        assert "--expect-frozen" in capsys.readouterr().out
    with pytest.raises(SystemExit) as conflict:
        halt_clear(
            [*approval, "--apply", "--unfreeze", *target], engine=engine, stop=stop, halt=halt,
        )
    assert conflict.value.code == 2
    engine.connect.assert_not_called()
    engine.begin.assert_not_called()


@pytest.mark.parametrize(("filename", "exit_code"), [("STOP", 2), ("HALT", 3)])
def test_cli_unfreeze_checks_gates_before_and_inside_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, filename: str, exit_code: int,
) -> None:
    engine = MagicMock(spec=Engine)
    stop, halt = tmp_path / "STOP", tmp_path / "HALT"
    args = ["--approval", APPROVAL, "--unfreeze", "--id", str(uuid.uuid4())]
    gate = tmp_path / filename
    gate.touch()
    assert halt_clear(args, engine=engine, stop=stop, halt=halt) == exit_code
    engine.connect.assert_not_called()
    engine.begin.assert_not_called()
    gate.unlink()
    conn = MagicMock(spec=Connection)
    monkeypatch.setattr(cli_module, "single_egress", lambda _: nullcontext(object()))

    def begin() -> nullcontext[Connection]:
        gate.touch()
        return nullcontext(conn)

    engine.begin.side_effect = begin
    assert halt_clear(args, engine=engine, stop=stop, halt=halt) == exit_code
    conn.execute.assert_called_once()


@pytest.mark.parametrize("mode", ["--apply", "--unfreeze"])
def test_cli_maps_freeze_errors_to_exit_7(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    target = uuid.uuid4()
    engine = MagicMock(spec=Engine)
    conn = MagicMock(spec=Connection)
    listed = {"id": target, "batch_kind": "backfill", "stats": {}, "trade_date": DAY,
              "hard_halt": False}
    conn.execute.return_value.mappings.return_value = [listed]
    engine.begin.return_value = nullcontext(conn)
    monkeypatch.setattr(cli_module, "single_egress", lambda _: nullcontext(object()))
    failure = MagicMock()
    failure.sqlstate = "P0461"
    conn.execute.side_effect = [conn.execute.return_value, DBAPIError(None, None, failure)]
    args = ["--approval", APPROVAL, mode, "--id", str(target)]
    params = {"approval": APPROVAL, "id": target}
    statement = UNFREEZE
    if mode == "--apply":
        args += ["--expect-frozen", "9"]
        params = {**params, "expected_frozen": 9}
        statement = CALL
    assert halt_clear(args, engine=engine, stop=tmp_path / "STOP", halt=tmp_path / "HALT") == 7
    sent_statement, sent_params = conn.execute.call_args.args
    assert (str(sent_statement), sent_params) == (str(statement), params)


def test_maint_has_no_table_select_in_app_ops_market(halt_clear_db: HaltClearDB) -> None:
    with halt_clear_db.engine.connect() as conn:
        assert conn.execute(
            text("""
                SELECT n.nspname, c.relname
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname IN ('app', 'ops', 'market')
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND has_table_privilege(:role, c.oid, 'SELECT')
            """),
            {"role": halt_clear_db.roles["aia_maint"]},
        ).all() == []


def _assert_append_only(conn: Connection, table: str, audit_id: uuid.UUID) -> None:
    for statement in (
        f"UPDATE {table} SET reason = 'fictional-edit' WHERE id = :id",
        f"DELETE FROM {table} WHERE id = :id",
        f"TRUNCATE {table}",
    ):
        with pytest.raises(DBAPIError) as guarded, conn.begin_nested():
            conn.execute(text(statement), {"id": audit_id})
        assert guarded.value.orig.sqlstate == "23001"


def test_relatch_is_idempotent_and_clear_requires_new_approval(
    halt_clear_db: HaltClearDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = halt_clear_db.engine
    with db.begin() as conn:
        owner = _seed_user(conn)
        target = _seed_intent(conn, owner, 0, status="halted", error="fictional-hard-halt")
        started = conn.scalar(text("SELECT clock_timestamp()"))

    clear_args = {"approval": APPROVAL, "id": target, "expected_frozen": 0}
    relatch_args = {"approval": "fictional-relatch", "id": target, "reason": "http_429"}
    stop, halt = tmp_path / "STOP", tmp_path / "HALT"
    stop.touch()
    halt.touch()

    def no_lease(_engine: Engine) -> None:
        pytest.fail("relatch must not require the egress lease")

    monkeypatch.setattr(cli_module, "single_egress", no_lease)
    with _maint_engine(halt_clear_db) as maint:
        with maint.begin() as conn:
            assert conn.scalar(CALL, clear_args) == "cleared"
        with db.connect() as conn:
            before, runs = _facts(conn)
        cli_args = [
            "--relatch", "--approval", relatch_args["approval"], "--id", str(target),
            "--reason", relatch_args["reason"],
        ]
        assert halt_clear(cli_args, engine=maint, stop=stop, halt=halt) == 0
        assert capsys.readouterr().out.strip() == "relatched"
        assert halt_clear(cli_args, engine=maint, stop=stop, halt=halt) == 0
        assert capsys.readouterr().out.strip() == "already_relatched"
        assert halt_clear([*cli_args[:-1], "manual_stop"], engine=maint, stop=stop, halt=halt) == 8
        with db.begin() as conn:
            after, after_runs = _facts(conn)
            audit = conn.execute(
                select(halt_relatch_audit).where(halt_relatch_audit.c.outbox_id == target)
            ).one()
            assert started <= audit.relatched_at <= conn.scalar(text("SELECT clock_timestamp()"))
            _assert_append_only(conn, RELATCH_AUDIT, audit.id)
        assert after == {
            **before,
            target: {**before[target], "status": "halted", "error_code": "daily_bars_halt_relatched:http_429"},
        }
        assert after_runs == runs
        assert audit.actor == halt_clear_db.roles["aia_maint"]
        assert (audit.outbox_id, audit.approval, audit.reason) == (target, "fictional-relatch", "http_429")
        assert (audit.old_status, audit.old_error_code) == ("failed", "daily_bars_halt_cleared")
        with maint.begin() as conn:
            assert conn.scalar(RELATCH, {**relatch_args, "reason": "manual_stop"}) == "already_relatched"
            with pytest.raises(DBAPIError, match="already hard halted") as hard, conn.begin_nested():
                conn.scalar(RELATCH, {**relatch_args, "approval": "fictional-new-relatch"})
            assert hard.value.orig.sqlstate == "P0462"
            with pytest.raises(DBAPIError, match="re-latched row needs a new approval") as old, (
                conn.begin_nested()
            ):
                conn.scalar(CALL, clear_args)
            assert old.value.orig.sqlstate == "P0460"
        new_args = [*cli_args]
        new_args[2] = "fictional-new-relatch"
        assert halt_clear(new_args, engine=maint, stop=stop, halt=halt) == 8
        with db.connect() as conn:
            assert _facts(conn) == (after, runs)
            assert conn.execute(
                select(halt_relatch_audit).where(halt_relatch_audit.c.outbox_id == target)
            ).all() == [audit]
        with maint.begin() as conn:
            assert conn.scalar(CALL, {**clear_args, "approval": "fictional-new-clear"}) == "cleared"
        with db.connect() as conn:
            current = _facts(conn), _audit_rows(conn)
        assert halt_clear(cli_args, engine=maint, stop=stop, halt=halt) == 8
        with db.connect() as conn:
            assert (_facts(conn), _audit_rows(conn)) == current
            assert conn.execute(select(halt_relatch_audit)).all() == [audit]
        assert halt_clear(new_args, engine=maint, stop=stop, halt=halt) == 0


def test_relatch_rejects_nonterminal_missing_and_recovery_hard_halted_rows(
    halt_clear_db: HaltClearDB,
) -> None:
    with halt_clear_db.engine.connect() as conn:
        owner = _seed_user(conn)
        pending = _seed_intent(conn, owner, 0)
        running = _seed_intent(conn, owner, 1, status="running")
        hard = _seed_intent(conn, owner, 2, status="failed", hard_marker=True)
        done = _seed_intent(conn, owner, 3, status="done", error="fictional-done")
        before = _facts(conn)
        role = halt_clear_db.roles["aia_maint"]
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        args = {"approval": APPROVAL, "reason": "mairui_103"}
        for target, message in (
            (pending, "terminal outbox row"), (running, "terminal outbox row"),
            (uuid.uuid4(), "does not exist"), (hard, "already hard halted"),
        ):
            with pytest.raises(DBAPIError, match=message) as rejected, conn.begin_nested():
                conn.scalar(RELATCH, {**args, "id": target})
            assert rejected.value.orig.sqlstate == "P0462"
        for extra in ({"approval": " \t"}, {"reason": None}, {"reason": "invalid"}):
            with pytest.raises(DBAPIError) as rejected, conn.begin_nested():
                conn.scalar(RELATCH, {**args, "id": done, **extra})
            assert rejected.value.orig.sqlstate == "22023"
        conn.exec_driver_sql("RESET ROLE")
        assert _facts(conn) == before
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        assert conn.scalar(RELATCH, {**args, "id": done}) == "relatched"
        conn.exec_driver_sql("RESET ROLE")
        audit = conn.execute(
            select(halt_relatch_audit).where(halt_relatch_audit.c.outbox_id == done)
        ).one()
        assert (audit.old_status, audit.old_error_code, audit.reason) == (
            "done", "fictional-done", "mairui_103",
        )


def test_cli_relatch_requires_one_id_and_reason_and_is_exclusive(tmp_path: Path) -> None:
    engine = MagicMock(spec=Engine)
    target = ["--id", str(uuid.uuid4())]
    args = ["--approval", APPROVAL, "--relatch"]
    reason = ["--reason", "manual_stop"]
    stop, halt = tmp_path / "STOP", tmp_path / "HALT"
    for invalid in (args, [*args, *target], [*args, *reason, *target, *target]):
        assert halt_clear(invalid, engine=engine, stop=stop, halt=halt) == 6
    assert halt_clear(["--relatch", *reason, *target], engine=engine, stop=stop, halt=halt) == 4
    for action in ("--apply", "--unfreeze"):
        with pytest.raises(SystemExit) as conflict:
            halt_clear([*args, *reason, *target, action], engine=engine, stop=stop, halt=halt)
        assert conflict.value.code == 2
    engine.connect.assert_not_called()
    engine.begin.assert_not_called()


def test_downgrade_preserves_audits_and_reupgrade_restores_functions(
    roundtrip_db: HaltClearDB,
) -> None:
    db = roundtrip_db.engine
    head = expected_main_head(ROOT / "src/backend")
    with db.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == head
        owner = _seed_user(conn)
        target = _seed_intent(conn, owner, 0, status="halted")
        frozen = _seed_intent(conn, owner, 1)
        stopped = _seed_intent(conn, owner, 2, status="done")
    with _maint_engine(roundtrip_db) as maint, maint.begin() as conn:
        assert conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 1}) == "cleared"
        assert conn.scalar(RELATCH, {
            "approval": APPROVAL, "id": stopped, "reason": "manual_stop",
        }) == "relatched"

    def retained(conn: Connection) -> tuple[list, list, list]:
        return (*_audit_rows(conn), conn.execute(select(halt_relatch_audit)).all())

    with db.connect() as conn:
        before = retained(conn)
        assert [len(rows) for rows in before] == [1, 1, 1]
        assert before[0][0].frozen_ids == [frozen]
        assert before[1][0].outbox_id == frozen

    roundtrip_db.migrate("0043")
    with db.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0043"
        for signature in (SIGNATURE, UNFREEZE_SIGNATURE, RELATCH_SIGNATURE):
            assert conn.scalar(text("SELECT to_regprocedure(:signature)"), {"signature": signature}) is None
        assert retained(conn) == before
        for table, rows in zip((AUDIT, FREEZE, RELATCH_AUDIT), before, strict=True):
            _assert_append_only(conn, table, rows[0].id)
            assert conn.scalar(
                text("SELECT NOT has_table_privilege(:role, :relation, 'SELECT, INSERT')"),
                {"role": roundtrip_db.roles[OWNER_ROLE], "relation": table},
            )
        assert conn.scalar(
            text("""
                SELECT has_column_privilege(:role, 'app.daily_bars_outbox', 'id', 'SELECT')
                   AND NOT has_column_privilege(:role, 'app.daily_bars_outbox', 'error_code', 'SELECT')
            """),
            {"role": roundtrip_db.roles["aia_maint"]},
        )

    roundtrip_db.apply_grants()
    roundtrip_db.migrate("head")
    with db.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == head
        assert retained(conn) == before
        for table, rows in zip((AUDIT, FREEZE, RELATCH_AUDIT), before, strict=True):
            _assert_append_only(conn, table, rows[0].id)
    with _maint_engine(roundtrip_db) as maint, maint.begin() as conn:
        assert conn.scalar(CALL, {
            "approval": "fictional-after-reupgrade", "id": stopped, "expected_frozen": 0,
        }) == "cleared"
    with db.connect() as conn:
        audits, freezes, relatches = retained(conn)
        assert before[0][0] in audits and len(audits) == 2
        assert (freezes, relatches) == before[1:]


def test_base_roundtrip_preserves_nonempty_audit_tables(roundtrip_db: HaltClearDB) -> None:
    db = roundtrip_db.engine
    tables = (halt_clear_audit, halt_clear_freeze, halt_relatch_audit)
    # These are isolated audit fixtures, independent of any operational outbox.
    # The 0035 guard still refuses a downgrade when there are real outbox rows.
    item = uuid.uuid4()
    seed = {
        "actor": "fictional-roundtrip",
        "outbox_id": item,
        "approval": APPROVAL,
        "reason": "manual_stop",
        "old_status": "halted",
    }
    with db.begin() as conn:
        conn.execute(insert(halt_clear_audit).values(**seed, frozen_count=1, frozen_ids=[item]))
        conn.execute(insert(halt_clear_freeze).values(**seed, action="frozen", halt_outbox_id=item))
        conn.execute(insert(halt_relatch_audit).values(**seed))
        expected = [conn.execute(select(table)).one() for table in tables]
        oids = [
            conn.scalar(text("SELECT pg_catalog.to_regclass(:table)::oid"), {"table": table.fullname})
            for table in tables
        ]

    roundtrip_db.migrate("base")
    with db.begin() as conn:
        assert not conn.execute(text("SELECT version_num FROM public.alembic_version")).all()
        for table, row, oid in zip(tables, expected, oids, strict=True):
            retained_table = f"halt_clear_audit_retained.{table.name}"
            assert conn.scalar(
                text("SELECT pg_catalog.to_regclass(:table)::oid"), {"table": retained_table}
            ) == oid
            assert conn.execute(text(f"SELECT * FROM {retained_table}")).one() == row
            _assert_append_only(conn, retained_table, row.id)

    roundtrip_db.migrate("head")
    with db.begin() as conn:
        for table, row, oid in zip(tables, expected, oids, strict=True):
            assert conn.execute(select(table)).one() == row
            assert conn.scalar(
                text("SELECT pg_catalog.to_regclass(:table)::oid"), {"table": table.fullname}
            ) == oid
            _assert_append_only(conn, table.fullname, row.id)


def test_empty_audit_tables_are_removed_on_downgrade(roundtrip_db: HaltClearDB) -> None:
    db = roundtrip_db.engine
    roundtrip_db.migrate("0043")
    with db.connect() as conn:
        for table in (AUDIT, FREEZE, RELATCH_AUDIT):
            assert conn.scalar(text("SELECT pg_catalog.to_regclass(:table)"), {"table": table}) is None
        assert conn.scalar(
            text("SELECT pg_catalog.to_regnamespace('halt_clear_audit_retained')")
        ) is None
    roundtrip_db.migrate("base")
    roundtrip_db.migrate("head")
    with db.connect() as conn:
        for table in (AUDIT, FREEZE, RELATCH_AUDIT):
            assert conn.execute(text(f"SELECT * FROM {table}")).all() == []


def test_reupgrade_rejects_incompatible_retained_columns(roundtrip_db: HaltClearDB) -> None:
    with roundtrip_db.engine.begin() as conn:
        target = _seed_intent(conn, _seed_user(conn), 0, status="halted")
    with _maint_engine(roundtrip_db) as maint, maint.begin() as conn:
        assert conn.scalar(CALL, {"approval": APPROVAL, "id": target, "expected_frozen": 0}) == "cleared"
    roundtrip_db.migrate("0043")
    with roundtrip_db.engine.begin() as conn:
        conn.exec_driver_sql(f"ALTER TABLE {FREEZE} ADD COLUMN fictional_incompatible text")
    with pytest.raises(DBAPIError, match="incompatible retained audit table app.daily_bars_halt_clear_freeze"):
        roundtrip_db.migrate("head")
    with roundtrip_db.engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM public.alembic_version")) == "0043"
