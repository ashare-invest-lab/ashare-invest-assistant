"""Own the migrated head template and clones for the CD02/CD03 test fixture."""

from __future__ import annotations

import time
import uuid
from argparse import Namespace
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[3]
# Match the DB-local worker registrations recognized by scripts/ci/template_connections.py.
_TIMESCALE_WORKERS = {
    "TimescaleDB Background Worker Scheduler",
    "Telemetry Reporter [1]",
    "Job History Log Retention Policy [3]",
}
_DRAIN_TIMEOUT_S = 30
_SAMPLE_INTERVAL_S = 0.1
_CLONE_RETRY_S = (0.2, 0.5, 1.0, 2.0)


def connect(base: URL, database: str) -> psycopg.Connection:
    url = base.set(drivername="postgresql", database=database)
    return psycopg.connect(
        url.render_as_string(hide_password=False), autocommit=True, connect_timeout=3
    )


def migrate_head(url: URL) -> None:
    config = Config(str(ROOT / "src/backend/alembic.ini"))
    config.cmd_opts = Namespace(x=[f"url={url.render_as_string(hide_password=False)}"])
    command.upgrade(config, "head")


def drop_database(admin: psycopg.Connection, name: str) -> None:
    admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _stop_workers(candidate: psycopg.Connection) -> tuple[bool] | None:
    return candidate.execute("SELECT _timescaledb_functions.stop_background_workers()").fetchone()


def _drain(
    admin: psycopg.Connection, oid: int, own_pid: int, deadline: float, *, sealing: bool
) -> None:
    seen_empty = False
    while time.monotonic() < deadline:
        rows = admin.execute(
            """
            SELECT db.datallowconn, activity.pid, activity.backend_type, activity.application_name
            FROM pg_database AS db LEFT JOIN pg_stat_activity AS activity ON activity.datid = db.oid
            WHERE db.oid = %s
            """,
            (oid,),
        ).fetchall()
        if not rows or rows[0][0]:
            raise RuntimeError("Head template connection fence was lost")

        autovacuum = False
        for _, pid, backend_type, application_name in rows:
            if pid is None or pid == own_pid:
                continue
            if backend_type == "autovacuum worker":
                autovacuum = True
            elif backend_type not in _TIMESCALE_WORKERS and not (
                backend_type == "background worker" and application_name in _TIMESCALE_WORKERS
            ):
                raise RuntimeError("Unexpected session on CD02 head template")

        if not sealing and not autovacuum:
            return
        # Count our own connection here too. PQfinish can return before the server exits.
        empty = rows[0][1] is None
        if sealing and empty and seen_empty:
            return
        seen_empty = empty
        time.sleep(min(_SAMPLE_INTERVAL_S, max(0, deadline - time.monotonic())))
    raise RuntimeError("CD02 head template sessions did not drain in time")


def _seal(admin: psycopg.Connection, base: URL, name: str) -> None:
    deadline = time.monotonic() + _DRAIN_TIMEOUT_S
    with connect(base, name) as candidate:
        identity = candidate.execute(
            "SELECT oid, pg_backend_pid() FROM pg_database WHERE datname = current_database()"
        ).fetchone()
        if identity is None:
            raise RuntimeError("CD02 head template identity was lost")
        oid, own_pid = identity
        admin.execute(
            sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(name))
        )
        _drain(admin, oid, own_pid, deadline, sealing=False)
        # Bound STOP by the remaining seal budget as well as bounding the polls.
        timeout_ms = max(1, int((deadline - time.monotonic()) * 1000))
        candidate.execute("SELECT set_config('statement_timeout', %s, false)", (str(timeout_ms),))
        if _stop_workers(candidate) != (True,):
            raise RuntimeError("CD02 head template worker STOP was not acknowledged")
    _drain(admin, oid, own_pid, deadline, sealing=True)


class HeadTemplates:
    def __init__(self) -> None:
        self._names: dict[tuple[str | None, int | None, str | None], str] = {}
        self._cleanup = ExitStack()
        self.migrate_once_s = 0.0
        self.seal_s = 0.0
        self.clone_count = 0
        self.clone_total_s = 0.0
        self.drop_total_s = 0.0

    def close(self) -> None:
        self._cleanup.close()

    def _template(self, admin: psycopg.Connection, base: URL) -> str:
        key = (base.host, base.port, base.username)
        if key in self._names:
            return self._names[key]

        name = "m1206_head_tpl_" + uuid.uuid4().hex
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            started = time.monotonic()
            migrate_head(base.set(drivername="postgresql+psycopg", database=name))
            self.migrate_once_s += time.monotonic() - started
            started = time.monotonic()
            _seal(admin, base, name)
            self.seal_s += time.monotonic() - started
        except BaseException:
            drop_database(admin, name)
            raise

        def drop_template() -> None:
            with connect(base, "postgres") as cleanup_admin:
                drop_database(cleanup_admin, name)

        self._cleanup.callback(drop_template)
        self._names[key] = name
        return name

    @contextmanager
    def clone(self, admin: psycopg.Connection, base: URL) -> Iterator[URL]:
        template = self._template(admin, base)
        name = "m1206_cd02_" + uuid.uuid4().hex
        create = sql.SQL("CREATE DATABASE {} WITH TEMPLATE {}").format(
            sql.Identifier(name), sql.Identifier(template)
        )
        started = time.monotonic()
        for delay in (*_CLONE_RETRY_S, None):
            try:
                admin.execute(create)
                break
            except psycopg.errors.ObjectInUse:
                if delay is None:
                    raise
                time.sleep(delay)
        self.clone_count += 1
        self.clone_total_s += time.monotonic() - started
        try:
            yield base.set(drivername="postgresql+psycopg", database=name)
        finally:
            started = time.monotonic()
            drop_database(admin, name)
            self.drop_total_s += time.monotonic() - started


_HEAD_TEMPLATES = pytest.StashKey[HeadTemplates]()


def session_head_templates(request: pytest.FixtureRequest) -> HeadTemplates:
    # CD02 can be collected and imported under different names in pytest importlib mode.
    # Keep the stash key in this helper, which all three files import through the same path.
    session = request.session
    templates = session.stash.get(_HEAD_TEMPLATES, None)
    if templates is not None:
        return templates

    templates = HeadTemplates()
    session.stash[_HEAD_TEMPLATES] = templates

    def finish() -> None:
        templates.close()
        reporter = request.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.ensure_newline()
            reporter.write_line(
                "CD02/CD03 head template "
                f"migrate_once_s={templates.migrate_once_s:.3f} "
                f"seal_s={templates.seal_s:.3f} "
                f"clone_count={templates.clone_count} "
                f"clone_total_s={templates.clone_total_s:.3f} "
                f"drop_total_s={templates.drop_total_s:.3f}"
            )

    session.addfinalizer(finish)
    return templates
