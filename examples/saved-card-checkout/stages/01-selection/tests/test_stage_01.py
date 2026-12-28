import json
import unittest
from pathlib import Path


class HandoffTest(unittest.TestCase):
    def test_payment_decision(self):
        note = Path("HANDOFF.md")
        self.assertTrue(note.is_file(), "Missing planner handoff")
        lines = [line.strip() for line in note.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines.count("```json"), 1)
        start = lines.index("```json") + 1
        self.assertIn("```", lines[start:])
        block = "\n".join(lines[start:lines.index("```", start)])

        def unique_keys(pairs):
            self.assertEqual(len(pairs), len(dict(pairs)), "Duplicate decision")
            return dict(pairs)

        self.assertEqual(json.loads(block, object_pairs_hook=unique_keys),
                         {"payment_on_remove": "keep_selection"})
