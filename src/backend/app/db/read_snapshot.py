"""PostgreSQL read-only snapshot shared by all queries in a single response."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine


@contextmanager
def repeatable_read(engine: Engine) -> Iterator[Connection]:
    """Pin MVCC visibility before the caller samples its business clock."""
    with engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        # SET TRANSACTION alone does not acquire a PostgreSQL snapshot.
        conn.exec_driver_sql("SELECT pg_current_snapshot()").close()
        yield conn
