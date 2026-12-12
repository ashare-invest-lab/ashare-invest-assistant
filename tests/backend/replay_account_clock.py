"""Align synthetic account writes with the historical session under test."""

import datetime as dt
from contextlib import contextmanager
from itertools import count

from app.db.tables.accounts import accounts, broker_position_snapshots, import_batches
from sqlalchemy import event
from sqlalchemy.sql.dml import Insert, Update


@contextmanager
def account_clock(engine, at: dt.datetime, *, direct_snapshot: bool = False):
    # Preserve account creation order when the replay clock is frozen.
    base = at - dt.timedelta(seconds=5)
    seq = count()

    # Scope to this disposable fixture engine and remove before reading the report.
    # Never rewrite an existing receipt, bypass an ACL, or replace a valuation reader.
    def stamp(conn, stmt, multiparams, params, execution_options):
        if isinstance(stmt, Insert):
            if stmt.table is accounts:
                stmt = stmt.values(created_at=base + dt.timedelta(microseconds=next(seq)))
            elif stmt.table is import_batches:
                stmt = stmt.values(created_at=at)
                if direct_snapshot:
                    stmt = stmt.values(committed_at=at, snapshot_as_of=at)
            elif stmt.table is broker_position_snapshots:
                stmt = stmt.values(created_at=at)
                if direct_snapshot:
                    stmt = stmt.values(as_of=at)
        elif (
            isinstance(stmt, Update)
            and stmt.table is import_batches
            and "committed_at" in stmt.compile().params
        ):
            stmt = stmt.values(committed_at=at)
        return stmt, multiparams, params

    event.listen(engine, "before_execute", stamp, retval=True)
    try:
        yield
    finally:
        event.remove(engine, "before_execute", stamp)
