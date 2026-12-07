"""Assembly acceptance with fictional fixtures in disposable PostgreSQL databases."""

# ruff: noqa: S101 -- pytest assertions

from __future__ import annotations

import os
from argparse import Namespace
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from psycopg.errors import ForeignKeyViolation
from sqlalchemy import Engine, Row, create_engine, insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.common.errors import AppError, ErrorCode
from app.db.tables.market import securities
from app.db.tables.realtime import suggestion_threads, suggestions
from app.db.tables.reviews import data_snapshots
from app.db.tables.users import users
from app.suggestions.models import Conclusion
from app.workers.assembly import archive_conclusions
from tests.backend.pg_drop_support import drop_database
from tests.backend.unit.test_m1206_cd02_cooling_off import CODE, World, _archive_input, _bj

FIXED_ABSENT_OWNER = UUID("00000000-0000-4000-8000-000000000001")
ARCHIVE_TABLES = (data_snapshots, suggestion_threads, suggestions)


@pytest.fixture
def snapshot_pg(repo_root: Path) -> Iterator[Engine]:
    dsn = os.environ.get("AIA_TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("快照验收需要 AIA_TEST_DATABASE_URL", pytrace=False)
    url = make_url(dsn)
    if (
        url.get_backend_name() not in {"postgres", "postgresql"}
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or not url.port
        or url.query
    ):
        pytest.fail("快照验收需要显式端口的回环 PostgreSQL 测试实例", pytrace=False)

    name = f"m1207_snapshot_fk_{uuid4().hex}"
    admin_url = url.set(drivername="postgresql", database="postgres")
    db_url = url.set(drivername="postgresql+psycopg", database=name)
    with psycopg.connect(
        admin_url.render_as_string(hide_password=False), autocommit=True, connect_timeout=5
    ) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        engine = create_engine(db_url, hide_parameters=True)
        try:
            config = Config(
                cmd_opts=Namespace(x=[f"url={db_url.render_as_string(hide_password=False)}"])
            )
            config.set_main_option("script_location", str(repo_root / "src/backend/migrations"))
            command.upgrade(config, "head")
            yield engine
        finally:
            engine.dispose()
            # Also removes the fictional user and its immutable test snapshots.
            drop_database(admin, name)


@pytest.fixture
def archive_input(
    snapshot_pg: Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[UUID, Conclusion, Row[Any]]:
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    with snapshot_pg.begin() as conn:
        conn.execute(
            insert(securities).values(
                code=CODE,
                type="stock",
                name="虚构证券",
                exchange="SH",
                board="main",
                listing_status="listed",
            )
        )
    world = World(snapshot_pg, monkeypatch)
    owner = world.owner(with_suggestion=False)
    conclusion, policy = _archive_input(world, owner, _bj(1), controls=False)
    return owner.user, conclusion, policy


def _archive_ids(engine: Engine) -> dict[str, set[UUID]]:
    with engine.connect() as conn:
        return {table.name: set(conn.scalars(select(table.c.id))) for table in ARCHIVE_TABLES}


@pytest.mark.parametrize(
    "owner_id", [None, FIXED_ABSENT_OWNER], ids=["never-inserted", "absent-id"]
)
@pytest.mark.xfail(strict=True, reason="T-M1207-CD-S4-SNAPSHOT-FK", raises=IntegrityError)
def test_missing_owner_rejected_without_archive_residue(
    snapshot_pg: Engine, archive_input: tuple[UUID, Conclusion, Row[Any]], owner_id: UUID | None
) -> None:
    _, conclusion, policy = archive_input
    missing_owner = uuid4() if owner_id is None else owner_id
    with snapshot_pg.connect() as conn:
        assert conn.scalar(select(users.c.id).where(users.c.id == missing_owner)) is None
    before = _archive_ids(snapshot_pg)

    try:
        # Catch the controlled error inside the transaction so a caller's commit
        # would expose any partial writes instead of the test rolling them back.
        with snapshot_pg.begin() as conn, pytest.raises(AppError) as raised:
            archive_conclusions(conn, missing_owner, CODE, [conclusion], policy)
        assert raised.value.code == ErrorCode.ACCOUNT_NOT_APPROVED
        assert raised.value.status_code == 403
    except IntegrityError as exc:
        if (
            not isinstance(exc.orig, ForeignKeyViolation)
            or exc.orig.sqlstate != "23503"
            or exc.orig.diag.constraint_name != "fk_data_snapshots_user_id_users"
        ):
            pytest.fail("归档触发了快照 owner 外键之外的数据库完整性错误")
        raise
    finally:
        assert _archive_ids(snapshot_pg) == before


def test_existing_approved_owner_archives_suggestion_and_snapshot(
    snapshot_pg: Engine, archive_input: tuple[UUID, Conclusion, Row[Any]]
) -> None:
    owner, conclusion, policy = archive_input
    before = _archive_ids(snapshot_pg)
    with snapshot_pg.begin() as conn:
        archived = archive_conclusions(conn, owner, CODE, [conclusion], policy)

    assert archived["changed"] is True
    suggestion_id = UUID(archived["suggestion"]["id"])
    snapshot_id = UUID(archived["suggestion"]["snapshot_id"])
    assert snapshot_id not in before[data_snapshots.name]
    with snapshot_pg.connect() as conn:
        suggestion = conn.execute(
            select(suggestions).where(suggestions.c.id == suggestion_id)
        ).one()
        snapshot = conn.execute(
            select(data_snapshots).where(data_snapshots.c.id == snapshot_id)
        ).one()
        thread = conn.execute(
            select(suggestion_threads).where(suggestion_threads.c.id == suggestion.thread_id)
        ).one()

    assert suggestion.user_id == snapshot.user_id == thread.user_id == owner
    assert suggestion.security_code == thread.security_code == CODE
    assert suggestion.origin == "daily_batch"
    assert suggestion.status == "active"
    assert suggestion.snapshot_id == snapshot_id
    assert thread.current_suggestion_id == suggestion_id
    assert _archive_ids(snapshot_pg) == {
        data_snapshots.name: before[data_snapshots.name] | {snapshot_id},
        suggestion_threads.name: before[suggestion_threads.name] | {thread.id},
        suggestions.name: before[suggestions.name] | {suggestion_id},
    }
