"""Offline suite: install external-effect fences before product collection.

Fixtures use real safe ancestry, not an fstat/mode adapter. Point --basetemp at
an owned 0700 directory beneath safe ancestors when TMPDIR is group writable.
"""
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest


def _audit(event, args):
    if event in {"socket.connect", "socket.connect_ex"}:
        raise AssertionError(f"external effect forbidden in core-update tests: {event}")
    if event == "sqlite3.connect":
        database = str(args[0])
        if database == ":memory:":
            return
        root = Path(os.environ.get("CORE_UPDATE_TEST_ROOT", "/nonexistent"))
        if database.startswith("file:"):
            from urllib.parse import unquote, urlsplit
            parsed = urlsplit(database)
            if parsed.netloc:
                raise AssertionError("remote SQL URI forbidden")
            database = unquote(parsed.path)
        if Path(database).is_absolute() and Path(database).resolve().is_relative_to(root):
            return
        raise AssertionError("SQL outside the disposable fixture is forbidden")
    if event == "os.kill" and args[1] != 0:
        raise AssertionError("real signals forbidden in core-update tests")
    if event == "subprocess.Popen":
        executable, argv, *_ = args
        name = Path(executable).name
        # Only disposable git fixtures and the read-only producer/render probe.
        if name == "git" and "-C" in argv:
            root = Path(argv[argv.index("-C") + 1]).resolve()
            if root.is_relative_to(Path(os.environ.get("CORE_UPDATE_TEST_ROOT", "/nonexistent"))):
                return
        if name == "node" and Path(argv[1]).resolve() == Path(__file__).with_name("reopen.mjs").resolve():
            return
        raise AssertionError(f"unfenced child forbidden in core-update tests: {name}")


sys.addaudithook(_audit)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    previous = os.umask(0o077)
    # patch.dict restores even direct changes made by waiter.main(), not just setenv.
    with patch.dict(os.environ):
        for key in ("HERMES_CORE_UPDATE_SNAPSHOT_SHA256", "HERMES_CORE_UPDATE_SNAPSHOT_PATH",
                    "HERMES_SYNC_YAML_PATH", "HERMES_SYNC_REPO"):
            os.environ.pop(key, None)
        monkeypatch.setenv("CORE_UPDATE_TEST_ROOT", str(tmp_path))
        try:
            yield
        finally:
            os.umask(previous)
