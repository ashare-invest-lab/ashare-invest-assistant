"""HTTP 读口共享的快照连接依赖。"""

from collections.abc import Iterator

from sqlalchemy import Connection

from app.auth.deps import EngineDep
from app.db.read_snapshot import repeatable_read


def terminal_connection(engine: EngineDep) -> Iterator[Connection]:
    with repeatable_read(engine) as conn:
        yield conn
