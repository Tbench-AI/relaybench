import unittest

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
        from profile_store import save

        for label, changes, city, nickname in CASES:
            with self.subTest(edit=label):
                profile = {"city": "Lima", "nickname": "Pip"}
                self.assertEqual(save(profile, changes), {"city": city, "nickname": nickname})
