"""Sender identity uses an owned read-only handle on the selected profile."""
import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("session_mentions_ro", Path(__file__).resolve().parents[1] / "__init__.py")
plugin = importlib.util.module_from_spec(_spec)
sys.modules["session_mentions_ro"] = plugin
_spec.loader.exec_module(plugin)


def test_sender_info_refuses_local_title_before_open(tmp_path, monkeypatch):
    assembly = pytest.importorskip("persistence_assembly")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    monkeypatch.setenv("HERMES_AURORA_SESSIONS", "0")
    (tmp_path / "config.yaml").write_text("persistence:\n  provider: sqlite\n")
    stale = tmp_path / "state.db"
    stale.write_bytes(b"not a database; never open")

    def reject_open(*args, **kwargs):
        pytest.fail("sender title opened a non-CP persistence reader")

    monkeypatch.setattr(assembly, "open_persistence_reader", reject_open)
    aurora = pytest.importorskip("persistence.aurora")
    monkeypatch.setattr(aurora, "AuroraBackend", reject_open)
    assert plugin._sender_info("s1")["title"] == ""
    assert stale.read_bytes() == b"not a database; never open"
    assert not list(tmp_path.glob("state.db-*"))


@pytest.mark.parametrize("reply_id,reply_profile,identity,expected", [
    ("s1", "default", "a" * 32, "Control plane title"),
    ("s1", "foreign", "a" * 32, ""),
    ("s1-longer-prefix", "default", "a" * 32, ""),
    ("s1", "default", None, ""),
    ("s1", "default", "malformed", ""),
])
def test_sender_info_aurora_typed_read_without_local_fallback(
        tmp_path, monkeypatch, reply_id, reply_profile, identity, expected):
    pytest.importorskip("persistence_assembly")
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "fixture-token")
    if identity is not None:
        (tmp_path / "install_id").write_text(identity + "\n")
    (tmp_path / "state.db").write_bytes(b"not a database; stale local state must remain untouched")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            response = json.dumps({"session": {"id": reply_id, "profile_name": reply_profile,
                "title": "Control plane title", "source": "cli"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{server.server_port}")
        try:
            assert plugin._sender_info("s1")["title"] == expected
        finally:
            server.shutdown()
            thread.join(5)
    assert not thread.is_alive()
    assert calls == ([("/v1/sessions/s1", "Bearer fixture-token")] if identity == "a" * 32 else [])
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before
