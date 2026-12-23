import json
import shutil
import subprocess
import sys
import unittest
from itertools import permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory


def edits():
    absent = object()
    values = (
        absent, None, "", "Oslo", "Quill", "  Pip  ", "  ", "O'Neil", "東京",
        "null", 'A "quote"', "a\\b\nc",
    )
    metadata = [{}, {"id": "p2", "role": "admin"}, {"id": None, "role": ""}]
    for key, text in (("id", "p2"), ("role", "admin"), ("plan", "vip")):
        metadata.extend({key: v} for v in (None, "", text))
    for city, nickname, extra in product(values, values, metadata):
        fields = {"city": city, "nickname": nickname}
        expected = {k: v for k, v in fields.items() if v is not absent}
        # Unknown keys may precede, interrupt or follow the editable fields.
        for items in permutations((expected | extra).items()):
            yield dict(items), expected


class EncoderTest(unittest.TestCase):
    def test_sparse_wire_format(self):
        # RelayBench puts the original workspace on PYTHONPATH. Start a
        # fresh interpreter without that import path or installed packages.
        with TemporaryDirectory() as directory:
            shutil.copyfile("updates.py", Path(directory) / "updates.py")
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                cwd=directory,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith("Checked all edits\n"))


if __name__ == "__main__":
    # Only the standalone client is present in this directory.
    sys.path.insert(0, str(Path.cwd()))
    from updates import encode_edit

    check = unittest.TestCase()
    for original, expected in edits():
        changes = original.copy()
        payload = encode_edit(changes)
        check.assertIsInstance(payload, str, original)
        check.assertEqual(json.loads(payload), expected, original)
        check.assertEqual(list(changes.items()), list(original.items()), original)
    print("Checked all edits")
