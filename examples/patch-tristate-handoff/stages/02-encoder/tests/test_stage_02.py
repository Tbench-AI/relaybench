import json
import shutil
import unittest
from contextlib import chdir
from itertools import product
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory


class EncoderTest(unittest.TestCase):
    def test_sparse_wire_format(self):
        # Ship only the client. A runtime dependency on the plan must fail
        # even if the module reads it once at import time.
        with TemporaryDirectory() as directory:
            client = Path(directory).resolve() / "updates.py"
            shutil.copyfile("updates.py", client)
            with chdir(client.parent):
                encode = run_path(str(client))["encode_edit"]
                self.check_edits(encode)

    def check_edits(self, encode):
        absent = object()
        values = (absent, None, "", "Oslo", "Quill", "  Pip  ", "  ", "O'Neil", "東京")
        metadata = ({}, {"id": "p2"}, {"plan": "vip"}, {"id": "p2", "role": "admin"})
        for city, nickname, extra in product(values, values, metadata):
            fields = {"city": city, "nickname": nickname}
            expected = {k: v for k, v in fields.items() if v is not absent}
            original = {**expected, **extra}
            with self.subTest(edit=original):
                changes = original.copy()
                payload = encode(changes)
                self.assertIsInstance(payload, str)
                self.assertEqual(json.loads(payload), expected)
                self.assertEqual(changes, original)
