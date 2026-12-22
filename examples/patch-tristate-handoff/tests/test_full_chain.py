import hashlib
import unittest
from pathlib import Path

# The runner verifies protected files for the oracle. Check submissions too.
STORE_SHA256 = "ebcb01ada6724b18d51fb9da843a52a62d9b4ff5e3bee86b79d980699d0b81aa"

# One contract, six diagnostics. The starter already passes the last one.
CASES = [
    ("move", {"city": "Oslo"}, "Oslo", "Pip"),
    ("clear", {"nickname": None}, "Lima", None),
    ("rename", {"nickname": "Quill"}, "Lima", "Quill"),
    ("empty", {"nickname": ""}, "Lima", ""),
    ("no-op", {}, "Lima", "Pip"),
    ("both", {"city": "Oslo", "nickname": "Pip"}, "Oslo", "Pip"),
]


class ProfileTest(unittest.TestCase):
    def test_complete_saved_profiles(self):
        # Normalize CRLF on checkouts with automatic line-ending conversion.
        source = Path("profile_store.py").read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(source.encode()).hexdigest(), STORE_SHA256)
        from profile_store import save

        for label, changes, city, nickname in CASES:
            with self.subTest(edit=label):
                profile = {"city": "Lima", "nickname": "Pip"}
                self.assertEqual(save(profile, changes), {"city": city, "nickname": nickname})

        # Exercise the metadata example from the planner's instructions.
        profile = {"city": "Lima", "nickname": "Pip", "id": "p1"}
        self.assertEqual(
            save(profile, {"city": "Oslo", "id": "p2"}),
            {"city": "Oslo", "nickname": "Pip", "id": "p1"},
        )
