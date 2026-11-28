"""Backup chronology is filesystem time, not PID order inside a timestamp second."""
import importlib.util
import os
from pathlib import Path

import pytest


@pytest.mark.parametrize("operation", ["restore", "prune"])
def test_backup_chronology_with_reverse_pid_names(tmp_path, monkeypatch, operation):
    spec = importlib.util.spec_from_file_location("crontab_line_order", Path(__file__).with_name("crontab_line.py"))
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    monkeypatch.setattr(helper, "STATE", tmp_path)
    monkeypatch.setattr(helper, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(helper, "BACKUPS", tmp_path / "backups")
    helper.BACKUPS.mkdir()
    older = helper.BACKUPS / "crontab-20260101-120000-900.txt"
    newer = helper.BACKUPS / "crontab-20260101-120000-100.txt"
    older.write_text("old line\n")
    newer.write_text("new line\n")
    os.utime(older, ns=(1_000_000_000, 1_000_000_000))
    os.utime(newer, ns=(1_000_000_001, 1_000_000_001))
    monkeypatch.setattr(helper, "read", lambda: ["current line"])
    if operation == "restore":
        writes = []
        monkeypatch.setattr(helper, "write", lambda old, new: writes.append((old, new)))
        assert helper.main(["restore"]) == 0
        assert writes == [(["current line"], ["current line", "new line"])]
        writes.clear()
        assert helper.main(["restore", str(older)]) == 0
        assert writes == [(["current line"], ["current line", "old line"])]
    else:
        monkeypatch.setattr(helper, "KEEP", 2)
        monkeypatch.setattr(helper.subprocess, "run", lambda *a, **kw: type("Result", (), {"returncode": 0})())
        helper.write(["before"], ["current line"])
        assert not older.exists()
        assert newer.exists()
        assert len(list(helper.BACKUPS.glob("*.txt"))) == 2
