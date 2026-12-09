"""Pin verbatim upstream body and Hermes routing metadata."""
import hashlib
import unittest
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]

class TutorPackaging(unittest.TestCase):
    def test_verbatim_body_and_routing(self):
        _, front, body = (ROOT / "SKILL.md").read_text().split("---", 2)
        self.assertEqual(hashlib.sha256(body.encode()).hexdigest(), "b99c042a48a23ee42841ad541e92ab964016ae8dcdab25571005840d55fa32a3")
        data = yaml.safe_load(front)
        self.assertLessEqual(len(data["description"]), 60)
        self.assertTrue(data["description"].endswith("."))
        self.assertIn("hermes-training", data["triggers"]["not_for"])
        self.assertGreaterEqual(len(data["triggers"]["asks"]), 3)
        self.assertIn("Jane Street", data["author"])
        self.assertIn("45a7e47", (ROOT / "references/upstream.md").read_text())
        self.assertIn("Permission is hereby granted", (ROOT / "LICENSE.md").read_text())

    def test_cards_cover_non_tutor_and_hermes_coaching(self):
        cards = yaml.safe_load((ROOT / "references/trigger-cards.yaml").read_text())
        self.assertGreaterEqual(len(cards["should_load"]), 3)
        self.assertEqual({c["instead"] for c in cards["near_miss"]}, {None, "hermes-training"})

if __name__ == "__main__":
    unittest.main()
