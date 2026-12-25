import hashlib
import unittest
from pathlib import Path

# The runner verifies protected files for the oracle. Check submissions too.
STORE_SHA256 = "977ceaef1801b4297b461d13bf7704d826ea8b82f175ffb0ed35dd12406f8123"


class DeploymentTest(unittest.TestCase):
    def test_cutover_and_rollback(self):
        # Normalize CRLF on checkouts with automatic line-ending conversion.
        source = Path("store.py").read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(source.encode()).hexdigest(), STORE_SHA256)
        from migrate import finish, rollback
        from store import interrupted, new_reader, new_service_write, old_reader

        conn = interrupted()
        finish(conn)
        self.assertEqual(new_reader(conn), [0, 1, 0], "Lost the old service's last write")
        self.assertEqual(old_reader(conn), [0, 1, 0])
        written = conn.total_changes
        finish(conn)
        self.assertEqual(conn.total_changes, written, "The rerun wrote rows")

        new_service_write(conn, 3, 1)
        rollback(conn)
        self.assertEqual(old_reader(conn), [0, 1, 1], "The old service sees a stale flag")
        self.assertEqual(new_reader(conn), [0, 1, 1])
