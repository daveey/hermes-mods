"""F1–F5 corrective response and reviewed execution binding tests for push-guard.

Denies both sqlite3.connect and _sqlite3.connect before importing product modules.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import sqlite3
import _sqlite3
import types

import pytest

_ORIG_SQLITE = sqlite3.connect
_ORIG_CSQLITE = _sqlite3.connect


def _deny_sql(*args, **kwargs):
    raise AssertionError("SQL is forbidden in push-guard F1-F5 tests")


def _load(name: str, filename: str):
    path = Path(__file__).resolve().with_name(filename)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sqlite3.connect = _deny_sql
_sqlite3.connect = _deny_sql
try:
    land = _load("pg_land_f1_f5", "land.py")
    plugin = _load("pg_init_f1_f5", "__init__.py")
finally:
    sqlite3.connect = _ORIG_SQLITE
    _sqlite3.connect = _ORIG_CSQLITE

HEAD = "a" * 40
DONE = 1767312000  # 2026-01-02T00:00:00Z
MARKER = land.REVIEW_REPLY_MARKER


@pytest.fixture(autouse=True)
def sql_fence(monkeypatch):
    monkeypatch.setattr(sqlite3, "connect", _deny_sql)
    monkeypatch.setattr(_sqlite3, "connect", _deny_sql)


class FakeGitHub:
    def __init__(self, *, reviews=None, comments=None):
        self.pr = {
            "number": 7, "state": "open", "draft": False, "merged": False,
            "head": {"sha": HEAD, "ref": "topic"},
            "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": land.REPO}},
            "user": {"login": "author"},
        }
        self.runs = [{
            "id": 1, "name": "tests", "head_sha": HEAD, "app": {"id": 9},
            "check_suite": {"id": 101}, "status": "completed", "conclusion": "success",
        }]
        self.statuses = []
        self.reviews = reviews if reviews is not None else [{
            "id": 1, "state": "APPROVED", "commit_id": HEAD,
            "user": {"login": "reviewer", "type": "User"},
            "submitted_at": "2026-01-02T00:00:00Z", "body": "",
        }]
        self.comments = comments if comments is not None else []
        self.writes = []

    def __call__(self, *args):
        endpoint = args[1]
        if "--method" in args:
            self.writes.append(args)
            self.pr["merged"] = True
            self.pr["state"] = "closed"
            return {"merged": True}
        if "/issues/7/comments?" in endpoint:
            return list(self.comments)
        if "/pulls/7/reviews?" in endpoint:
            return list(self.reviews)
        if endpoint.endswith("/pulls/7"):
            return dict(self.pr)
        if "/rules/branches/" in endpoint:
            return []
        if "/branches/main" in endpoint:
            return {"protection": {"required_status_checks": {"contexts": [], "checks": []}}}
        if "/check-runs?" in endpoint:
            return {"check_runs": list(self.runs)}
        if "/statuses?" in endpoint:
            return list(self.statuses)
        if endpoint == "graphql":
            return {"data": {"repository": {"pullRequest": {"reviewThreads": {
                "nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None},
            }}}}}
        if endpoint == "user":
            return {"login": "lander"}
        raise AssertionError(args)


def _write_validator(tmp_path: Path, body: str, *, rel: str = ".hermes/lib/core-tools/hermes-core-wt-land",
                     mode: int = 0o600) -> tuple[Path, str]:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = body.encode("utf-8")
    path.write_bytes(raw)
    path.chmod(mode)
    return path, hashlib.sha256(raw).hexdigest()


_GOOD_VALIDATOR = f"""
def review_gate(reader, repo, pr, head, branch, base, task, **kw):
    return {{
        'verdict': 'approve',
        'reviewed_sha': head,
        'reviewed_pr': f'https://github.com/{{repo}}/pull/{{pr["number"]}}',
        'completed_at': {DONE},
        'non_blocking': [],
    }}

def review_reply_guard(reader, repo, pr, receipt, text):
    return (None, '')
"""


# --- F1: Validator custody, digest binding, no mutable checkout fallback ---


def test_f1_rejects_world_writable_validator(tmp_path, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: tmp_path)
    _write_validator(tmp_path, _GOOD_VALIDATOR, mode=0o666)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="custody|permissions|unsafe"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


def test_f1_rejects_validator_digest_mismatch_and_accepts_pinned_match(tmp_path, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: tmp_path)
    _, digest = _write_validator(tmp_path, _GOOD_VALIDATOR, mode=0o600)
    api = FakeGitHub(reviews=[])
    monkeypatch.setenv("PUSH_GUARD_VALIDATOR_SHA256", "0" * 64)
    with pytest.raises(land.Refused, match="digest|SHA-256|mismatch"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes

    monkeypatch.setenv("PUSH_GUARD_VALIDATOR_SHA256", digest)
    res = land.land(7, HEAD, "review", "implementation", read=api)
    assert res["merged"] is True
    assert res["review"]["validator_sha256"] == digest


def test_f1_rejects_unpinned_mutable_checkout_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("PUSH_GUARD_VALIDATOR_SHA256", raising=False)
    _write_validator(tmp_path, _GOOD_VALIDATOR, rel="code/hermes/home/bin/hermes-core-wt-land", mode=0o600)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="unavailable|mutable|pinned"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


# --- F2: Hot-reload content-digest detection (same-mtime/same-size) & activation binding ---


def test_f2_detects_same_stamp_same_size_edit_and_enforces_activation_digest(tmp_path, monkeypatch):
    gpath = tmp_path / "guard.py"
    v1 = b"SENTINEL = 'v1'\ndef check_run_cancel(c): return None\ndef check_shell(c, w): return None\ndef message(w): return w\n"
    v2 = b"SENTINEL = 'v2'\ndef check_run_cancel(c): return None\ndef check_shell(c, w): return None\ndef message(w): return w\n"
    assert len(v1) == len(v2)
    gpath.write_bytes(v1)
    gpath.chmod(0o600)
    st = gpath.stat()
    d1 = hashlib.sha256(v1).hexdigest()
    d2 = hashlib.sha256(v2).hexdigest()

    monkeypatch.setattr(plugin, "_decision_path", gpath)
    monkeypatch.delenv("PUSH_GUARD_ACTIVATION_SHA256", raising=False)
    plugin._decision_seen = None
    plugin._refresh_decisions()
    assert plugin.guard.SENTINEL == "v1"

    # Rewrite with IDENTICAL length and IDENTICAL mtime_ns -> F2 MUST detect the content change!
    gpath.write_bytes(v2)
    os.utime(gpath, ns=(st.st_atime_ns, st.st_mtime_ns))
    plugin._refresh_decisions()
    assert plugin.guard.SENTINEL == "v2"

    # Activation digest mismatch keeps last-good guard (v2) and refuses tampered bytes!
    monkeypatch.setenv("PUSH_GUARD_ACTIVATION_SHA256", d2)
    v3 = b"SENTINEL = 'v3'\ndef check_run_cancel(c): return None\ndef check_shell(c, w): return None\ndef message(w): return w\n"
    gpath.write_bytes(v3)
    os.utime(gpath, ns=(st.st_atime_ns, st.st_mtime_ns))
    plugin._refresh_decisions()
    assert plugin.guard.SENTINEL == "v2"  # refused v3, kept last-good v2

    # Valid pinned digest reloads cleanly.
    monkeypatch.setenv("PUSH_GUARD_ACTIVATION_SHA256", d1)
    gpath.write_bytes(v1)
    plugin._refresh_decisions()
    assert plugin.guard.SENTINEL == "v1"


# --- F3: GitHub approval path checks APPROVED + COMMENTED (human & bot) review bodies ---


def test_f3_github_approval_enforces_review_body_points_for_human_and_bot_comments():
    # Approved review with non-blocking body point, no reply -> MUST refuse!
    api = FakeGitHub(reviews=[{
        "id": 10, "state": "APPROVED", "commit_id": HEAD,
        "user": {"login": "reviewer", "type": "User"},
        "submitted_at": "2026-01-02T00:00:00Z",
        "body": "LGTM overall.\n- Nit (non-blocking): tighten timeout validation in worker_pool",
    }])
    with pytest.raises(land.Refused, match="Unanswered review"):
        land.land(7, HEAD, read=api)
    assert not api.writes

    # Answering the point with a substantive disposition after the review allows landing.
    api.comments = [{
        "id": 20, "user": {"login": "author", "type": "User"},
        "created_at": "2026-01-02T00:01:00Z",
        "body": f"{MARKER}\n- timeout validation in worker_pool: fixed in {HEAD}",
    }]
    assert land.land(7, HEAD, read=api)["merged"] is True

    # COMMENTED bot review body with actionable point also blocks GitHub-approved landing!
    api_bot = FakeGitHub(reviews=[
        {
            "id": 10, "state": "APPROVED", "commit_id": HEAD,
            "user": {"login": "reviewer", "type": "User"},
            "submitted_at": "2026-01-02T00:00:00Z", "body": "LGTM",
        },
        {
            "id": 11, "state": "COMMENTED", "commit_id": HEAD,
            "user": {"login": "codex-review[bot]", "type": "Bot"},
            "submitted_at": "2026-01-02T00:00:30Z",
            "body": "1. Non-blocking: handle empty cursor pagination in fetch_items",
        },
    ])
    with pytest.raises(land.Refused, match="Unanswered review"):
        land.land(7, HEAD, read=api_bot)
    assert not api_bot.writes


# --- F4: Missing or non-callable review_reply_guard MUST refuse (never silently allow) ---


@pytest.mark.parametrize("bad_guard", ["", "review_reply_guard = None\n", "review_reply_guard = 'not-callable'\n"])
def test_f4_missing_or_noncallable_review_reply_guard_refused(tmp_path, monkeypatch, bad_guard):
    monkeypatch.setattr(land.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("PUSH_GUARD_VALIDATOR_SHA256", raising=False)
    src = f"""
def review_gate(reader, repo, pr, head, branch, base, task, **kw):
    return {{
        'verdict': 'approve',
        'reviewed_sha': head,
        'reviewed_pr': f'https://github.com/{{repo}}/pull/{{pr["number"]}}',
        'completed_at': {DONE},
        'non_blocking': [],
    }}
{bad_guard}
"""
    _write_validator(tmp_path, src, mode=0o600)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="review_reply_guard"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


# --- F5: Single unrelated marked comment cannot satisfy multiple points ---


def test_f5_unrelated_marked_comment_or_partial_answer_refused_and_full_per_point_allowed():
    receipt = {
        "completed_at": DONE,
        "non_blocking": [
            "Nit: rename timeout_sec helper in queue_worker",
            "Suggestion: document retry_backoff upper bound in README",
        ],
    }
    # Case 1: single unrelated marked comment -> MUST refuse!
    api = FakeGitHub(comments=[{
        "id": 1, "user": {"login": "author", "type": "User"},
        "created_at": "2026-01-02T00:01:00Z",
        "body": f"{MARKER}\nThanks for the review!",
    }])
    with pytest.raises(land.Refused, match="Unanswered review points"):
        land.points_answered(api, 7, receipt, land.REPO)

    # Case 2: marked comment answers only point 1, ignores point 2 -> MUST refuse!
    api.comments = [{
        "id": 2, "user": {"login": "author", "type": "User"},
        "created_at": "2026-01-02T00:01:00Z",
        "body": f"{MARKER}\n- rename timeout_sec helper in queue_worker: fixed in {HEAD}",
    }]
    with pytest.raises(land.Refused, match="Unanswered review points"):
        land.points_answered(api, 7, receipt, land.REPO)

    # Case 3: substantive per-point disposition for BOTH points -> PASSES!
    api.comments = [{
        "id": 3, "user": {"login": "author", "type": "User"},
        "created_at": "2026-01-02T00:01:00Z",
        "body": (
            f"{MARKER}\n"
            f"1. rename timeout_sec helper in queue_worker: fixed in {HEAD}\n"
            "2. document retry_backoff upper bound in README: follow-up t_01a2299999999999"
        ),
    }]
    land.points_answered(api, 7, receipt, land.REPO)
