"""Unit tests for high-risk-only PR review policy in push-guard/land.py."""

from __future__ import annotations

import pytest
from tests_landing import GitHub, HEAD, land


@pytest.mark.parametrize("path,expected_cat", [
    # (a) Security / Auth / KMS / Secrets / Crypto / Signing / OAuth / Vault / Token Broker / Permissions
    ("services/auth/oauth_client.py", "security-auth"),
    ("lib/kms_signer.py", "security-auth"),
    ("config/secrets_vault.py", "security-auth"),
    ("home/bin/token-broker", "security-auth"),
    ("src/crypto/signing.py", "security-auth"),
    ("config/permissions.json", "security-auth"),
    ("app/.env.production", "security-auth"),
    ("certs/server.pem", "security-auth"),
    ("src/AuthProvider.tsx", "security-auth"),
    ("src/AuthenticationService.ts", "security-auth"),
    ("src/AuthorizationPolicy.ts", "security-auth"),
    # (b) Money / Spend / Billing / Budget / Cost / Pricing / Payment / Quota / Compute Rentals
    ("billing/budget_guard.py", "money-spend"),
    ("src/BillingManager.ts", "money-spend"),
    ("services/pricing/plan.py", "money-spend"),
    ("services/payment/stripe_hook.py", "money-spend"),
    ("infra_ops/quota_tracker.py", "money-spend"),
    ("compute/gpu_rentals.py", "money-spend"),
    ("analytics/spend_report.py", "money-spend"),
    ("ops/cost_monitor.py", "money-spend"),
    # (c) DB Schema / Cutover / Migrations / SQL DDL / Aurora Schema / Persistence Schema
    ("migrations/0042_add_users.sql", "db-schema"),
    ("db/aurora_schema.py", "db-schema"),
    ("persistence/cutover.py", "db-schema"),
    ("sql/init.ddl", "db-schema"),
    ("db/alembic/versions/001.py", "db-schema"),
    ("persistence_schema/tables.py", "db-schema"),
    # (d) Live-Deploy / Infra / CI Workflows / Terraform / Docker / Systemd / Launchd / hermes-sync / update_* / scripts/ci/ / hosts/ / deploy/ / infra/
    (".github/workflows/plugin-suites.yml", "deploy-infra"),
    ("infra/main.tf", "deploy-infra"),
    ("deploy/release.sh", "deploy-infra"),
    ("hosts/mini-1/bb-tuner/feed.py", "deploy-infra"),
    ("docker/Dockerfile", "deploy-infra"),
    ("systemd/hermes-gateway.service", "deploy-infra"),
    ("launchd/com.hermes.sync.plist", "deploy-infra"),
    ("hermes-sync", "deploy-infra"),
    ("home/scripts/update_core.py", "deploy-infra"),
    ("scripts/ci/check.sh", "deploy-infra"),
    ("core/patches/0001-fix.patch", "deploy-infra"),
    # (e) Policy / Review / Checkout Guards
    ("plugins/ship-only-guard/guard.py", "policy-guards"),
    ("plugins/push-guard/land.py", "policy-guards"),
    ("plugins/live-checkout-guard/guard.py", "policy-guards"),
    ("hermes_cli/kanban_selfwork_risk.py", "policy-guards"),
    ("home/bin/hermes-core-wt-land", "policy-guards"),
    (".githooks/pre-commit", "policy-guards"),
    (".githooks/pre-rebase", "policy-guards"),
])
def test_classify_pr_risk_detects_all_five_high_risk_boundaries(path, expected_cat):
    res = land.classify_pr_risk([{"filename": path}])
    assert res["high_risk"] is True
    assert any(r.startswith(f"{expected_cat}:") for r in res["reasons"]), res["reasons"]


@pytest.mark.parametrize("path", [
    "README.md",
    "AGENTS.md",
    "docs/getting-started.md",
    "plugins/weather/widget.py",
    "desktop-plugins/weather/plugin.js",
    "plugins/weather/tests/test_widget.py",
    "skills/devops/format-helper/SKILL.md",
    "src/author_bio.py",
    "src/author.py",
    "src/AuthorBio.tsx",
    "src/keyboard_shortcuts.js",
    "src/token_counter.py",
    "ui/components/Button.tsx",
    "tests/test_format_digest.py",
])
def test_classify_pr_risk_treats_routine_paths_as_non_high_risk(path):
    res = land.classify_pr_risk([{"filename": path}])
    assert res["high_risk"] is False, res["reasons"]
    assert res["reasons"] == []
    assert res["files"] == [path]


def test_classify_pr_risk_fails_closed_on_missing_empty_malformed_or_rename():
    assert land.classify_pr_risk(None)["high_risk"] is True
    assert land.classify_pr_risk([])["high_risk"] is True
    assert land.classify_pr_risk([{"filename": ""}])["high_risk"] is True
    assert land.classify_pr_risk([{"filename": "../escape.py"}])["high_risk"] is True
    assert land.classify_pr_risk([{"filename": "/abs/path.py"}])["high_risk"] is True
    assert land.classify_pr_risk([123])["high_risk"] is True
    # Renamed FROM a high-risk path to a routine path still triggers high-risk
    renamed = land.classify_pr_risk([{"filename": "docs/notes.md", "previous_filename": "auth/oauth.py"}])
    assert renamed["high_risk"] is True
    assert any("security-auth:auth/oauth.py" in r for r in renamed["reasons"])


def test_routine_pr_lands_without_review_when_ci_green():
    api = GitHub()
    api.reviews = []
    api.files = [
        {"filename": "plugins/weather/widget.py"},
        {"filename": "plugins/weather/tests/test_widget.py"},
        {"filename": "README.md"},
    ]
    result = land.land(7, HEAD, read=api)
    assert result["merged"] is True
    assert result["review"]["source"] == "routine-waived"
    assert result["review"]["risk"] == "routine"
    assert result["review"]["files_checked"] == 3
    assert len(api.writes) == 1


def test_routine_pr_still_blocked_when_ci_red():
    api = GitHub()
    api.reviews = []
    api.files = [{"filename": "plugins/weather/widget.py"}]
    api.runs[0]["conclusion"] = "failure"
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api)
    assert not api.writes


def test_routine_pr_still_blocked_on_changes_requested_or_unanswered_review_points():
    # Active CHANGES_REQUESTED is never waived
    api = GitHub()
    api.files = [{"filename": "plugins/weather/widget.py"}]
    api.reviews[0]["state"] = "CHANGES_REQUESTED"
    with pytest.raises(land.Refused, match="changes-requested"):
        land.land(7, HEAD, read=api)
    assert not api.writes

    # Unanswered actionable review-body point on a COMMENTED review is never waived
    api2 = GitHub()
    api2.files = [{"filename": "plugins/weather/widget.py"}]
    api2.reviews = [{
        "id": 2, "state": "COMMENTED", "commit_id": HEAD,
        "user": {"login": "reviewer", "type": "User"},
        "submitted_at": "2026-01-01T00:00:00Z",
        "body": "Nit (non-blocking): rename widget helper.",
    }]
    with pytest.raises(land.Refused, match="Unanswered review body points"):
        land.land(7, HEAD, read=api2)
    assert not api2.writes


def test_high_risk_pr_requires_independent_approval_even_when_mixed_with_routine():
    api = GitHub()
    api.reviews = []
    api.files = [
        {"filename": "README.md"},
        {"filename": "billing/budget_guard.py"},
    ]
    with pytest.raises(land.Refused, match="money-spend:billing/budget_guard.py"):
        land.land(7, HEAD, read=api)
    assert not api.writes

    # Adding an independent exact-head approval allows it to land
    api.reviews = [{
        "id": 1, "state": "APPROVED", "commit_id": HEAD,
        "user": {"login": "reviewer", "type": "User"},
        "submitted_at": "2026-01-01T00:00:00Z",
    }]
    result = land.land(7, HEAD, read=api)
    assert result["merged"] is True
    assert result["review"]["source"] == "github"


def test_unreadable_or_truncated_files_fail_closed_to_high_risk():
    # Files endpoint fails
    api = GitHub()
    api.reviews = []
    api.error = "/files"
    with pytest.raises(land.Refused, match="unreadable or empty PR file inventory"):
        land.land(7, HEAD, read=api)
    assert not api.writes

    # Truncated files (PR claims more changed_files than returned)
    api2 = GitHub()
    api2.reviews = []
    api2.pr["changed_files"] = 5
    api2.files = [{"filename": "README.md"}]
    with pytest.raises(land.Refused, match="unreadable or empty PR file inventory"):
        land.land(7, HEAD, read=api2)
    assert not api2.writes
