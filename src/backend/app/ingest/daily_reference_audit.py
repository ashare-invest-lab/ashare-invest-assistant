"""Durable per-intent evidence for the existing daily writer's TDX replacements."""

import datetime as dt
import json
import os
import stat
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

from sqlalchemy import Connection, Engine, select, update
from sqlalchemy.exc import DBAPIError

from app.db.tables.daily_bars import outbox
from app.db.tables.realtime import pipeline_runs
from app.ingest.daily_bars_plan import DailyBarsPlanError
from app.marketdata.daily_bars import (
    DailyBarsResult,
    PageReceipts,
    UpsertStats,
    upsert_daily_bars,
)

AUDIT_DIR = Path("/run/aia/state/daily-bars-reconcile")
UNAVAILABLE = "daily_bars_reconcile_unavailable"
UNCONFIRMED = "daily_bars_reconcile_unconfirmed"
PAGE_HELD = "daily_bars_local_reference_page_held"
COMMIT_REJECTED = "daily_bars_reconcile_commit_rejected"


@contextmanager
def _audit_directory(*, create: bool = False) -> Iterator[int]:
    """Pin path components by fd. Only the last component can be created."""
    if (
        os.name != "posix"
        or not AUDIT_DIR.is_absolute()
        or len(AUDIT_DIR.parts) < 3
        or ".." in AUDIT_DIR.parts
    ):
        raise OSError
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        directory = os.open("/", flags)
        stack.callback(os.close, directory)
        names = AUDIT_DIR.parts[1:]
        opened = []
        for index, name in enumerate(names):
            parent = directory
            last = index == len(names) - 1
            if last and create:
                with suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=parent)
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
            directory = os.open(name, flags, dir_fd=parent)
            stack.callback(os.close, directory)
            actual = os.fstat(directory)
            private = index >= len(names) - 2
            if not os.path.samestat(before, actual) or (
                private and (actual.st_uid != os.geteuid() or stat.S_IMODE(actual.st_mode) != 0o700)
            ):
                raise OSError
            opened.append((parent, name, actual, private))
        if create:
            os.fsync(opened[-1][0])
        yield directory
        for parent, name, pinned, private in opened:
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(current, pinned) or (
                private
                and (current.st_uid != pinned.st_uid or stat.S_IMODE(current.st_mode) != 0o700)
            ):
                raise OSError


def prepare_audit_directory() -> bool:
    try:
        with _audit_directory(create=True):
            return True
    except OSError:
        return False


class DailyReferenceAudit:
    def __init__(
        self,
        item_id: uuid.UUID,
        run_id: uuid.UUID,
        authorize: Callable[[Connection, uuid.UUID], bool],
    ) -> None:
        self.item_id = item_id
        self.run_id = run_id
        self.pending: dict[str, dict[str, object]] = {}
        self.result: UpsertStats | None = None
        self.authorize = authorize
        self.identity: tuple[int, int, int] | None = None

    def append(self, event: dict[str, object] | None) -> None:
        """Create/open only a single-link private regular file in the provisioned directory."""
        try:
            with _audit_directory() as directory:
                info = os.fstat(directory)
                directory_ino = info.st_ino
                flags = os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_WRONLY
                fd = os.open(f"{self.item_id}.jsonl", flags, 0o600, dir_fd=directory)
                with os.fdopen(fd, "ab", buffering=0) as f:
                    info = os.fstat(f.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600
                    ):
                        raise OSError
                    identity = (info.st_dev, directory_ino, info.st_ino)
                    if self.identity is not None and self.identity != identity:
                        raise OSError
                    self.identity = identity
                    if event is not None:
                        data = (json.dumps(event, default=str) + "\n").encode()
                        if f.write(data) != len(data):
                            raise OSError
                    os.fsync(f.fileno())
                os.fsync(directory)
        except OSError as exc:
            raise DailyBarsPlanError(UNAVAILABLE) from exc

    def write(self, event: dict[str, object]) -> None:
        self.append(event)
        ident = str(event["replacement_id"])
        if event["kind"] == "replace_result":
            self.pending.pop(ident, None)
        else:
            self.pending[ident] = {
                k: event[k] for k in ("replacement_id", "code", "trade_date", "adj_type")
            }

    def store(
        self, conn: Connection, bars: DailyBarsResult, licence: uuid.UUID, received: dt.datetime,
        *, pages: PageReceipts | None = None,
    ) -> UpsertStats:
        def checked(event: dict[str, object]) -> None:
            if event["kind"] != "replace_result" and not self.authorize(conn, licence):
                raise DailyBarsPlanError("data_licence_unavailable")
            self.write(event)

        self.result = upsert_daily_bars(
            conn,
            bars,
            source="mairui",
            licence_id=licence,
            fetched_at=received,
            pages=pages,
            reconcile_sink=checked,
            local_reference_only=True,
        )
        return self.result

    def rolled_back(self) -> None:
        for record in list(self.pending.values()):
            self.write(dict(record, kind="replace_result", value="rolled_back"))

    @contextmanager
    def transaction(self, engine: Engine) -> Iterator[Connection]:
        """Publish success only after the committed result is on disk."""
        item = outbox.c.id == self.item_id
        run = pipeline_runs.c.id == self.run_id
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                yield conn
                if self.pending:
                    out_state = conn.execute(
                        select(outbox.c.status, outbox.c.error_code).where(item)
                    ).one()
                    run_state = conn.execute(
                        select(pipeline_runs.c.status, pipeline_runs.c.error).where(run)
                    ).one()
                    conn.execute(
                        update(outbox).where(item).values(status="failed", error_code=UNCONFIRMED)
                    )
                    conn.execute(
                        update(pipeline_runs).where(run).values(status="failed", error=UNCONFIRMED)
                    )
            except BaseException:
                tx.rollback()
                self.rolled_back()
                raise
            try:
                tx.commit()
            except Exception as exc:
                if not self.pending:
                    raise
                # A server-side rejection of COMMIT rolls back the transaction. A lost
                # connection/acknowledgement, including SQLSTATE 40003, proves neither outcome.
                if isinstance(exc, DBAPIError) and not exc.connection_invalidated:
                    state = getattr(exc.orig, "sqlstate", None) or ""
                    if state.startswith("23") or state in ("P0001", "40001", "40P01"):
                        self.rolled_back()
                        raise DailyBarsPlanError(COMMIT_REJECTED) from exc
                raise DailyBarsPlanError(UNCONFIRMED) from exc
        if self.pending:
            # A crash or storage failure here leaves a durable failed intent, never a success.
            assert self.result is not None  # noqa: S101 - the writer completed before commit.
            try:
                self.result.reconcile_after_transaction(committed=True)
                with engine.begin() as conn:
                    out_id = conn.scalar(
                        update(outbox)
                        .where(item, outbox.c.error_code == UNCONFIRMED)
                        .values(status=out_state.status, error_code=out_state.error_code)
                        .returning(outbox.c.id)
                    )
                    run_id = conn.scalar(
                        update(pipeline_runs)
                        .where(run, pipeline_runs.c.error == UNCONFIRMED)
                        .values(status=run_state.status, error=run_state.error)
                        .returning(pipeline_runs.c.id)
                    )
                    if out_id != self.item_id or run_id != self.run_id:
                        raise DailyBarsPlanError(UNCONFIRMED)
            except Exception as exc:
                raise AuditUnconfirmedError from exc


class AuditUnconfirmedError(Exception):
    """The database committed under quarantine; preserve the intent for reconciliation."""
