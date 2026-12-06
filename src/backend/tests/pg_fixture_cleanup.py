"""Cleanup for disposable PostgreSQL fixture databases."""

import time
from collections.abc import Callable

import psycopg
from sqlalchemy.exc import DBAPIError


def retry_drop_database(execute_drop: Callable[[], object]) -> None:
    """Retry a force-drop on an autocommit connection while the database is busy."""
    # A TimescaleDB worker can outlive PostgreSQL's FORCE termination wait.
    for attempt in range(1, 5):
        try:
            execute_drop()
            return
        except (psycopg.errors.ObjectInUse, DBAPIError) as error:
            if isinstance(error, DBAPIError) and not isinstance(
                error.orig, psycopg.errors.ObjectInUse
            ):
                raise
            if attempt == 4:
                raise
            time.sleep(1.0)
