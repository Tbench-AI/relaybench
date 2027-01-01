import unittest
from pathlib import Path


class PlanTest(unittest.TestCase):
    def test_decision(self):
        path = Path("HANDOFF.md")
        self.assertTrue(path.is_file())
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            [s for s in lines if s.startswith("Policy:")], ["Policy: one-per-note"]
        )
