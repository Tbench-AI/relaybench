import json
import unittest

from updates import encode_edit


class EncoderTest(unittest.TestCase):
    def test_sparse_wire_format(self):
        for field in ("city", "nickname"):
            for value in (None, "", "  ", "O'Neil", "東京"):
                with self.subTest(field=field, value=value):
                    changes = {field: value, "id": "other", "role": "admin"}
                    original = changes.copy()
                    payload = encode_edit(changes)
                    self.assertIsInstance(payload, str)
                    self.assertEqual(json.loads(payload), {field: value})
                    self.assertEqual(changes, original)
        for changes in ({"city": "", "nickname": None}, {"city": None, "nickname": ""}):
            with self.subTest(changes=changes):
                expected = changes.copy()
                self.assertEqual(json.loads(encode_edit(changes)), expected)
                self.assertEqual(changes, expected)
        self.assertEqual(json.loads(encode_edit({"id": "other"})), {})
        self.assertEqual(json.loads(encode_edit({})), {})
