"""Sender identity uses an owned read-only handle on the selected profile."""
from contextlib import contextmanager
import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("session_mentions_ro", Path(__file__).resolve().parents[1] / "__init__.py")
plugin = importlib.util.module_from_spec(_spec)
sys.modules["session_mentions_ro"] = plugin
_spec.loader.exec_module(plugin)


@pytest.fixture
def opens(tmp_path, monkeypatch):
    assembly = pytest.importorskip("persistence_assembly")
    from persistence.conversation.sessions import NewSession

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("HERMES_AURORA_PRIMARY", raising=False)
    monkeypatch.delenv("HERMES_AURORA_SESSIONS", raising=False)
    scope = assembly.profile_scope(home=tmp_path)
    with assembly.open_persistence(scope) as store:
        store.sessions.create(NewSession(session_id="s1", source="slack"))
        store.sessions.set_title("s1", "Weekly sync")
    real = assembly.open_persistence_reader
    seen = []

    @contextmanager
    def reader(target):
        assert target == scope.profile_dir
        with real(target) as store:
            seen.append(store)
            assert store.read_only
            yield store

    def no_writer(*args, **kwargs):
        raise AssertionError("sender read attempted a writable open")

    monkeypatch.setattr(assembly, "open_persistence_reader", reader)
    monkeypatch.setattr(assembly, "open_persistence", no_writer)
    return seen


def assert_closed(opens):
    assert len(opens) == 1
    with pytest.raises(RuntimeError, match="after close"):
        opens[0].sessions.get("s1")


def test_sender_info_title_is_read_only(opens):
    assert plugin._sender_info("s1")["title"] == "Weekly sync"
    assert_closed(opens)


def test_missing_sender_title_is_empty_and_reader_closes(opens):
    assert plugin._sender_info("missing")["title"] == ""
    assert_closed(opens)


def test_sender_read_failure_closes_reader(opens, monkeypatch):
    from persistence.sqlite.conversation.sessions import SQLiteSessionRepository

    def fail(*args, **kwargs):
        raise OSError("fixture read failure")

    monkeypatch.setattr(SQLiteSessionRepository, "get", fail)
    assert plugin._sender_info("s1")["title"] == ""
    assert_closed(opens)


@pytest.mark.parametrize("reply_id,reply_profile,expected", [
    ("s1", "default", "Control plane title"),
    ("s1", "foreign", ""),
    ("s1-longer-prefix", "default", ""),
])
def test_sender_info_aurora_uses_exact_profile_without_local_fallback(
        tmp_path, monkeypatch, reply_id, reply_profile, expected):
    pytest.importorskip("persistence_assembly")
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import parse_qs, urlsplit

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "fixture-token")
    # An explicit file target would incorrectly use SQLite even with Aurora
    # selected. A stale local file must not provide a title or be repaired.
    stale = tmp_path / "state.db"
    stale.write_bytes(b"not a database; stale local state must remain untouched")
    before = stale.read_bytes()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((urlsplit(self.path), self.headers.get("Authorization")))
            body = json.dumps({"session": {"id": reply_id, "profile_name": reply_profile,
                                          "title": "Control plane title", "source": "cli"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{server.server_port}")
    try:
        assert plugin._sender_info("s1")["title"] == expected
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert not thread.is_alive()
    assert len(calls) == 1
    request, auth = calls[0]
    assert request.path == "/v1/sessions/s1"
    # The typed exact-ID repository omits prefix-resolution query scope;
    # it checks returned profile and exact ID before exposing the record.
    # The foreign-profile and prefix responses above prove those refusals.
    assert parse_qs(request.query) == {}
    assert auth == "Bearer fixture-token"
    assert stale.read_bytes() == before
    assert not stale.with_name("state.db-wal").exists()
    assert not stale.with_name("state.db-shm").exists()
