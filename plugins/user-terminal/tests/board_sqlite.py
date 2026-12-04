"""Raw fixture connections that honor the core board's persistent writer fence.

Keep sqlite3's tuple rows and journal settings for observer/WAL assertions, but
register the real core usage protocol on every writer (including reopened copies).
"""
from contextlib import closing, contextmanager
import sqlite3


def connect(path):
    from hermes_cli.kanban_db_connect import connect as core_connect

    # Real current-core opener owns initialization and legacy trigger UDFs.
    # Retain tuple rows and sqlite3's implicit transaction behavior for the raw
    # corruption/observer fixtures, not a copied registration protocol.
    con = core_connect(path)
    con.row_factory = None
    con.isolation_level = ''
    return con


@contextmanager
def transaction(path):
    # sqlite3.Connection's context manager commits/rolls back but does not close.
    with closing(connect(path)) as con, con:
        yield con
