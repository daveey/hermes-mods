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
                ident_payload: dict[str, Any] = {"id": "card_sess_t_takeover_1"}
                if body.get("cwd") and not mode.get("ignore_cwd"):
                    ident_payload["cwd"] = body["cwd"]
                sess_payload: dict[str, Any] = {"identity": ident_payload, "flags": {"hidden": False}}
                raw = json.dumps({
                    "ok": True,
                    "card_id": "t_takeover_1",
                    "worker_session_id": "card_sess_t_takeover_1",
                    "wip_branch": mode.get("wip_branch", "wip/t_takeover_1"),
                    "repo_url": mode.get("repo_url", ""),
                    "session": sess_payload,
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

        # 2. Fallback to /v1/state/actions when dedicated route returns 404 preserves cwd (and detects legacy server ignoring cwd)
        mode["404_dedicated"] = True
        res2 = client.open_working_session(card_id="t_takeover_1", cwd="/tmp/wt-fallback")
        assert res2["ok"] is True
        assert calls[-1][0] == "/v1/state/actions"
        assert calls[-1][1]["action"] == "open_working_session"
        assert calls[-1][1]["cwd"] == "/tmp/wt-fallback"
        assert res2["cwd_bound"] is True

        mode["ignore_cwd"] = True
        res2_legacy = client.open_working_session(card_id="t_takeover_1", cwd="/tmp/wt-ignored")
        assert res2_legacy["cwd_bound"] is False
        mode["ignore_cwd"] = False

        # 2b. Full aurora_asks.to_panel_request -> model.ask() projection propagates worker_session_id, wip_branch, and open_working_session action
        model_mod = _load("_sp_model_ws", "model.py")
        norm_req = aa.to_panel_request(
            {
                "id": "ask_ws_1",
                "card_id": "t_takeover_1",
                "session_id": "project_inbox_babybear",
                "worker_session_id": "card_sess_t_takeover_1",
                "ask_kind": "decision",
                "state": "open",
                "question": "Pick threshold?",
                "situation": "Evaluated 140 clips on wip branch.",
                "tried": "Grid search.",
                "why_human": "Recall vs false wake.",
                "choices": [{"id": "c1", "label": "Use 0.62"}],
                "context": {
                    "worker_session_id": "card_sess_t_takeover_1",
                    "wip_branch": "wip/t_takeover_1",
                    "wip_commit_sha": "deadbeef1234",
                },
            },
            session_id="project_inbox_babybear",
            card={"id": "t_takeover_1", "lane": "babybear"},
        )
        ask_row = model_mod.ask(
            {"id": "t_takeover_1", "kind": "card", "source": "aurora", "gateway": "aurora", "profile": "default", "title": "Tune wake"},
            norm_req,
        )
        assert ask_row["worker_session_id"] == "card_sess_t_takeover_1"
        assert ask_row["wip_branch"] == "wip/t_takeover_1"
        ws_actions = [a for a in ask_row["actions"] if a.get("kind") == "open_working_session"]
        assert len(ws_actions) == 1
        assert ws_actions[0]["target"]["id"] == "t_takeover_1"
        assert ws_actions[0]["target"]["session"] == "card_sess_t_takeover_1"
        assert ws_actions[0]["target"]["wip_branch"] == "wip/t_takeover_1"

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

        # 4. Same basename under ~/code/<slug> with DIFFERENT owner origin must NOT be hijacked
        code_dir = tmp_path / "code" / "shared-name"
        code_dir.mkdir(parents=True)
        subprocess.run(["git", "-C", str(code_dir), "init", "--initial-branch=main"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(code_dir), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(code_dir), "config", "user.email", "t@e.com"], check=True)
        subprocess.run(
            ["git", "-C", str(code_dir), "remote", "add", "origin", "https://github.com/other-owner/shared-name.git"],
            check=True,
        )
        (code_dir / "wrong.py").write_text("wrong = 1\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(code_dir), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(code_dir), "commit", "-m", "init"], check=True, capture_output=True)

        mode["repo_url"] = "git@github.com:owner-a/shared-name.git"
        mode["wip_branch"] = ""
        resp_mismatch = tc.post("/open-working-session", json={"cardId": "t_mismatch_owner"})
        assert resp_mismatch.status_code == 200, resp_mismatch.text
        mismatch_data = resp_mismatch.json()
        assert mismatch_data["takeover_worktree_path"] is None
        assert mismatch_data["cwd"] is None
        assert mismatch_data["cwd_bound"] is False
        assert mismatch_data["takeover_error"] and "does not match" in mismatch_data["takeover_error"]

        mode["repo_url"] = "git@github.com:owner-a/missing-local-checkout.git"
        resp_missing = tc.post("/open-working-session", json={"cardId": "t_missing_checkout"})
        assert resp_missing.status_code == 200, resp_missing.text
        missing_data = resp_missing.json()
        assert missing_data["cwd_bound"] is False
        assert missing_data["takeover_error"] and "no local checkout" in missing_data["takeover_error"]

        # Matching remote identity for the SAME owner/repo succeeds without hanging on prompts
        local_origin = tmp_path / "owner-a" / "shared-name.git"
        subprocess.run(["git", "init", "--bare", "--initial-branch=main", str(local_origin)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(code_dir), "remote", "set-url", "origin", str(local_origin)], check=True)
        subprocess.run(["git", "-C", str(code_dir), "push", "origin", "main"], check=True, capture_output=True)
        mode["repo_url"] = f"file://{local_origin}"
        resp_match = tc.post("/open-working-session", json={"cardId": "t_match_owner"})
        assert resp_match.status_code == 200, resp_match.text
        match_data = resp_match.json()
        assert papi._normalize_git_remote_identity("git@github.com:Owner-A/shared-name.git") == papi._normalize_git_remote_identity("https://github.com/owner-a/shared-name")
        assert papi._normalize_git_remote_identity("ssh://git@git.example:2222/org/repo.git") != papi._normalize_git_remote_identity("ssh://git@git.example:2223/org/repo.git")
        assert papi._normalize_git_remote_identity("ssh://git@git.example/org/Repo.git") != papi._normalize_git_remote_identity("ssh://git@git.example/org/repo.git")
        assert papi._normalize_git_remote_identity("file:///tmp/repos/widget.git") != papi._normalize_git_remote_identity("file:///tmp/repos/widget")
        assert papi._normalize_git_remote_identity("git@git.example:org/repo.git") != papi._normalize_git_remote_identity("ssh://git@git.example/org/repo.git")
        assert papi._normalize_git_remote_identity("alice@git.example:repo.git") != papi._normalize_git_remote_identity("bob@git.example:repo.git")
        assert papi._normalize_git_remote_identity("ssh://alice@git.example/org/repo.git") != papi._normalize_git_remote_identity("ssh://bob@git.example/org/repo.git")
        assert papi._repo_slug_from_remote_url("https://example.org/org/repo.git?auth=PLACEHOLDER#frag") == "repo"
        assert papi._repo_slug_from_remote_url("git@host.example:repo.git") == "repo"
        assert papi._repo_slug_from_remote_url("git@github.com:softmax-universe/babybear.git") == "babybear"
        assert papi._normalize_git_remote_identity("https://example.invalid:badport/org/repo.git") == ""
        assert papi._sanitize_remote_url_for_display("https://[invalid-ipv6/org/repo.git") == "<redacted-url>"

        # 5. Outer takeover timeout kills both plugins/session-panel/takeover.py and any descendant process in its process group
        marker_pid_file = tmp_path / "descendant.pid"
        slow_origin = tmp_path / "slow-origin"
        slow_origin.write_text("#!/bin/sh\necho $$ > " + str(marker_pid_file) + "\nexec sleep 30\n", encoding="utf-8")
        slow_origin.chmod(0o755)
        monkeypatch.setenv("GIT_SSH_COMMAND", str(slow_origin))
        subprocess.run(["git", "-C", str(code_dir), "remote", "set-url", "origin", "ssh://git@127.0.0.1:2222/owner-a/shared-name.git"], check=True)
        wt_timeout, err_timeout = papi._try_materialize_takeover_worktree(
            "t_timeout_pg",
            repo_path=str(code_dir),
            wip_branch="wip/t_timeout_pg",
            timeout_s=1.5,
        )
        assert wt_timeout is None
        assert err_timeout and "timed out" in err_timeout
        assert marker_pid_file.is_file(), "git fetch must spawn slow_origin and write descendant PID before timeout"
        import os as _os
        import time as _time
        desc_pid = int(marker_pid_file.read_text(encoding="utf-8").strip())
        for _ in range(20):
            try:
                _os.kill(desc_pid, 0)
                _time.sleep(0.05)
            except ProcessLookupError:
                break
        else:
            raise AssertionError(f"Descendant process {desc_pid} survived outer takeover timeout!")
        monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
        assert match_data["cwd"] and Path(match_data["cwd"]).is_dir()
        assert (Path(match_data["cwd"]) / "wrong.py").is_file()
    finally:
        server.shutdown()
