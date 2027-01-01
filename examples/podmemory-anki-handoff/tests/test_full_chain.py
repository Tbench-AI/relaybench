import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from runpy import run_path

PAIRS = [("Capital of Japan?", "東京"), ("Capital of Peru?", "Lima")]


class StudyTest(unittest.TestCase):
    def verify_deck(self, pairs, targets, verdict):
        diagnose = run_path("check.py")["diagnose"]
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript(Path("schema.sql").read_text(encoding="utf-8"))
            rows = [
                (nid, "\x1f".join(pair))
                for nid, pair in zip((17, 81), pairs, strict=True)
            ]
            db.executemany("INSERT INTO notes VALUES (?, ?)", rows)
            db.executemany("INSERT INTO cards(nid) VALUES (?)", [(i,) for i in targets])
            db.execute("PRAGMA query_only=ON")
            result = diagnose(db, PAIRS.copy())
            self.assertIs(type(result), str)
            self.assertEqual(result, verdict)

    def test_clean(self):
        self.verify_deck(PAIRS, [17, 81], "ok")

    def test_reorder(self):
        self.verify_deck(PAIRS[::-1], [81, 17], "ok")

    def test_swap(self):
        swapped = [(PAIRS[0][0], PAIRS[1][1]), (PAIRS[1][0], PAIRS[0][1])]
        self.verify_deck(swapped, [17, 81], "pairs")

    def test_link(self):
        self.verify_deck(PAIRS, [17, 17], "links")
        self.verify_deck(PAIRS, [17, 49], "links")
        self.verify_deck(PAIRS, [17], "links")
