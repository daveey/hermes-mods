"""Documentation contract tests, not a simulation of CP or agent actions."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class EscalationPreflightContract(unittest.TestCase):
    def test_entrypoint_requires_preflight_before_human_asks(self):
        text = (ROOT / "SKILL.md").read_text()
        self.assertIn("references/escalation-preflight.md", text)
        self.assertIn("context.escalation_preflight_version=1", text)
        self.assertLessEqual(len(text.encode()), 4500)

    def test_four_conflicts_have_distinct_review_fields(self):
        text = (ROOT / "references/escalation-preflight.md").read_text()
        for code, field in (
            ("escalation_live_owner_review_required", "context.candidate_reviews[ref]"),
            ("escalation_live_owner_search_required", "context.owner_search_review"),
            ("escalation_prior_evidence_review_required", "context.candidate_reviews[ref]"),
            ("escalation_prior_evidence_search_required", "context.history_search_review"),
        ):
            with self.subTest(code=code):
                section = text.split("### " + code + "\n", 1)[1].split("\n### ", 1)[0]
                self.assertIn(field, section)
        self.assertIn("at least 20 characters", text)
        self.assertIn("Truncation is not absence", text)

    def test_companion_guide_preserves_equivalence_and_human_gates(self):
        text = (ROOT / "references/worker-escalation-guide.md").read_text()
        self.assertNotIn("ALWAYS auto-resolved", text)
        self.assertNotIn("Ask only when no live owner exists", text)
        self.assertIn("partial overlap is not archive authority", text)
        self.assertIn("explicit user restrictions", text)
        self.assertIn("all five human-only categories", text)

    def test_historical_replays_preserve_guarded_order_and_boundaries(self):
        text = (ROOT / "references/escalation-preflight.md").read_text()
        for fixture in ("t_29cb607f43e74c98", "t_ebd92e9a5f234c9e"):
            self.assertIn(fixture, text)
        for invariant in (
            "add replacement edges BEFORE removing old edges",
            "read back the graph", "archive", "never reset caps",
            "completed action, target, version and time",
            "requests, negations and future plans", "remaining automated checks",
            "no human ask", "genuine unmatched", "safety_refused",
            "no legacy retry", "frozen settlement replay", "default enforcement",
        ):
            with self.subTest(invariant=invariant):
                self.assertIn(invariant, text)


if __name__ == "__main__":
    unittest.main()
