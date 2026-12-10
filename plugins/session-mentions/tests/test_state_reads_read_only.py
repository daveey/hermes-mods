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


@pytest.mark.parametrize("reply_id,reply_profile,expected", [
    ("s1", "default", "Control plane title"),
    ("s1", "foreign", ""),
    ("s1-longer-prefix", "default", ""),
])
def test_sender_info_aurora_uses_exact_profile_without_local_fallback(
        tmp_path, monkeypatch, reply_id, reply_profile, expected):
    pytest.importorskip("persistence_assembly")
    try:
        import persistence.aurora.coordination_cp.session_hydration
    except ImportError:
        pass
    else:
        pytest.skip("legacy label route replaced by physical-owner coverage below")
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
        def log_message(self, format, *args):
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


@pytest.mark.parametrize("reply_id,reply_profile,identity,expected", [
    ("s1", "default", "a" * 32, "Control plane title"),
    # Labels are not authority: an exact record within the physical owner can
    # retain an old profile label after a rename.
    ("s1", "foreign", "a" * 32, "Control plane title"),
    ("s1-longer-prefix", "default", "a" * 32, ""),
    ("s1", "default", None, ""),
    ("s1", "default", "malformed", ""),
])
def test_sender_info_aurora_physical_owner_without_local_fallback(
        tmp_path, monkeypatch, reply_id, reply_profile, identity, expected):
    pytest.importorskip("persistence_assembly")
    pytest.importorskip("persistence.aurora.coordination_cp.session_hydration")
    from persistence.aurora.coordination_cp.session_records import RECORD_COLUMNS
    from persistence.aurora import AuroraBackend
    # Aurora-primary and physical-reader cutover are independent policies.
    monkeypatch.setattr(AuroraBackend, "physical_owner_enabled", lambda self, scope: True)
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "fixture-token")
    install = tmp_path / "install_id"
    if identity is not None:
        install.write_text(identity + "\n")
    stale = tmp_path / "state.db"
    stale.write_bytes(b"not a database; stale local state must remain untouched")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    calls = []
    route = "/v1/coordination/runtime/sessions/original-cells/records/hydrated/read"

    # A synthetic original-cell response, not a projected legacy session. Keep
    # the complete versioned row shape while explicitly naming observed cells.
    row = {column: ["null", None] for column in RECORD_COLUMNS}
    row.update(id=["text", reply_id], profile_name=["text", reply_profile],
               title=["text", "Control plane title"], source=["text", "cli"],
               source_row_order=["integer", "1"])
    payload = dict(sessions=[row], messages=[], receipts=[], routing=[],
                   prompts=[], prompt_revision=0)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            calls.append(("GET", self.path, None, self.headers.get("Authorization")))
            self.send_error(410, "legacy profile-label route is retired")

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(("POST", self.path, body, self.headers.get("Authorization")))
            if self.path != route:
                self.send_error(404)
                return
            response = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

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
    if identity == "a" * 32:
        request = {
            "install_id": identity, "profile_home": str(tmp_path.resolve()), "session_id": "s1",
        }
        direct = ("POST", route, request, "Bearer fixture-token")
        # Newer cores first negotiate conditional observations. This fixture's
        # definitive 404 must fall back to the same owner-scoped read, without
        # weakening the exact request/auth trace or permitting other requests.
        conditional = ("POST", route.removesuffix("/read") + "/conditional/read",
                       {**request, "token": None}, "Bearer fixture-token")
        assert calls in ([direct], [conditional, direct])
    else:
        # Missing/malformed ownership is a refusal, not identity minting or a
        # legacy/local fallback. No request may escape before that check.
        assert calls == []
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before
