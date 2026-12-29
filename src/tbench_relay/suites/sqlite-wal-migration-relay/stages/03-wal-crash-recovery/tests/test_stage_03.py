import json
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from migration_runner import apply_migrations
from online_backfill import backfill_batch
from wal_recovery import recover_from_interrupted_tx


class WalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "incident.db"
        self.incident = json.loads(Path("torn_checkpoint_incident.json").read_text(encoding="utf-8"))
        spec = json.loads(Path("backfill_spec.json").read_text(encoding="utf-8"))
        source = (1, "accounts", """
            CREATE TABLE accounts (id INTEGER PRIMARY KEY, amount_cents INTEGER NOT NULL,
                                   revision INTEGER NOT NULL);
            INSERT INTO accounts VALUES (1, 100, 0), (2, 200, 0), (3, 300, 0), (4, 400, 0);
        """)
        apply_migrations(self.database, [source, spec["migration"]])
        self.assertEqual(backfill_batch(self.database, 2), (2, False))
        version, name, script = self.incident["interrupted_migration"]
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute(self.incident["journal_ddl"])
            conn.execute("INSERT INTO schema_migrations VALUES (?, ?, ?, NULL, 'in_progress')",
                         (version, name, sha256(script.encode("utf-8")).hexdigest()))
            conn.execute("UPDATE accounts SET amount_cents = 125, revision = 2 WHERE id = 1")
            conn.execute("UPDATE accounts SET amount_cents = 440, revision = 1 WHERE id = 4")
            conn.executemany("INSERT INTO backfill_journal VALUES (?, ?, ?, ?, ?, ?)", self.incident["journal_rows"])

    def query(self, sql):
        with closing(sqlite3.connect(self.database)) as conn:
            return conn.execute(sql).fetchall()

    def test_replay_exactly_once_without_touching_cursor_or_applied_history(self):
        history = self.query("SELECT * FROM schema_migrations WHERE status = 'applied' ORDER BY version")
        with self.assertRaises(RuntimeError):
            apply_migrations(self.database, [self.incident["interrupted_migration"]])

        report = recover_from_interrupted_tx(self.database)
        self.assertEqual(report, {
            "interrupted_versions": [3], "discarded": 1, "duplicates": 1, "replayed": 2,
            "checkpoint": (0, 0, 0), "integrity": "ok",
        })
        self.assertEqual(self.query("SELECT * FROM schema_migrations ORDER BY version"), history)
        self.assertEqual(self.query("SELECT * FROM backfill_checkpoints"), [("account_projection", 2, "in_progress")])
        self.assertEqual(self.query("SELECT * FROM account_projection ORDER BY account_id"),
                         [(1, 125, 2), (2, 200, 0), (4, 440, 1)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM backfill_journal"), [(0,)])
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])

    def test_redelivery_with_new_sequence_number_is_noop(self):
        recover_from_interrupted_tx(self.database)
        event = self.incident["journal_rows"][0]
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("INSERT INTO backfill_journal VALUES (?, ?, ?, ?, ?, ?)", [101, *event[1:]])
            conn.execute("INSERT INTO backfill_journal VALUES (102, 'deleted-account', 99, 200, 1, 1)")
            conn.execute("INSERT INTO backfill_journal VALUES (103, 'acct-1-v0', 1, 100, 0, 1)")
        report = recover_from_interrupted_tx(self.database)
        self.assertEqual(report["replayed"], 0)
        self.assertEqual(report["interrupted_versions"], [])
        self.assertEqual(self.query("SELECT COUNT(*) FROM backfill_journal"), [(0,)])
        self.assertEqual(self.query("SELECT * FROM account_projection ORDER BY account_id"),
                         [(1, 125, 2), (2, 200, 0), (4, 440, 1)])

    def test_conflicting_event_rolls_back_every_reconciliation_change(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("INSERT INTO backfill_journal VALUES (100, 'acct-4-v1', 4, 990, 9, 1)")
        with self.assertRaises(ValueError):
            recover_from_interrupted_tx(self.database)
        self.assertEqual(self.query("SELECT COUNT(*) FROM backfill_journal"), [(6,)])
        self.assertEqual(self.query("SELECT version FROM schema_migrations WHERE status = 'in_progress'"), [(3,)])
        self.assertEqual(self.query("SELECT * FROM account_projection ORDER BY account_id"),
                         [(1, 100, 0), (2, 200, 0)])

    def test_pinned_reader_blocks_checkpoint_then_retry_succeeds(self):
        with closing(sqlite3.connect(self.database, isolation_level=None)) as reader:
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM backfill_journal").fetchone(), (5,))
            with self.assertRaises(RuntimeError):
                recover_from_interrupted_tx(self.database)
            self.assertEqual(reader.execute("SELECT COUNT(*) FROM backfill_journal").fetchone(), (5,))
            self.assertEqual(self.query("SELECT COUNT(*) FROM backfill_journal"), [(0,)])
            reader.rollback()

        report = recover_from_interrupted_tx(self.database)
        self.assertEqual(report["replayed"], 0)
        self.assertEqual(report["checkpoint"], (0, 0, 0))
        self.assertEqual(apply_migrations(self.database, [self.incident["interrupted_migration"]]), [3])

    def test_unhealthy_database_is_not_reported_as_ok(self):
        with closing(sqlite3.connect(self.database)) as conn, conn:
            conn.execute("CREATE TABLE audit (amount INTEGER CHECK(amount > 0))")
            conn.execute("PRAGMA ignore_check_constraints = ON")
            conn.execute("INSERT INTO audit VALUES (-1)")
        self.assertNotEqual(self.query("PRAGMA integrity_check"), [("ok",)])
        with self.assertRaises(RuntimeError):
            recover_from_interrupted_tx(self.database)
