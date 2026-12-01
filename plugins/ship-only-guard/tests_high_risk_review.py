"""Unit tests for high-risk-only review policy in ship-only-guard/guard.py."""

from __future__ import annotations

import pytest
from tests_state import APPROVAL, CMD, IDENTICAL, SHA, check, g, payload, probe


@pytest.fixture(autouse=True)
def _no_land_turn(monkeypatch):
    monkeypatch.setattr(g, "_live_turns", lambda *a: [])
    monkeypatch.setattr(g, "_turn_acquire", lambda *a: "")


@pytest.mark.parametrize("path,expected_cat", [
    ("home/scripts/auth_oauth.py", "security-auth"),
    ("home/bin/token-broker", "security-auth"),
    ("home/config/secrets.yaml", "security-auth"),
    ("home/scripts/kms_signing.py", "security-auth"),
    ("src/AuthProvider.tsx", "security-auth"),
    ("src/AuthenticationService.ts", "security-auth"),
    ("src/AuthorizationPolicy.ts", "security-auth"),
    ("home/scripts/billing_budget.py", "money-spend"),
    ("src/BillingManager.ts", "money-spend"),
    ("home/scripts/gpu_rentals.py", "money-spend"),
    ("home/scripts/pricing_quota.py", "money-spend"),
    ("db/migrations/001_init.sql", "db-schema"),
    ("home/scripts/aurora_schema.py", "db-schema"),
    ("home/scripts/db_cutover.py", "db-schema"),
    (".github/workflows/ci.yml", "deploy-infra"),
    ("hosts/mini-1/bb-tuner/feed.py", "deploy-infra"),
    ("hermes-sync", "deploy-infra"),
    ("home/scripts/update_core.py", "deploy-infra"),
    ("deploy/hub.yml", "deploy-infra"),
    ("infra/main.tf", "deploy-infra"),
    ("systemd/hermes.service", "deploy-infra"),
    ("launchd/com.hermes.sync.plist", "deploy-infra"),
    ("scripts/ci/test.sh", "deploy-infra"),
    ("plugins/ship-only-guard/guard.py", "policy-guards"),
    ("plugins/push-guard/land.py", "policy-guards"),
    ("plugins/live-checkout-guard/guard.py", "policy-guards"),
    ("home/bin/hermes-core-wt-land", "policy-guards"),
    ("hermes_cli/kanban_selfwork_risk.py", "policy-guards"),
    (".githooks/pre-commit", "policy-guards"),
])
def test_high_risk_state_pr_without_approval_refused(monkeypatch, path, expected_cat):
    probe(monkeypatch, payload(reviews=[], comments=[], files=[{"path": path}]))
    why = check()
    assert why and "no approval of its exact head" in why
    assert f"{expected_cat}:{path}" in why


@pytest.mark.parametrize("files", [
    [{"path": "docs/notes.md"}],
    [{"path": "home/scripts/format_digest.py"}, {"path": "tests/test_format_digest.py"}],
    [{"path": "home/skills/productivity/daily-note/SKILL.md"}],
    [{"path": "ui/components/StatusBadge.tsx"}],
    [{"path": "src/author_profile.py"}, {"path": "src/token_counter.py"}],
])
def test_routine_green_state_pr_waives_approval_requirement(monkeypatch, files):
    probe(monkeypatch, payload(reviews=[], comments=[], files=files), IDENTICAL)
    assert check() is None


def test_routine_state_pr_still_refuses_when_ci_red(monkeypatch):
    probe(monkeypatch, payload(
        reviews=[], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
        statusCheckRollup=[{"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}],
    ))
    why = check()
    assert why and "not green" in why


def test_routine_state_pr_still_refuses_blocking_verdict(monkeypatch):
    blocking = {
        "id": "PRR_block", "author": {"login": "you"}, "authorAssociation": "MEMBER",
        "state": "COMMENTED", "submittedAt": "2026-11-13T15:00:00Z",
        "commit": {"oid": SHA}, "body": "VERDICT: REQUEST_CHANGES — fix edge case",
    }
    probe(monkeypatch, payload(
        reviews=[blocking], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why = check()
    assert why and "latest exact-head verdict requests changes" in why


def test_routine_state_pr_still_refuses_unanswered_review_nits(monkeypatch):
    nit_review = {
        "id": "PRR_kwDOVDjH788AAAABXz5FqA", "author": {"login": "you"}, "authorAssociation": "MEMBER",
        "state": "COMMENTED", "submittedAt": "2026-11-13T15:00:00Z",
        "commit": {"oid": SHA}, "body": "Nit (non-blocking): clarify variable name.",
    }
    probe(monkeypatch, payload(
        reviews=[nit_review], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why = check()
    assert why and "non-blocking points with no later reply" in why


def test_high_risk_state_pr_with_exact_head_approval_allowed(monkeypatch):
    probe(monkeypatch, payload(
        reviews=[APPROVAL], comments=[],
        files=[{"path": "home/scripts/auth_oauth.py"}],
    ), IDENTICAL)
    assert check() is None


def test_fail_closed_on_missing_empty_or_capped_files_without_approval(monkeypatch):
    # Empty files
    probe(monkeypatch, payload(reviews=[], comments=[], files=[]))
    why_empty = check()
    assert why_empty and "no approval of its exact head" in why_empty

    # Capped (100 files) — possibly truncated
    probe(monkeypatch, payload(reviews=[], comments=[], files=[{"path": f"docs/f{i}.md"} for i in range(100)]))
    why_cap = check()
    assert why_cap and "no approval of its exact head" in why_cap
    assert "reached cap" in why_cap

    # Direct classifier checks
    assert g.classify_pr_risk(None)["high_risk"] is True
    assert g.classify_pr_risk([{"path": "../secret.txt"}])["high_risk"] is True
    assert g.classify_pr_risk([{"path": "docs/a.md"}], cap=1)["high_risk"] is True
    # Routine controls for camelCase / author
    assert g.classify_pr_risk([{"path": "src/author.py"}, {"path": "src/AuthorBio.tsx"}])["high_risk"] is False


def test_routine_state_pr_refuses_active_changes_requested_from_earlier_commit(monkeypatch):
    earlier_sha = "b" * 40
    prior_block = {
        "id": "PRR_prior_block", "author": {"login": "reviewer"}, "authorAssociation": "MEMBER",
        "state": "CHANGES_REQUESTED", "submittedAt": "2026-11-13T15:00:00Z",
        "commit": {"oid": earlier_sha}, "body": "Please fix the edge case.",
    }
    probe(monkeypatch, payload(
        reviews=[prior_block], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why = check()
    assert why and "earlier review/verdict requested changes" in why

    # Prior blocking comment verdict on an earlier commit also blocks routine waiver
    prior_comment_block = {
        "id": "IC_prior_block", "author": {"login": "reviewer"}, "authorAssociation": "MEMBER",
        "createdAt": "2026-11-13T15:00:00Z",
        "body": f"Review at {earlier_sha}\n\nVERDICT: REQUEST_CHANGES",
    }
    probe(monkeypatch, payload(
        reviews=[], comments=[prior_comment_block],
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why_c = check()
    assert why_c and "earlier review/verdict requested changes" in why_c

    # Once superseded by an exact-head approval, it lands
    probe(monkeypatch, payload(
        reviews=[prior_block, APPROVAL], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
    ), IDENTICAL)
    assert check() is None

    # Unreadable timestamp or >=100 reviews/comments fails closed
    bad_ts = dict(prior_block, submittedAt=None)
    probe(monkeypatch, payload(
        reviews=[bad_ts], comments=[],
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why_ts = check()
    assert why_ts and "no readable timestamp" in why_ts

    capped = [{"id": f"IC_{i}", "author": {"login": "u"}, "authorAssociation": "MEMBER",
               "createdAt": "2026-11-13T15:00:00Z", "body": "ok"} for i in range(100)]
    probe(monkeypatch, payload(
        reviews=[], comments=capped,
        files=[{"path": "home/scripts/format_digest.py"}],
    ))
    why_cap = check()
    assert why_cap and "100-entry cap" in why_cap


def test_peer_eligibility_consistent_with_routine_waiver(monkeypatch):
    monkeypatch.setattr(g, "_now", lambda: 1000.0)
    rec = {"pr": 99, "head": "b" * 40, "acquired": 950.0, "expires": 2000.0, "files": ["home/scripts/format_digest.py"]}
    routine_data = {
        "headRefOid": SHA, "reviews": [], "comments": [],
        "files": [{"path": "home/scripts/format_digest.py"}],
    }
    # Routine peer whose head moved with no blocking review still holds its turn (matches _turn_yielded_uncached == False)
    assert g.peer_eligibility(rec, routine_data) is True

    # High-risk peer whose head moved with no earlier approval yields (False)
    high_risk_data = {
        "headRefOid": SHA, "reviews": [], "comments": [],
        "files": [{"path": "home/scripts/auth_oauth.py"}],
    }
    assert g.peer_eligibility(rec, high_risk_data) is False

    # Routine peer with active earlier CHANGES_REQUESTED yields (False)
    blocked_routine = {
        "headRefOid": SHA,
        "reviews": [{"id": "PRR_1", "author": {"login": "r"}, "authorAssociation": "MEMBER",
                     "state": "CHANGES_REQUESTED", "submittedAt": "2026-11-13T15:00:00Z",
                     "commit": {"oid": "b" * 40}, "body": "fix"}],
        "comments": [],
        "files": [{"path": "home/scripts/format_digest.py"}],
    }
    assert g.peer_eligibility(rec, blocked_routine) is False

