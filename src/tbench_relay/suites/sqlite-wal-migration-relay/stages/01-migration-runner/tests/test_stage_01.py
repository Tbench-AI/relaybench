import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from migration_runner import apply_migrations, open_database


BASE = (1, "base", "CREATE TABLE items (id INTEGER PRIMARY KEY, label TEXT NOT NULL);")
INSERT = (2, "seed", "INSERT INTO items VALUES (1, 'café; opened');")


class MigrationRunnerTests(unittest.TestCase):
    def test_wal_settings_order_and_exact_idempotency(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "runner.db"
            self.assertEqual(apply_migrations(database, iter((INSERT, BASE))), [1, 2])
            with closing(open_database(database)) as conn:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone(), ("wal",))
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone(), (2,))
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone(), (1,))
                columns = conn.execute("PRAGMA table_info(schema_migrations)").fetchall()
                self.assertEqual([c[1] for c in columns], ["version", "name", "checksum", "applied_at", "status"])
                self.assertEqual(columns[0][5], 1)
                history = conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall()
            self.assertEqual(apply_migrations(database, [BASE, INSERT]), [])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT * FROM schema_migrations ORDER BY version").fetchall(), history)
                self.assertEqual(conn.execute("SELECT * FROM items").fetchall(), [(1, "café; opened")])
            for row, (version, name, script) in zip(history, (BASE, INSERT), strict=True):
                self.assertEqual(row[:3], (version, name, sha256(script.encode("utf-8")).hexdigest()))
                self.assertEqual(datetime.fromisoformat(row[3]).utcoffset(), timedelta(0))
                self.assertEqual(row[4], "applied")

    def test_drift_refuses_pending_changes_and_history_is_closed(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "drift.db"
            later = (4, "latest", "INSERT INTO items VALUES (4, 'later');")
            self.assertEqual(apply_migrations(database, [later, BASE]), [1, 4])
            pending = (5, "pending", "DELETE FROM items;")
            for drift in [(1, BASE[1], BASE[2] + "\n"), (4, "renamed", later[2])]:
                with self.subTest(drift=drift):
                    with self.assertRaises(ValueError):
                        apply_migrations(database, [pending, drift])
            for invalid in [[INSERT], [BASE, BASE], [(0, "invalid", "SELECT 1;")]]:
                with self.subTest(invalid=invalid):
                    with self.assertRaises(ValueError):
                        apply_migrations(database, invalid)
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall(),
                                 [(1,), (4,)])
                self.assertEqual(conn.execute("SELECT * FROM items").fetchall(), [(4, "later")])

    def test_failure_rolls_back_ddl_dml_and_metadata(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "atomic.db"
            broken = (3, "broken", """
                CREATE TABLE half_written (id INTEGER PRIMARY KEY);
                DELETE FROM items;
                INSERT INTO absent_table VALUES (9);
            """)
            with self.assertRaises(sqlite3.Error):
                apply_migrations(database, [broken, INSERT, BASE])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT * FROM items").fetchall(), [(1, "café; opened")])
                self.assertEqual(conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall(),
                                 [(1,), (2,)])
                self.assertIsNone(conn.execute(
                    "SELECT name FROM sqlite_schema WHERE name = 'half_written'"
                ).fetchone())
            fixed = (3, "fixed", "CREATE TABLE half_written (id INTEGER PRIMARY KEY);")
            self.assertEqual(apply_migrations(database, [fixed]), [3])

    def test_statement_boundaries_and_runner_owned_transaction(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "triggers.db"
            trigger = (2, "trigger", """
                -- internal semicolons ; stay inside the trigger
                CREATE TABLE log (label TEXT);
                CREATE TRIGGER item_change AFTER UPDATE ON items BEGIN
                    INSERT INTO log VALUES ('old;' || OLD.label);
                    INSERT INTO log VALUES ('new;' || NEW.label);
                END;
                INSERT INTO items VALUES (2, 'old');
                UPDATE items SET label = 'new' WHERE id = 2
            """)
            self.assertEqual(apply_migrations(database, [trigger, BASE]), [1, 2])
            blocked_sql = (
                "COMMIT;",
                "SAVEPOINT escape;",
                "PRAGMA user_version=7;",
                "ATTACH DATABASE ':memory:' AS other;",
                "DELETE FROM schema_migrations;",
                "CREATE TRIGGER erase_history AFTER INSERT ON schema_migrations "
                "BEGIN DELETE FROM schema_migrations; END;",
            )
            for sql in blocked_sql:
                with self.subTest(sql=sql):
                    with self.assertRaises(sqlite3.Error):
                        apply_migrations(database, [(3, "escape", "DELETE FROM log; " + sql)])
            with closing(sqlite3.connect(database)) as conn:
                self.assertEqual(conn.execute("SELECT label FROM log ORDER BY rowid").fetchall(),
                                 [("old;old",), ("new;new",)])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone(), (2,))
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (0,))
