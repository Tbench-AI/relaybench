import sqlite3
import unittest
from itertools import product


def table(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE accounts (id INTEGER PRIMARY KEY, old_flag INTEGER NOT NULL, new_flag INTEGER)"
    )
    conn.executemany("INSERT INTO accounts VALUES (?, ?, ?)", rows)
    conn.commit()
    return conn


class MigrationTest(unittest.TestCase):
    def check(self, job, conn, expected):
        for run in ("first", "rerun"):
            before = conn.total_changes
            job(conn)
            rows = conn.execute("SELECT old_flag, new_flag FROM accounts ORDER BY id").fetchall()
            self.assertEqual(rows, [(flag, flag) for flag in expected], run)
        self.assertEqual(conn.total_changes, before, "The rerun wrote rows")

    def test_every_row_state(self):
        from migrate import finish, rollback

        # Every mix of a fresh, stale or missing copy, in one table.
        states = list(product((0, 1), (0, 1, None)))
        rows = [(i, old, new) for i, (old, new) in enumerate(states, 1)]
        self.check(finish, table(rows), [old for old, _ in states])

        # After cutover every row has a new_flag. The old one may be stale.
        states = list(product((0, 1), repeat=2))
        rows = [(i, old, new) for i, (old, new) in enumerate(states, 1)]
        self.check(rollback, table(rows), [new for _, new in states])
