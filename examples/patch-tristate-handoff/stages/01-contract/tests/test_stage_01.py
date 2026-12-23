import json
import unittest
from pathlib import Path


class ContractTest(unittest.TestCase):
    def test_wire_decisions(self):
        path = Path("HANDOFF.md")
        self.assertTrue(path.is_file(), "No planner handoff")
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines.count("```json"), 1)
        start = lines.index("```json") + 1
        self.assertIn("```", lines[start:])

        def unique_keys(pairs):
            self.assertEqual(len(pairs), len(dict(pairs)), "Duplicate decision key")
            return dict(pairs)

        block = "\n".join(lines[start:lines.index("```", start)])
        plan = json.loads(block, object_pairs_hook=unique_keys)
        expected_plan = {"editable": ["city", "nickname"], "send": ["null", "empty", "text"]}
        self.assertIsInstance(plan, dict)
        self.assertEqual(plan.keys(), expected_plan.keys())
        for key, expected in expected_plan.items():
            self.assertIsInstance(plan[key], list)
            self.assertCountEqual(plan[key], expected)
