"""Test processes never start the dashboard's outbox watcher thread (tests call watch_once directly)."""
import os

os.environ.setdefault("HERMES_SESSION_MENTIONS_OUTBOX_WATCH", "0")

import pytest


@pytest.fixture(autouse=True)
def isolated_worker_identity(monkeypatch):
    # A pool worker may run these tests; each test owns its sender identity.
    for name in ("HERMES_KANBAN_TASK", "HERMES_CONTROL_PLANE_CARD_ID"):
        monkeypatch.delenv(name, raising=False)
