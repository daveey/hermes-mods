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
from validator_fixtures import safe_validator_home, secure_validator_path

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
        self.files = [{"filename": "plugins/push-guard/land.py"}]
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
        if "/pulls/7/files?" in endpoint:
            return list(self.files)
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


def _write_validator(safe_validator_home: Path, body: str, *, rel: str = ".hermes/lib/core-tools/hermes-core-wt-land",
                     mode: int = 0o600) -> tuple[Path, str]:
    path = safe_validator_home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = body.encode("utf-8")
    path.write_bytes(raw)
    secure_validator_path(path, safe_validator_home)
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


def test_f1_rejects_world_writable_validator(safe_validator_home, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    _write_validator(safe_validator_home, _GOOD_VALIDATOR, mode=0o666)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="custody|permissions|unsafe"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


def test_f1_rejects_validator_digest_mismatch_and_accepts_pinned_match(safe_validator_home, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    _, digest = _write_validator(safe_validator_home, _GOOD_VALIDATOR, mode=0o600)
    api = FakeGitHub(reviews=[])
    monkeypatch.setenv("PUSH_GUARD_VALIDATOR_SHA256", "0" * 64)
    with pytest.raises(land.Refused, match="digest|SHA-256|mismatch"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes

    monkeypatch.setenv("PUSH_GUARD_VALIDATOR_SHA256", digest)
    res = land.land(7, HEAD, "review", "implementation", read=api)
    assert res["merged"] is True
    assert res["review"]["validator_sha256"] == digest


def test_f1_rejects_unpinned_mutable_checkout_fallback(safe_validator_home, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    monkeypatch.delenv("PUSH_GUARD_VALIDATOR_SHA256", raising=False)
    _write_validator(safe_validator_home, _GOOD_VALIDATOR, rel="code/hermes/home/bin/hermes-core-wt-land", mode=0o600)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="unavailable|mutable|pinned"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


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
        "body": f"{MARKER}\n- tighten timeout validation in worker_pool: fixed in {HEAD}",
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
def test_f4_missing_or_noncallable_review_reply_guard_refused(safe_validator_home, monkeypatch, bad_guard):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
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
    _write_validator(safe_validator_home, src, mode=0o600)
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


@pytest.mark.parametrize("mode", [0o775, 0o777])
def test_writable_ancestry_refuses_then_secure_ancestry_accepts(safe_validator_home, monkeypatch, mode):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    path, _ = _write_validator(safe_validator_home, _GOOD_VALIDATOR)
    path.parent.chmod(mode)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="writable validator parent"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes
    path.parent.chmod(0o700)
    assert land.land(7, HEAD, "review", "implementation", read=api)["merged"]


def test_checked_bytes_not_runpy_reread(safe_validator_home, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    source = "from __future__ import annotations\nfrom dataclasses import dataclass\n@dataclass\nclass Checked:\n    value: str = 'checked'\n" + _GOOD_VALIDATOR
    path, digest = _write_validator(safe_validator_home, source)
    original = land._exec_validator
    def swap_then_execute(checked, selected):
        path.write_text("raise AssertionError('unchecked path bytes executed')")
        return original(checked, selected)
    monkeypatch.setattr(land, "_exec_validator", swap_then_execute)
    def no_reread(*a, **k):
        raise AssertionError("runpy must not reread selected validator")
    monkeypatch.setattr(land.runpy, "run_path", no_reread)
    api = FakeGitHub(reviews=[])
    result = land.land(7, HEAD, "review", "implementation", read=api)
    assert result["review"]["validator_sha256"] == digest
    assert len(api.writes) == 1


@pytest.mark.parametrize("source", ["def invalid(:", "raise SystemExit(2)"])
def test_unloadable_validator_refuses_before_write(safe_validator_home, monkeypatch, source):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    _write_validator(safe_validator_home, source)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="failed to load"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


def test_pinned_checkout_fallback_and_symlink_refusal(safe_validator_home, monkeypatch):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    path, digest = _write_validator(safe_validator_home, _GOOD_VALIDATOR,
                                   rel="code/hermes/home/bin/hermes-core-wt-land")
    monkeypatch.setenv(land.VALIDATOR_SHA_ENV, digest)
    assert land.land(7, HEAD, "review", "implementation", read=FakeGitHub(reviews=[]))["merged"]
    installed = safe_validator_home / ".hermes/lib/core-tools/hermes-core-wt-land"
    installed.parent.mkdir(parents=True)
    installed.write_text("placeholder")
    secure_validator_path(installed, safe_validator_home)
    installed.unlink()
    installed.symlink_to(path)
    api = FakeGitHub(reviews=[])
    with pytest.raises(land.Refused, match="safely read"):
        land.land(7, HEAD, "review", "implementation", read=api)
    assert not api.writes


@pytest.mark.parametrize("case", ["no-helper", "unreadable-helper", "red-ci", "self-approval"])
def test_public_land_fail_closed_controls(safe_validator_home, monkeypatch, case):
    monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
    api = FakeGitHub(reviews=[] if "helper" in case else None)
    kwargs = {"review_task": "review", "implementation_task": "implementation"} if "helper" in case else {}
    if case == "unreadable-helper":
        path, _ = _write_validator(safe_validator_home, _GOOD_VALIDATOR)
        real_open = os.open
        def deny(selected, *a, **k):
            if selected == path:
                raise PermissionError("fixture unreadable")
            return real_open(selected, *a, **k)
        monkeypatch.setattr(land.os, "open", deny)
    elif case == "red-ci":
        api.runs[0]["conclusion"] = "failure"
    elif case == "self-approval":
        api.reviews[0]["user"]["login"] = "author"
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api, **kwargs)
    assert not api.writes


@pytest.mark.parametrize("coverage", ["unrelated", "partial", "complete", "ordinal-only"])
def test_review_body_coverage_through_public_land(coverage):
    api = FakeGitHub()
    api.reviews[0]["body"] = "- Nit: document timeout bounds\n- Nit: document retry bounds"
    body = {
        "unrelated": "declined: unrelated wording only",
        "partial": "document timeout bounds: fixed in " + HEAD,
        "complete": "document timeout bounds: fixed in " + HEAD + "\ndocument retry bounds: fixed in " + HEAD,
        "ordinal-only": "1. fixed in " + HEAD + "\n2. fixed in " + HEAD,
    }[coverage]
    api.comments = [{"user": {"login": "author", "type": "User"},
                     "created_at": "2026-01-03T00:00:00Z", "body": MARKER + "\n" + body}]
    if coverage == "complete":
        assert land.land(7, HEAD, read=api)["merged"]
    else:
        with pytest.raises(land.Refused, match="Unanswered review body"):
            land.land(7, HEAD, read=api)
        assert not api.writes


def test_actionable_bot_review_unreadable_timestamp_refuses():
    api = FakeGitHub()
    api.reviews.append({"state": "COMMENTED", "commit_id": HEAD,
                        "body": "- Nit: document retry bounds", "submitted_at": "unreadable",
                        "user": {"login": "review[bot]", "type": "Bot"}})
    with pytest.raises(land.Refused, match="unreadable submission time"):
        land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize("answered", [False, True])
def test_short_review_point_remains_answerable(answered):
    api = FakeGitHub()
    api.reviews[0]["body"] = "- Fix: CI"
    api.comments = [{"user": {"login": "author", "type": "User"},
                     "created_at": "2026-01-03T00:00:00Z",
                     "body": MARKER + "\n" + ("Fix: CI: fixed in " + HEAD if answered else "unrelated: fixed in " + HEAD)}]
    if answered:
        assert land.land(7, HEAD, read=api)["merged"]
    else:
        with pytest.raises(land.Refused, match="Unanswered review body"):
            land.land(7, HEAD, read=api)
        assert not api.writes


@pytest.mark.parametrize("route", ["github", "kanban"])
@pytest.mark.parametrize("body,held", [
    ("Non-blocking: none.", False),
    ("Non-blocking: n/a", False),
    ("Nits: none.", False),
    ("No non-blocking findings.", False),
    ("No blocking or non-blocking findings.", False),
    ("Nits: rename helper", True),
    ("- **Nits:** rename helper", True),
    ("Non-blocking: none.\n- One nit: rename helper", True),
    ("No test for the 404 path (non-blocking).", True),
    ("1.0 non-blocking findings: rename helper", True),
])
def test_review_label_and_clean_verdict_parity(safe_validator_home, monkeypatch, route, body, held):
    api = FakeGitHub()
    api.reviews[0]["body"] = body
    kwargs = {}
    if route == "kanban":
        monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
        _write_validator(safe_validator_home, _GOOD_VALIDATOR)
        kwargs = dict(review_task="review", implementation_task="implementation")
    if held:
        with pytest.raises(land.Refused, match="Unanswered review body"):
            land.land(7, HEAD, read=api, **kwargs)
        assert not api.writes
        points = [point for _, point in land.extract_review_body_points(api.reviews, HEAD)]
        api.comments = [{"user": {"login": "author", "type": "User"},
                         "created_at": "2026-01-03T00:00:00Z",
                         "body": MARKER + "\n" + "\n".join(p + ": fixed in " + HEAD for p in points)}]
    assert land.land(7, HEAD, read=api, **kwargs)["merged"]
    assert len(api.writes) == 1


@pytest.mark.parametrize("route", ["github", "kanban"])
def test_short_identifiers_cannot_cross_discharge(safe_validator_home, monkeypatch, route):
    api = FakeGitHub()
    api.reviews[0]["body"] = "- Nit: validate uid\n- Nit: validate gid"
    api.comments = [{"user": {"login": "author", "type": "User"},
                     "created_at": "2026-01-03T00:00:00Z",
                     "body": MARKER + "\nvalidate uid: fixed in " + HEAD}]
    kwargs = {}
    if route == "kanban":
        monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
        _write_validator(safe_validator_home, _GOOD_VALIDATOR)
        kwargs = dict(review_task="review", implementation_task="implementation")
    with pytest.raises(land.Refused, match="validate gid"):
        land.land(7, HEAD, read=api, **kwargs)
    assert not api.writes
    api.comments[0]["body"] += "\nvalidate gid: fixed in " + HEAD
    assert land.land(7, HEAD, read=api, **kwargs)["merged"]


@pytest.mark.parametrize("route", ["github", "kanban-body", "kanban-card"])
@pytest.mark.parametrize("reply", ["Nit: please", "unrelated"])
def test_common_word_only_point_needs_complete_quote(safe_validator_home, monkeypatch, route, reply):
    api = FakeGitHub()
    kwargs = {}
    if route != "kanban-card":
        api.reviews[0]["body"] = "Nit: please"
    if route.startswith("kanban"):
        monkeypatch.setattr(land.Path, "home", lambda: safe_validator_home)
        _write_validator(safe_validator_home, _GOOD_VALIDATOR)
        kwargs = dict(review_task="review", implementation_task="implementation")
        if route == "kanban-card":
            receipt = {"verdict": "approve", "reviewed_sha": HEAD,
                       "reviewed_pr": "https://github.com/" + land.REPO + "/pull/7",
                       "completed_at": DONE, "non_blocking": ["Nit: please"]}
            monkeypatch.setattr(land, "_exec_validator", lambda *_: {
                "review_gate": lambda *a, **k: receipt,
                "review_reply_guard": lambda *a, **k: (None, "")})
    api.comments = [{"user": {"login": "author", "type": "User"},
                     "created_at": "2026-01-03T00:00:00Z",
                     "body": MARKER + "\n" + reply + ": fixed in " + HEAD}]
    if reply == "unrelated":
        with pytest.raises(land.Refused, match="Unanswered"):
            land.land(7, HEAD, read=api, **kwargs)
        assert not api.writes
    else:
        assert land.land(7, HEAD, read=api, **kwargs)["merged"]
        assert len(api.writes) == 1
