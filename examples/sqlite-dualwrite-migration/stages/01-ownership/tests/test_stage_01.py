import json
import unittest
from pathlib import Path


class OwnershipTest(unittest.TestCase):
    def test_write_ownership(self):
        path = Path("HANDOFF.md")
        self.assertTrue(path.is_file(), "No planner handoff")
        lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines.count("```json"), 1)
        start = lines.index("```json") + 1
        self.assertIn("```", lines[start:])

        def unique_keys(pairs):
            self.assertEqual(len(pairs), len(dict(pairs)), "Duplicate key")
            return dict(pairs)

        block = "\n".join(lines[start:lines.index("```", start)])
        self.assertEqual(
            json.loads(block, object_pairs_hook=unique_keys),
            {"before_cutover": "old_flag", "after_cutover": "new_flag"},
        )
