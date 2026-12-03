"""Test-owned SQLite transactions with deterministic descriptor cleanup."""
from contextlib import closing, contextmanager
import sqlite3


def register_connection(conn):
    """Register the canonical writer protocol, absent only on older cores."""
    try:
        from hermes_cli.kanban_usage_protocol import register
    except ModuleNotFoundError as exc:
        if exc.name not in ('hermes_cli', 'hermes_cli.kanban_usage_protocol'):
            raise
    else:
        register(conn)


@contextmanager
def transaction(*args, **kwargs):
    # sqlite3.Connection.__exit__ commits/rolls back but does not close.
    with closing(sqlite3.connect(*args, **kwargs)) as connection:
        register_connection(connection)
        with connection:
            yield connection


@contextmanager
def board_transaction(path):
    """Use core's current writer protocol for a real fixture board."""
    from hermes_cli.kanban_db_connect import connect
    with closing(connect(path)) as connection:
        connection.execute('BEGIN')
        with connection:
            yield connection
