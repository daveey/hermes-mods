"""Tests for working-session ask projection, structured brief synthesis, and open_working_session actions."""
from __future__ import annotations

import http.server
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    path = PANEL_ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_to_panel_request_projects_working_session_and_structured_brief() -> None:
    aa = _load("_sp_aurora_asks_ws", "aurora_asks.py")
    brief_mod = _load("_sp_brief_ws", "brief.py")

    raw_ask = {
        "id": "ask_ws_001",
        "session_id": "project_inbox_babybear",
        "card_id": "t_bb_42",
        "worker_session_id": "card_sess_t_bb_42",
        "title": "Wake-word threshold trade-off",
        "question": "Keep wake threshold at 0.62 or raise to 0.70?",
        "ask_kind": "decision",
        "situation": "Replay benchmark shows 2 false wakes on TV audio.",
        "tried": "Evaluated thresholds 0.58..0.72 across 140 household clips.",
        "why_human": "Raising to 0.70 drops quiet-speech recall by 2.8%.",
        "if_skipped": "Card remains parked on wip/t_bb_42.",
        "recommended_choice_id": "opt_a",
        "choices": [
            {"id": "opt_a", "label": "Post-ASR filter at 0.62", "consequence": "0 false wakes, +35ms latency", "recommended": True},
            {"id": "opt_b", "label": "Raise threshold to 0.70", "consequence": "0ms latency, -2.8% quiet recall"},
        ],
        "context": {
            "wip_branch": "wip/t_bb_42",
            "wip_commit_sha": "abcdef1234567890abcdef1234567890abcdef12",
        },
        "state": "open",
    }
    req = aa.to_panel_request(raw_ask, session_id="project_inbox_babybear", card={"id": "t_bb_42", "lane": "babybear"})

    assert req["worker_session_id"] == "card_sess_t_bb_42"
    assert req["wip_branch"] == "wip/t_bb_42"
    assert "open_working_session" in req["available_actions"]
    assert "**Situation**" in req["scope"]["markdown"]
    assert "**What was tried**" in req["scope"]["markdown"]
    assert "**Why human decision is needed**" in req["scope"]["markdown"]
    assert "`card_sess_t_bb_42`" in req["scope"]["markdown"]
    assert "`wip/t_bb_42`" in req["scope"]["markdown"]
    assert any(ref.get("type") == "working_session" and ref.get("id") == "card_sess_t_bb_42" for ref in req["scope"]["sourceRefs"])

    projected = brief_mod.project_brief(req, {}, req["title"])
    assert projected["worker_session_id"] == "card_sess_t_bb_42"
    assert projected["wip_branch"] == "wip/t_bb_42"


def test_open_working_session_client_fallback_and_plugin_api_takeover(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    mode = {"404_dedicated": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            calls.append((self.path, body))
            if self.path.endswith("/open-working-session") and mode["404_dedicated"]:
                raw = json.dumps({"detail": "Not Found"}).encode("utf-8")
                self.send_response(404)
            else:
                raw = json.dumps({
                    "ok": True,
                    "card_id": "t_takeover_1",
                    "worker_session_id": "card_sess_t_takeover_1",
                    "wip_branch": "wip/t_takeover_1",
                    "session": {"id": "card_sess_t_takeover_1", "hidden": False},
                }).encode("utf-8")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    cp_url = f"http://127.0.0.1:{server.server_port}"

    try:
        aa = _load("_sp_aurora_asks_ws2", "aurora_asks.py")
        env = {
            "HERMES_AURORA_PRIMARY": "1",
            "HERMES_CONTROL_PLANE_URL": cp_url,
            "HERMES_CONTROL_PLANE_TOKEN": "tok",
        }
        client = aa.AuroraAsksClient(env=env, home=tmp_path)

        # 1. Dedicated endpoint happy path
        res1 = client.open_working_session(card_id="card:t_takeover_1", cwd="/tmp/wt1")
        assert res1["worker_session_id"] == "card_sess_t_takeover_1"
        assert calls[-1][0] == "/v1/cards/t_takeover_1/open-working-session"
        assert calls[-1][1]["cwd"] == "/tmp/wt1"

        # 2. Fallback to /v1/state/actions when dedicated route returns 404
        mode["404_dedicated"] = True
        res2 = client.open_working_session(card_id="t_takeover_1")
        assert res2["ok"] is True
        assert calls[-1][0] == "/v1/state/actions"
        assert calls[-1][1]["action"] == "open_working_session"

        # 3. plugin_api /open-working-session with real local git repo takeover
        mode["404_dedicated"] = False
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "--initial-branch=main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.com"], check=True)
        (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
        monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", cp_url)
        monkeypatch.setenv("HERMES_CONTROL_PLANE_TOKEN", "tok")

        papi = _load("_sp_plugin_api_ws", "dashboard/plugin_api.py")
        app = FastAPI()
        app.include_router(papi.router)
        tc = TestClient(app)

        resp = tc.post(
            "/open-working-session",
            json={"cardId": "t_takeover_1", "repoPath": str(repo)},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["ok"] is True
        assert data["worker_session_id"] == "card_sess_t_takeover_1"
        assert data["cwd"] and Path(data["cwd"]).is_dir()
        assert (Path(data["cwd"]) / "app.py").is_file()
    finally:
        server.shutdown()
