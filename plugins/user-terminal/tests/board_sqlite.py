"""Raw fixture connections that honor the core board's persistent writer fence.

Keep sqlite3's tuple rows and journal settings for observer/WAL assertions, but
register the real core usage protocol on every writer (including reopened copies).
"""
from contextlib import closing, contextmanager
import sqlite3


def connect(path):
    from hermes_cli.kanban_usage_protocol import register

    con = sqlite3.connect(path)
    try:
        register(con)
    except BaseException:
        con.close()
        raise
    return con


@contextmanager
def transaction(path):
    # sqlite3.Connection's context manager commits/rolls back but does not close.
    with closing(connect(path)) as con, con:
        yield con
