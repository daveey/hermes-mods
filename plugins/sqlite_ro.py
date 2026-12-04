"""Shared stdlib-only read-only SQLite open helper for ``hermes-mods`` plugins.

Plugin directories are symlinked independently into ``~/.hermes/plugins/<name>``.
Consumers load this file from ``Path(__file__).resolve().parents[1]`` (or
``parents[2]`` for ``dashboard/`` modules) through the canonical importlib
``_load_helper_vars`` loader, without modifying ``sys.path`` or depending on a
plugin package name.

Why not bare ``?mode=ro``?
SQLite cannot open a WAL database with ``mode=ro`` while its ``-wal`` / ``-shm``
sidecar files are absent (Hermes writers delete those files on last-close
checkpoint). Trying ``?mode=ro`` + schema probe first preserves strict OS-level
read-only opening when sidecars are present, and falling back to ``?mode=rw``
with ``PRAGMA query_only=ON`` on ``sqlite3.OperationalError`` reads the same data
without ever creating a missing database or allowing writes.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path


def ro_connect(
    path: str | os.PathLike[str],
    timeout: float = 10.0,
    check_same_thread: bool = True,
    connect_fn=None,
) -> sqlite3.Connection:
    """Open an existing SQLite database read-only, escaping URI metacharacters.

    Tries ``?mode=ro`` first and probes ``sqlite_master`` (because WAL opens can
    fail on the first read rather than ``connect``). On ``OperationalError``,
    closes the failed handle and falls back to ``?mode=rw`` (never ``rwc``, so
    a missing database is never created) with ``PRAGMA query_only=ON``.
    """
    connect = sqlite3.connect if connect_fn is None else connect_fn
    uri = Path(path).resolve().as_uri()
    conn: sqlite3.Connection | None = None
    try:
        conn = connect(
            f"{uri}?mode=ro",
            uri=True,
            timeout=timeout,
            check_same_thread=check_same_thread,
        )
        conn.execute("select 1 from sqlite_master limit 1").close()
        conn.execute("PRAGMA query_only=ON").close()
        return conn
    except sqlite3.OperationalError:
        if conn is not None:
            conn.close()
        conn = connect(
            f"{uri}?mode=rw",
            uri=True,
            timeout=timeout,
            check_same_thread=check_same_thread,
        )
        try:
            conn.execute("PRAGMA query_only=ON").close()
        except sqlite3.Error:
            conn.close()
            raise
        return conn
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        raise
