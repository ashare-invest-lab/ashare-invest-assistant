"""Teardown for disposable PostgreSQL fixture databases."""

from time import sleep
from typing import Any

import psycopg
from psycopg import sql


def drop_database(admin: psycopg.Connection[Any], name: str) -> None:
    """Force-drop a fixture database from an autocommit admin connection."""
    statement = sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
    # A TimescaleDB worker can outlive PostgreSQL's FORCE termination wait.
    for attempt in range(1, 5):
        try:
            admin.execute(statement)
            return
        except psycopg.errors.ObjectInUse:
            if attempt == 4:
                raise
            sleep(1.0)
