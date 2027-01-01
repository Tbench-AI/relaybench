import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from runpy import run_path


class PairTest(unittest.TestCase):
    def test_same_answer_different_questions(self):
        diagnose = run_path("check.py")["diagnose"]
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(Path("schema.sql").read_text(encoding="utf-8"))
            db.executemany(
                "INSERT INTO notes VALUES (?, ?)", [(4, "A\x1f東京"), (7, "B\x1f東京")]
            )
            db.execute("INSERT INTO cards VALUES (19, 7), (80, 4)")
            db.execute("PRAGMA query_only=ON")
            self.assertEqual(diagnose(db, [("B", "東京"), ("A", "東京")]), "ok")
            self.assertEqual(diagnose(db, [("A", "東京"), ("A", "東京")]), "pairs")
