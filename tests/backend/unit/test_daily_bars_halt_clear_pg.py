"""Halt-clear permissions and fictional replay in a disposable PostgreSQL database."""

from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import Engine, create_engine, event, insert, select, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError

from app.cli.daily_bars_halt_clear import main as halt_clear
from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users

ROOT = Path(__file__).resolve().parents[3]
SIGNATURE = "ops.daily_bars_halt_clear(text,uuid)"
CALL = "SELECT ops.daily_bars_halt_clear(:approval, :id)"
STEP = "daily_bars.halt_clear"
AUDIT = "app.daily_bars_halt_clear_audit"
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


@pytest.fixture(scope="module")
def halt_clear_db() -> Iterator[HaltClearDB]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL", "").strip()
    if not preset:
        pytest.fail("隔离 PG 需要 AIA_TEST_DATABASE_URL", pytrace=False)
    try:
        url = make_url(preset)
        if url.get_backend_name() not in {"postgresql", "postgres"}:
            raise ValueError("PostgreSQL required")
        if url.port == 55432:
            pytest.fail("HALTCLR 夹具不得使用共享 PG 55432，须指向独立实例（新端口）", pytrace=False)
        url = url.update_query_dict({"connect_timeout": "3", "passfile": os.devnull})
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
            try:
                if not ci:
                    event.listen(Engine, "before_cursor_execute", migration_sql, retval=True)
                try:
                    with pytest.MonkeyPatch.context() as env:
                        env.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
                        command.upgrade(Config(str(ROOT / "src/backend/alembic.ini")), "head")
                finally:
                    if not ci:
                        event.remove(Engine, "before_cursor_execute", migration_sql)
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
                yield HaltClearDB(engine, roles)
            finally:
                engine.dispose()
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(database))
            for role in created_roles:
                admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def _seed(conn: Connection) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    ids = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    owner = conn.scalar(
        insert(users)
        .values(
            username=f"fictional_halt_{ids[0].hex[:16]}",
            password_hash="unusable",
            role="user",
            status="approved",
        )
        .returning(users.c.id)
    )
    for seq, (item, status, reason, hard_marker) in enumerate(
        zip(
            ids,
            ("failed", "halted", "failed"),
            ("fictional_recovery_halt", "fictional_stop", None),
            (True, False, False),
            strict=True,
        )
    ):
        run = conn.scalar(
            insert(pipeline_runs)
            .values(
                kind="daily_batch",
                run_date=DAY,
                status="failed",
                stats={
                    "recovery_hard_halt": hard_marker,
                    "codes_filter": [f"99999{seq + 1}.SH"],
                },
            )
            .returning(pipeline_runs.c.id)
        )
        conn.execute(
            insert(outbox).values(
                id=item,
                pipeline_run_id=run,
                idempotency_key=f"fictional-halt-{item}",
                kind="mairui_daily_bars",
                trade_date=DAY,
                user_id=owner,
                batch_kind="backfill",
                batch_seq=seq,
                source_licence_id=uuid.uuid4(),
                receipt_id=uuid.uuid4(),
                receipt_digest="fictional-digest",
                status=status,
                error_code=reason,
                created_at=STAMP,
                attempted_at=STAMP,
                finished_at=STAMP,
            )
        )
    return ids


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
    maint = create_engine(db.url)

    @event.listens_for(maint, "connect")
    def authorize(conn: psycopg.Connection[Any], _record: object) -> None:
        # SET ROLE would leave session_user set to the fixture administrator.
        with conn.transaction():
            conn.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(sql.Identifier(role)))

    def cli(*args: str) -> int:
        return halt_clear(list(args), engine=maint, stop=tmp_path / "STOP", halt=tmp_path / "HALT")

    try:
        approval = ("--approval", APPROVAL)
        apply = (*approval, "--apply", "--id", str(target))
        assert cli(*approval) == 0
        assert {row.split()[0] for row in capsys.readouterr().out.splitlines()} == {
            str(target),
            str(other_hard),
        }
        assert cli(*approval, "--apply") == 6
        assert cli(*apply, "--id", str(target)) == 6
        assert cli(*apply, "--scope", "routine") == 6
        assert cli(*approval, "--apply", "--id", str(soft)) == 6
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
        with maint.connect() as conn:
            audit = conn.execute(
                text(f"SELECT * FROM {AUDIT} WHERE outbox_id = :id"), {"id": target}
            ).one()
            assert audit.actor == conn.scalar(text("SELECT session_user")) == role
            assert started <= audit.cleared_at <= conn.scalar(text("SELECT clock_timestamp()"))
        assert audit.id.version == 4
        assert audit.approval == APPROVAL
        assert audit.reason == "daily_bars_halt_cleared"
        assert (audit.old_status, audit.old_error_code) == ("failed", "fictional_recovery_halt")
        assert cli(*apply) == 0
        assert cli("--approval", "fictional-other-card", "--apply", "--id", str(target)) == 6
        with maint.begin() as conn:
            assert (
                conn.scalar(text(CALL), {"approval": APPROVAL, "id": target}) == "already_cleared"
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
    finally:
        maint.dispose()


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
        _expect_denied(db, role, "SELECT ops.daily_bars_halt_clear('fictional', NULL)")
    _expect_denied(
        db,
        "pg_read_all_stats",
        "UPDATE app.daily_bars_outbox SET status = 'failed' WHERE false",
    )
    with db.begin() as conn:
        acl = conn.execute(
            text("""
            SELECT has_function_privilege(:maint, p.oid, 'EXECUTE'),
                   has_function_privilege('public', p.oid, 'EXECUTE'),
                   p.prosecdef, p.proconfig, r.rolname, r.rolsuper, r.rolcanlogin
            FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
            WHERE p.oid = to_regprocedure(:signature)
        """),
            {"signature": SIGNATURE, "maint": roles["aia_maint"]},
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
        conn.exec_driver_sql(f"SET LOCAL ROLE {roles['aia_maint']}")
        with pytest.raises(DBAPIError) as invalid, conn.begin_nested():
            conn.scalar(text(CALL), {"approval": " \t\n", "id": uuid.UUID(int=0)})
        assert invalid.value.orig.sqlstate == "22023"


def test_audit_write_permissions(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    for role in (*LOGIN_ROLES, "pg_read_all_stats"):
        actor = halt_clear_db.roles.get(role, role)
        for statement in (
            f"INSERT INTO {AUDIT} (approval) VALUES ('fictional')",
            f"UPDATE {AUDIT} SET reason = 'fictional-edit' WHERE false",
            f"DELETE FROM {AUDIT} WHERE false",
            f"TRUNCATE {AUDIT}",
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
        assert conn.scalar(text(CALL), {"approval": APPROVAL, "id": target}) == "cleared"
        assert conn.scalar(text("SELECT status FROM pg_temp.daily_bars_outbox")) == "halted"
        assert conn.scalar(select(outbox.c.error_code).where(outbox.c.id == target)) == (
            "daily_bars_halt_cleared"
        )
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
            conn.scalar(text(CALL), {"approval": APPROVAL, "id": uuid.uuid4()})
        assert missing.value.orig.sqlstate == "P0460"
        assert conn.scalar(text(f"SELECT count(*) FROM {AUDIT}")) == audit_count
        conn.exec_driver_sql("RESET ROLE")
        assert _facts(conn) == before


def test_halt_clear_requires_exactly_one_updated_row(halt_clear_db: HaltClearDB) -> None:
    db = halt_clear_db.engine
    with db.connect() as conn:
        _, target, _ = _seed(conn)
        before = _facts(conn)
        conn.exec_driver_sql("""
            CREATE FUNCTION app.fictional_suppress_outbox_update() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$
        """)
        conn.exec_driver_sql("""
            CREATE TRIGGER fictional_suppress_outbox_update BEFORE UPDATE ON app.daily_bars_outbox
              FOR EACH ROW EXECUTE FUNCTION app.fictional_suppress_outbox_update()
        """)
        audit_count = conn.scalar(text(f"SELECT count(*) FROM {AUDIT}"))
        conn.exec_driver_sql(f"SET LOCAL ROLE {halt_clear_db.roles['aia_maint']}")
        with pytest.raises(DBAPIError, match="expected to update one outbox row, updated 0"), (
            conn.begin_nested()
        ):
            conn.scalar(text(CALL), {"approval": APPROVAL, "id": target})
        assert conn.scalar(text(f"SELECT count(*) FROM {AUDIT}")) == audit_count
        conn.exec_driver_sql("RESET ROLE")
        assert _facts(conn) == before
