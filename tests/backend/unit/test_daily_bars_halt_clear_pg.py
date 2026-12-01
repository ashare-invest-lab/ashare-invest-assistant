"""Fictional replay in a one-shot database on the existing isolated PG at 127.0.0.1:55432."""

from __future__ import annotations

import datetime as dt
import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from app.cli.daily_bars_halt_clear import main as halt_clear
from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.db.tables.users import users
from psycopg import sql
from sqlalchemy import Engine, create_engine, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, DBAPIError

ROOT = Path(__file__).resolve().parents[3]
SIGNATURE = "ops.daily_bars_halt_clear(text,uuid)"
CALL = "SELECT ops.daily_bars_halt_clear(:approval, :id)"
STEP = "daily_bars.halt_clear"
APPROVAL = "fictional-halt-clear-card"
DAY = dt.date(2026, 11, 18)
STAMP = dt.datetime(2026, 11, 18, 11, tzinfo=dt.UTC)


@pytest.fixture(scope="module")
def halt_clear_db() -> Iterator[Engine]:
    preset = os.environ.get("AIA_TEST_DATABASE_URL")
    if not preset:
        pytest.skip("AIA_TEST_DATABASE_URL 未设置，跳过隔离 PG")
    try:
        url = make_url(preset)
    except (ArgumentError, ValueError):
        pytest.skip("AIA_TEST_DATABASE_URL 无效，跳过隔离 PG")
    if url.get_backend_name() != "postgresql" or (url.host, url.port) != ("127.0.0.1", 55432):
        pytest.skip("AIA_TEST_DATABASE_URL 须指向隔离 PG 127.0.0.1:55432")
    url = url.set(query={"hostaddr": "127.0.0.1", "connect_timeout": "3", "passfile": os.devnull})
    admin_url = url.set(drivername="postgresql").render_as_string(hide_password=False)
    try:
        admin = psycopg.connect(admin_url, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("隔离 PG 127.0.0.1:55432 无法连接")

    name = "halt_clear_test_" + uuid.uuid4().hex
    database = sql.Identifier(name)
    created_roles = []
    with admin:
        try:
            # Never alter existing cluster roles, passwords, or memberships.
            for role in ("aia_api", "aia_ingest", "aia_maint"):
                existing = admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                if existing.fetchone() is None:
                    admin.execute(
                        sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(sql.Identifier(role))
                    )
                    created_roles.append(role)
            admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
            engine = create_engine(url.set(drivername="postgresql+psycopg", database=name))
            try:
                with pytest.MonkeyPatch.context() as env:
                    env.setenv("DATABASE_URL", engine.url.render_as_string(hide_password=False))
                    command.upgrade(Config(str(ROOT / "src/backend/alembic.ini")), "head")
                grants = (ROOT / "deploy/db/roles/grants.sql").read_text(encoding="utf-8")
                with psycopg.connect(
                    url.set(drivername="postgresql", database=name).render_as_string(
                        hide_password=False
                    )
                ) as conn:
                    # Run the real database-local ACLs, past the cluster role and password setup.
                    conn.execute(grants[grants.index("DO $grants$") :], prepare=False)
                    conn.execute("GRANT USAGE ON SCHEMA app, ops TO pg_read_all_stats")
                yield engine
            finally:
                engine.dispose()
                admin.execute(sql.SQL("DROP DATABASE {}").format(database))
        finally:
            for role in created_roles:
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


def _seed(engine: Engine) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    with engine.begin() as conn:
        owner = conn.scalar(
            insert(users)
            .values(
                username="fictional_halt_clear",
                password_hash="unusable",
                role="user",
                status="approved",
            )
            .returning(users.c.id)
        )
        ids = tuple(uuid.uuid4() for _ in range(3))
        for seq, (item, status, reason, hard_marker) in enumerate(
            zip(
                ids,
                ("failed", "halted", "failed"),
                (None, "fictional_stop", None),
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
                    idempotency_key=f"fictional-halt-{seq}",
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


def _facts(engine: Engine) -> tuple[dict, list]:
    with engine.connect() as conn:
        rows = {r.id: dict(r) for r in conn.execute(select(outbox)).mappings()}
        runs = conn.execute(select(pipeline_runs).order_by(pipeline_runs.c.id)).all()
    return rows, runs


def test_halt_clear_one_row_and_idempotent(halt_clear_db, tmp_path, capsys):
    target, other_hard, soft = _seed(halt_clear_db)
    before, original_runs = _facts(halt_clear_db)
    maint = create_engine(halt_clear_db.url, connect_args={"options": "-c role=aia_maint"})

    def cli(*args):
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
        assert _facts(halt_clear_db) == (before, original_runs)
        assert cli(*apply) == 0
        after, runs = _facts(halt_clear_db)
        assert after == {
            **before,
            target: {**before[target], "status": "failed", "error_code": "daily_bars_halt_cleared"},
        }
        (audit,) = [run for run in runs if run.step == STEP]
        assert [run for run in runs if run.step != STEP] == original_runs
        assert (audit.kind, audit.step, audit.status) == ("daily_batch", STEP, "ok")
        assert audit.stats == {
            "approval_id": APPROVAL,
            "id": str(target),
            "original_error_code": None,
        }
        assert cli(*apply) == 0
        assert cli("--approval", "fictional-other-card", "--apply", "--id", str(target)) == 6
        with maint.begin() as conn:
            assert (
                conn.scalar(text(CALL), {"approval": APPROVAL, "id": target}) == "already_cleared"
            )
        assert _facts(halt_clear_db) == (after, runs)

        with halt_clear_db.begin() as conn:
            conn.execute(
                update(pipeline_runs)
                .where(pipeline_runs.c.id == audit.id)
                .values(
                    stats={
                        "approval_id": APPROVAL,
                        "ids": [str(target)],
                        "scope": "listed",
                        "halt_reasons": {str(target): None},
                    }
                )
            )
        legacy_facts = _facts(halt_clear_db)
        assert cli(*apply) == 0
        assert _facts(halt_clear_db) == legacy_facts
    finally:
        maint.dispose()


def _expect_denied(engine: Engine, role: str, statement: str) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(f"SET LOCAL ROLE {role}")
        with pytest.raises(DBAPIError) as denied, conn.begin_nested():
            conn.exec_driver_sql(statement)
        assert denied.value.orig.sqlstate == "42501"


def test_maint_role_cannot_update_outbox_directly(halt_clear_db):
    for change in ("status = 'failed'", "error_code = NULL"):
        _expect_denied(
            halt_clear_db, "aia_maint", f"UPDATE app.daily_bars_outbox SET {change} WHERE false"
        )
    _expect_denied(halt_clear_db, "aia_maint", "INSERT INTO app.pipeline_runs DEFAULT VALUES")


def test_halt_clear_execute_boundary_and_owner(halt_clear_db):
    for role in ("aia_api", "aia_ingest", "pg_read_all_stats"):
        _expect_denied(halt_clear_db, role, "SELECT ops.daily_bars_halt_clear('fictional', NULL)")
    _expect_denied(
        halt_clear_db,
        "pg_read_all_stats",
        "UPDATE app.daily_bars_outbox SET status = 'failed' WHERE false",
    )
    with halt_clear_db.begin() as conn:
        acl = conn.execute(
            text("""
            SELECT has_function_privilege('aia_maint', p.oid, 'EXECUTE'),
                   has_function_privilege('public', p.oid, 'EXECUTE'),
                   p.prosecdef, p.proconfig, r.rolname, r.rolsuper, r.rolcanlogin
            FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner
            WHERE p.oid = to_regprocedure(:signature)
        """),
            {"signature": SIGNATURE},
        ).one()
        assert acl == (
            True,
            False,
            True,
            ["search_path=pg_catalog"],
            "aia_halt_clear_owner",
            False,
            False,
        )
        conn.exec_driver_sql("SET LOCAL ROLE aia_maint")
        with pytest.raises(DBAPIError) as invalid, conn.begin_nested():
            conn.scalar(text(CALL), {"approval": " \t\n", "id": uuid.UUID(int=0)})
        assert invalid.value.orig.sqlstate == "22023"
