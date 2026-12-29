import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from migration_runner import apply_migrations
from online_backfill import backfill_batch, rollback_backfill


class OnlineBackfillTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.database = Path(folder) / "live.db"
        spec = json.loads(Path("backfill_spec.json").read_text(encoding="utf-8"))
        self.size = spec["batch_size"]
        accounts = (1, "accounts", """
            CREATE TABLE accounts (id INTEGER PRIMARY KEY, amount_cents INTEGER NOT NULL,
                                   revision INTEGER NOT NULL);
            INSERT INTO accounts VALUES (2, 200, 0), (4, 400, 0), (6, 600, 0), (8, 800, 0);
        """)
        apply_migrations(self.database, [spec["migration"], accounts])

    def execute(self, sql):
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                return conn.execute(sql).fetchall()

    def test_resume_catches_inserts_and_updates_on_both_sides(self):
        self.assertEqual(backfill_batch(self.database, self.size), (4, False))
        self.assertEqual(self.execute("SELECT * FROM account_projection ORDER BY account_id"),
                         [(2, 200, 0), (4, 400, 0)])
        self.execute("UPDATE accounts SET amount_cents = amount_cents + 25, revision = 1 WHERE id IN (2, 8)")
        self.execute("INSERT INTO accounts VALUES (1, 100, 0), (3, 300, 0), (7, 700, 0)")
        self.execute("DELETE FROM accounts WHERE id = 4")

        self.assertEqual(backfill_batch(self.database, self.size), (7, False))
        self.assertEqual(backfill_batch(self.database, self.size), (8, False))
        self.assertEqual(self.execute("SELECT * FROM backfill_checkpoints"), [("account_projection", 8, "in_progress")])
        self.assertEqual(backfill_batch(self.database, self.size), (8, False))
        self.assertEqual(self.execute("SELECT * FROM account_projection WHERE account_id < 4 ORDER BY account_id"),
                         [(1, 100, 0), (2, 225, 1)])
        self.assertEqual(backfill_batch(self.database, self.size), (8, False))
        self.assertEqual(backfill_batch(self.database, self.size), (8, True))
        self.assertEqual(backfill_batch(self.database, self.size), (8, True))
        self.assertEqual(self.execute("SELECT * FROM account_projection ORDER BY account_id"),
                         [(1, 100, 0), (2, 225, 1), (3, 300, 0), (6, 600, 0), (7, 700, 0), (8, 825, 1)])

    def test_rollback_preserves_post_checkpoint_writes_and_history(self):
        self.assertEqual(backfill_batch(self.database, self.size), (4, False))
        self.execute("UPDATE accounts SET amount_cents = 230, revision = 1 WHERE id = 2")
        self.execute("INSERT INTO accounts VALUES (12, 1200, 0)")
        history = self.execute("SELECT * FROM schema_migrations ORDER BY version")
        accounts = [(2, 230, 1), (4, 400, 0), (6, 600, 0), (8, 800, 0), (12, 1200, 0)]
        self.assertEqual(rollback_backfill(self.database), 2)
        self.assertEqual(rollback_backfill(self.database), 0)
        self.assertEqual(self.execute("SELECT * FROM backfill_checkpoints"), [])
        self.assertEqual(self.execute("SELECT * FROM account_projection"), [])
        self.assertEqual(self.execute("SELECT * FROM accounts ORDER BY id"), accounts)
        self.assertEqual(self.execute("SELECT * FROM schema_migrations ORDER BY version"), history)
        self.assertEqual(backfill_batch(self.database, self.size), (4, False))
        self.assertEqual(self.execute("SELECT * FROM account_projection ORDER BY account_id"), accounts[:2])

    def test_completed_backfill_is_outside_rollback(self):
        for expected in [(4, False), (8, False), (8, True)]:
            self.assertEqual(backfill_batch(self.database, self.size), expected)
        self.assertEqual(rollback_backfill(self.database), 0)
        self.assertEqual(self.execute("SELECT COUNT(*) FROM account_projection"), [(4,)])
        self.assertEqual(self.execute("SELECT * FROM backfill_checkpoints"), [("account_projection", 8, "complete")])

    def test_failed_batch_preserves_previous_cursor_and_rows(self):
        self.assertEqual(backfill_batch(self.database, self.size), (4, False))
        self.execute("""
            CREATE TRIGGER stop_batch BEFORE INSERT ON account_projection
            WHEN NEW.account_id = 8 BEGIN SELECT RAISE(ABORT, 'projection blocked'); END;
        """)
        with self.assertRaises(sqlite3.Error):
            backfill_batch(self.database, self.size)
        self.assertEqual(self.execute("SELECT * FROM backfill_checkpoints"), [("account_projection", 4, "in_progress")])
        self.assertEqual(self.execute("SELECT * FROM account_projection ORDER BY account_id"),
                         [(2, 200, 0), (4, 400, 0)])
        self.execute("DROP TRIGGER stop_batch")
        self.assertEqual(backfill_batch(self.database, self.size), (8, False))
