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
    ("home/scripts/billing_budget.py", "money-spend"),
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
