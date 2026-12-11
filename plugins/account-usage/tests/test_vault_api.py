"""Tests for /vault/* proxy routes in plugins/account-usage/dashboard/plugin_api.py."""
from __future__ import annotations

import importlib.util
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PLUGIN_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def api():
    spec = importlib.util.spec_from_file_location(
        "account_usage_vault_api", PLUGIN_ROOT / "dashboard" / "plugin_api.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vault_upstream():
    seen: list[tuple[str, str, dict | None, str]] = []
    accounts: dict[str, dict] = {
        "ant-1": {
            "id": "ant-1",
            "label": "max-1@example.com",
            "provider": "anthropic",
            "auth_kind": "oauth",
            "status": "active",
            "quota_snapshot": {"remaining_5h_pct": 82.0, "remaining_7d_pct": 64.0},
            "credentials": {"access_token": "MUST_NEVER_LEAK"},
        }
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            seen.append((method, self.path, body, self.headers.get("Authorization", "")))
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if method == "GET" and path == "/admin/v1/accounts":
                self._send(200, {"accounts": list(accounts.values())})
                return
            if method == "POST" and path == "/admin/v1/accounts":
                if not body or not body.get("id"):
                    self._send(400, {"error": "id is required"})
                    return
                rec = {
                    "id": body["id"],
                    "label": body.get("label") or body["id"],
                    "provider": body["provider"],
                    "auth_kind": body["auth_kind"],
                    "status": "active",
                    "access_token": "SECRET_ECHO_GUARD",
                }
                accounts[rec["id"]] = rec
                self._send(201, {"account": rec})
                return
            if path.startswith("/admin/v1/accounts/"):
                tail = path[len("/admin/v1/accounts/"):]
                if "/" in tail:
                    raw_id, action = tail.rsplit("/", 1)
                else:
                    raw_id, action = tail, ""
                acct_id = urllib.parse.unquote(raw_id)
                acct = accounts.get(acct_id)
                if acct is None:
                    self._send(404, {"error": f"Unknown account {acct_id}"})
                    return
                if method == "POST" and action == "pause":
                    acct["status"] = "paused"
                    acct["duration_sec"] = (body or {}).get("duration_sec")
                    self._send(200, {"account": acct})
                    return
                if method == "POST" and action == "resume":
                    acct["status"] = "active"
                    self._send(200, {"account": acct})
                    return
                if method == "POST" and action == "ping":
                    self._send(200, {"account": acct, "quota_snapshot": acct.get("quota_snapshot") or {}})
                    return
                if method == "DELETE" and not action:
                    removed = accounts.pop(acct_id)
                    removed["status"] = "archived"
                    self._send(200, {"account": removed})
                    return
            if method == "GET" and path == "/v1/introspect/calls":
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                self._send(200, {"count": 1, "calls": [{"call_id": "call_1", "limit_seen": int(qs.get("limit", "30"))}]})
                return
            self._send(404, {"error": "not found"})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url, seen
    finally:
        server.shutdown()
        server.server_close()


def test_vault_proxy_routes_and_secret_scrubbing(api, monkeypatch, vault_upstream):
    url, seen = vault_upstream
    monkeypatch.setenv("HERMES_LLM_URL", url)
    monkeypatch.setenv("HERMES_LLM_TOKEN", "hlm_admin_secret")

    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    assert "vault_proxy" in client.get("/ping").json()["features"]

    listed = client.get("/vault/accounts")
    assert listed.status_code == 200
    assert listed.json()["accounts"][0]["id"] == "ant-1"
    assert "MUST_NEVER_LEAK" not in listed.text
    assert "credentials" not in listed.json()["accounts"][0]
    assert seen[-1][3] == "Bearer hlm_admin_secret"

    added = client.post("/vault/accounts", json={
        "id": "codex:2",
        "provider": "openai-codex",
        "auth_kind": "oauth",
        "label": "codex-2",
        "credentials": {"access_token": "tok_xyz"},
    })
    assert added.status_code == 200
    assert added.json()["account"]["id"] == "codex:2"
    assert "SECRET_ECHO_GUARD" not in added.text

    paused = client.post("/vault/accounts/codex%3A2/pause", json={"duration_sec": 7200})
    assert paused.status_code == 200
    assert paused.json()["account"]["status"] == "paused"
    assert paused.json()["account"]["duration_sec"] == 7200

    resumed = client.post("/vault/accounts/codex%3A2/resume")
    assert resumed.status_code == 200
    assert resumed.json()["account"]["status"] == "active"

    pinged = client.post("/vault/accounts/ant-1/ping")
    assert pinged.status_code == 200
    assert pinged.json()["quota_snapshot"]["remaining_5h_pct"] == 82.0

    deleted = client.delete("/vault/accounts/codex%3A2")
    assert deleted.status_code == 200
    assert deleted.json()["account"]["status"] == "archived"

    missing = client.post("/vault/accounts/does-not-exist/resume")
    assert missing.status_code == 404
    assert "Unknown account" in missing.json()["detail"]

    calls = client.get("/vault/calls?limit=15&provider=anthropic")
    assert calls.status_code == 200
    assert calls.json()["calls"][0]["limit_seen"] == 15

    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    offline = client.get("/vault/accounts")
    assert offline.status_code == 503
