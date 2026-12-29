import json
import shutil
import sqlite3
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from migration_runner import apply_migrations
from online_backfill import backfill_batch, rollback_backfill
from wal_recovery import recover_from_interrupted_tx


def wal_path(database):
    return database.with_name(database.name + "-wal")


def projection_digest(rows):
    return sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8")).hexdigest()


class SQLiteWALRelayTests(unittest.TestCase):
    def test_restart_from_partially_checkpointed_wal_then_apply_next_version(self):
        spec = json.loads(Path("backfill_spec.json").read_text(encoding="utf-8"))
        incident = json.loads(Path("torn_checkpoint_incident.json").read_text(encoding="utf-8"))
        baseline = (1, "live-accounts", """
            CREATE TABLE accounts (id INTEGER PRIMARY KEY, amount_cents INTEGER NOT NULL,
                                   revision INTEGER NOT NULL);
            INSERT INTO accounts VALUES (1, 100, 0), (2, 200, 0), (3, 300, 0), (4, 400, 0);
            CREATE TABLE crash_payload (padding BLOB);
        """)
        expected_accounts = [(1, 125, 2), (2, 200, 0), (3, 300, 0), (4, 440, 1), (5, 550, 0)]
        with TemporaryDirectory() as folder:
            live = Path(folder) / "live.db"
            restart = Path(folder) / "restart.db"
            self.assertEqual(apply_migrations(live, [spec["migration"], baseline]), [1, 2])
            self.assertEqual(backfill_batch(live, spec["batch_size"]), (2, False))
            with closing(sqlite3.connect(live, isolation_level=None)) as reader, closing(
                sqlite3.connect(live, isolation_level=None)
            ) as writer:
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute(incident["journal_ddl"])
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT COUNT(*) FROM backfill_journal").fetchone(), (0,))

                writer.execute("BEGIN IMMEDIATE")
                with writer:
                    history = writer.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
                    version, name, script = incident["interrupted_migration"]
                    writer.execute("INSERT INTO schema_migrations VALUES (?, ?, ?, NULL, 'in_progress')",
                                   (version, name, sha256(script.encode("utf-8")).hexdigest()))
                    writer.execute("UPDATE accounts SET amount_cents = 125, revision = 2 WHERE id = 1")
                    writer.execute("UPDATE accounts SET amount_cents = 440, revision = 1 WHERE id = 4")
                    writer.execute("INSERT INTO accounts VALUES (5, 550, 0)")
                    writer.executemany("INSERT INTO backfill_journal VALUES (?, ?, ?, ?, ?, ?)",
                                       incident["journal_rows"])

                busy, frames, checkpointed = writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                self.assertEqual(busy, 0)
                self.assertGreater(frames, checkpointed)
                self.assertGreater(checkpointed, 0)
                valid_length = wal_path(live).stat().st_size

                writer.execute("PRAGMA cache_size=8")
                writer.execute("PRAGMA cache_spill=ON")
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE accounts SET amount_cents = -999, revision = 4 WHERE id = 3")
                writer.execute("UPDATE backfill_checkpoints SET last_id = 99, status = 'complete'")
                writer.execute("INSERT INTO backfill_journal VALUES (99, 'uncommitted', 3, -999, 4, 1)")
                writer.execute("INSERT INTO crash_payload VALUES (zeroblob(1048576))")
                self.assertGreater(wal_path(live).stat().st_size, valid_length)

                # Capture the on-disk crash image with both connections idle.
                # SQLite rebuilds its shared-memory index from the copied WAL.
                shutil.copyfile(live, restart)
                shutil.copyfile(wal_path(live), wal_path(restart))
                writer.rollback()
                reader.rollback()

            self.assertGreater(wal_path(restart).stat().st_size, valid_length)
            report = recover_from_interrupted_tx(restart)
            self.assertEqual(report, {
                "interrupted_versions": [3], "discarded": 1, "duplicates": 1, "replayed": 2,
                "integrity": "ok", "checkpoint": (0, 0, 0),
            })
            self.assertTrue(not wal_path(restart).exists() or wal_path(restart).stat().st_size == 0)
            with closing(sqlite3.connect(restart)) as conn:
                self.assertEqual(conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall(), history)
                self.assertEqual(conn.execute("SELECT * FROM backfill_checkpoints").fetchall(),
                                 [("account_projection", 2, "in_progress")])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM crash_payload").fetchone(), (0,))
                self.assertEqual(conn.execute("SELECT * FROM accounts ORDER BY id").fetchall(), expected_accounts)
                self.assertEqual(conn.execute("SELECT * FROM backfill_journal").fetchall(), [])
            self.assertEqual(recover_from_interrupted_tx(restart)["replayed"], 0)

            self.assertEqual(backfill_batch(restart, 2), (4, False))
            self.assertEqual(backfill_batch(restart, 2), (5, False))
            self.assertEqual(backfill_batch(restart, 2), (5, True))
            self.assertEqual(rollback_backfill(restart), 0)
            next_migration = tuple(incident["interrupted_migration"])
            self.assertEqual(apply_migrations(restart, [next_migration]), [3])
            self.assertEqual(apply_migrations(restart, [baseline, spec["migration"], next_migration]), [])
            with closing(sqlite3.connect(restart)) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(conn.execute("""
                    SELECT COUNT(*), COUNT(DISTINCT account_id), SUM(amount_cents) FROM account_projection
                """).fetchone(), (5, 5, 1615))
                actual = conn.execute("SELECT * FROM account_projection ORDER BY account_id").fetchall()
                self.assertEqual(projection_digest(actual), projection_digest(expected_accounts))
                self.assertEqual(conn.execute("SELECT version, status FROM schema_migrations ORDER BY version").fetchall(),
                                 [(1, "applied"), (2, "applied"), (3, "applied")])
