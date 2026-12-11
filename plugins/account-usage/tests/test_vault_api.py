"""Tests for /vault/* proxy routes, strict validation, URL normalization, and secret scrubbing."""
from __future__ import annotations

import importlib.util
import json
import sys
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
    # Deliberately omit sys.modules registration to verify model_rebuild() works under by-path load.
    sys.modules.pop("account_usage_vault_api", None)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def vault_upstream():
    seen: list[tuple[str, str, dict | None, str]] = []
    state = {"redirect": None}
    accounts: dict[str, dict] = {
        "ant-1": {
            "id": "ant-1",
            "label": "max-1@example.com",
            "provider": "anthropic",
            "auth_kind": "oauth",
            "status": "active",
            "quota_snapshot": {"remaining_5h_pct": 82.0, "remaining_7d_pct": 64.0},
            "credentials": {"access_token": "MUST_NEVER_LEAK"},
            "Authorization": "Bearer hlm_case_insensitive_secret",
            "Id_Token": "eyJ_MUST_NEVER_LEAK",
        }
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: dict, extra_headers: dict | None = None):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.end_headers()
            self.wfile.write(raw)

        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            seen.append((method, self.path, body, self.headers.get("Authorization", "")))
            if state["redirect"]:
                self._send(302, {"redirect": True}, {"Location": state["redirect"]})
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if method == "GET" and path == "/admin/v1/accounts":
                self._send(200, {"accounts": list(accounts.values())})
                return
            if method == "POST" and path == "/admin/v1/accounts":
                if body and body.get("label") == "trigger-secret-error":
                    self._send(400, {"error": "Upstream rejected Bearer hlm_live_secret and sk-ant-api03-leak123 and AIzaSyLeak999"})
                    return
                rec = {
                    "id": body["id"],
                    "label": body.get("label") or body["id"],
                    "provider": body["provider"],
                    "auth_kind": body["auth_kind"],
                    "status": "active",
                    "Access_Token": "SECRET_ECHO_GUARD",
                }
                accounts[rec["id"]] = rec
                self._send(201, {"account": rec})
                return
            if path.startswith("/admin/v1/accounts/"):
                tail = path[len("/admin/v1/accounts/"):]
                raw_id, action = tail.rsplit("/", 1) if "/" in tail else (tail, "")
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
        yield url, seen, state
    finally:
        server.shutdown()
        server.server_close()


def test_vault_proxy_routes_validation_and_secret_scrubbing(api, monkeypatch, vault_upstream):
    url, seen, state = vault_upstream
    monkeypatch.setenv("HERMES_LLM_URL", f"{url}/v1")  # trailing /v1 normalized
    monkeypatch.setenv("HERMES_LLM_TOKEN", "hlm_admin_secret")

    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)

    assert client.get("/").json()["ok"] is True
    assert "vault_proxy" in client.get("/ping").json()["features"]
    for retired in ("/last", "/selection?session_id=s1", "/disabled", "/forecast"):
        assert client.get(retired).status_code in (404, 405), retired

    listed = client.get("/vault/accounts")
    assert listed.status_code == 200
    assert listed.json()["accounts"][0]["id"] == "ant-1"
    for forbidden in ("MUST_NEVER_LEAK", "hlm_case_insensitive_secret", "eyJ_MUST_NEVER_LEAK"):
        assert forbidden not in listed.text
    assert seen[-1][3] == "Bearer hlm_admin_secret"

    # Forbid base_url (SSRF) and unknown extra fields via strict Pydantic schema.
    ssrf = client.post("/vault/accounts", json={
        "id": "evil-1",
        "provider": "anthropic",
        "auth_kind": "api_key",
        "label": "evil",
        "base_url": "http://169.254.169.254/latest/meta-data",
        "credentials": {"api_key": "k"},
    })
    assert ssrf.status_code == 422

    # Forbid reserved/unsafe account IDs ('import-hermes', '.', '..', shell metacharacters).
    for bad_id in ("import-hermes", ".", "..", "bad$id"):
        res = client.post("/vault/accounts", json={
            "id": bad_id,
            "provider": "anthropic",
            "auth_kind": "api_key",
            "credentials": {"api_key": "k"},
        })
        assert res.status_code in (400, 422), bad_id
    assert client.post("/vault/accounts/import-hermes/pause", json={}).status_code == 400
    assert client.delete("/vault/accounts/bad%24id").status_code == 400
    assert client.post("/vault/accounts/ant-1/pause", json={"unexpected": 1}).status_code == 422

    # Error detail secret scrubbing.
    err_res = client.post("/vault/accounts", json={
        "id": "err-test",
        "provider": "anthropic",
        "auth_kind": "api_key",
        "label": "trigger-secret-error",
        "credentials": {"api_key": "k"},
    })
    assert err_res.status_code == 400
    for leaked in ("hlm_live_secret", "sk-ant-api03-leak123", "AIzaSyLeak999"):
        assert leaked not in err_res.text
    assert "[REDACTED]" in err_res.json()["detail"]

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

    calls = client.get("/vault/calls?limit=15&provider=anthropic")
    assert calls.status_code == 200
    assert calls.json()["calls"][0]["limit_seen"] == 15

    # Redirects are never followed with admin Bearer header.
    state["redirect"] = f"{url}/admin/v1/accounts"
    redir = client.get("/vault/accounts")
    assert redir.status_code in (502, 503)
    state["redirect"] = None

    # Invalid HERMES_LLM_URL fails closed with 503.
    monkeypatch.setenv("HERMES_LLM_URL", "ftp://127.0.0.1:8765")
    assert client.get("/vault/accounts").status_code == 503

    monkeypatch.setenv("HERMES_LLM_URL", "http://127.0.0.1:1")
    assert client.get("/vault/accounts").status_code == 503
