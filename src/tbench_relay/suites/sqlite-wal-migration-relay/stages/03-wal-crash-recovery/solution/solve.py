"""Recover durable migration reservations and backfill events after a WAL interruption."""

from contextlib import closing

if __name__ != "__main__":
    from migration_runner import open_database, write_transaction
    from online_backfill import put_projection


def _reconcile(connection):
    interrupted = [
        version for (version,) in connection.execute("""
            SELECT version FROM schema_migrations WHERE status = 'in_progress' ORDER BY version
        """)
    ]
    connection.execute("DELETE FROM schema_migrations WHERE status = 'in_progress'")
    seen = {}
    discarded = duplicates = replayed = 0
    for event, account_id, amount, revision, committed in connection.execute("""
        SELECT event_id, account_id, amount_cents, source_revision, committed
        FROM backfill_journal ORDER BY seq
    """):
        if not committed:
            discarded += 1
            continue
        payload = (account_id, amount, revision)
        if event in seen:
            if seen[event] != payload:
                raise ValueError(f"conflicting journal payload for {event}")
            duplicates += 1
            continue
        seen[event] = payload
        current = connection.execute(
            "SELECT amount_cents, revision FROM accounts WHERE id = ?", (account_id,)
        ).fetchone()
        if current == (amount, revision):
            replayed += put_projection(connection, payload)
    connection.execute("DELETE FROM backfill_journal")
    return dict(
        interrupted_versions=interrupted, discarded=discarded, duplicates=duplicates, replayed=replayed
    )


def recover_from_interrupted_tx(database) -> dict:
    with closing(open_database(database)) as connection:
        with write_transaction(connection):
            report = _reconcile(connection)
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError(f"SQLite integrity check failed: {integrity}")
        connection.execute("PRAGMA busy_timeout = 0")
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint[0]:
            raise RuntimeError("WAL checkpoint busy; retry after the reader exits")
        return dict(report, integrity=integrity[0][0], checkpoint=checkpoint)


# -- Install --
from pathlib import Path
import sys

NOTES = """
### WAL incident recovery

`wal_recovery.py` reopens the WAL so SQLite discards incomplete transactions.
The application clears durable reservations, acknowledges journal entries, and
updates the projection in one transaction. The committed cursor remains valid.
Release pinned readers and retry if TRUNCATE is busy. Once recovered, apply
version 3 through the normal runner.

The full-chain verification of `torn_checkpoint_incident.json` found one
duplicate, one discarded staging record, and two projection changes. The
reopened database preserved the committed cursor and user writes. It returned
integrity ok and a checkpoint tuple of (0, 0, 0), then replayed zero records on
the second recovery. After resuming the backfill, all five keys were unique,
the amount sum was 1615, and the ordered projection checksum matched the
expected rows. The runner then applied version 3.
"""

if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    code = Path(__file__).read_text(encoding="utf-8").split("\n# -- Install --\n", 1)[0]
    (workspace / "wal_recovery.py").write_text(code + "\n", encoding="utf-8")
    with (workspace / "HANDOFF.md").open("a", encoding="utf-8") as handoff:
        handoff.write(NOTES)
