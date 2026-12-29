"""Copy the account projection forward and reconcile writes behind its cursor."""

from contextlib import closing

if __name__ != "__main__":
    from migration_runner import open_database, write_transaction

JOB = "account_projection"


def put_projection(connection, row):
    return connection.execute("""
        INSERT INTO account_projection (account_id, amount_cents, source_revision)
        VALUES (?, ?, ?)
        ON CONFLICT(account_id) DO UPDATE SET
            amount_cents = excluded.amount_cents,
            source_revision = excluded.source_revision
        WHERE account_projection.amount_cents <> excluded.amount_cents
           OR account_projection.source_revision <> excluded.source_revision
    """, row).rowcount


def backfill_batch(database, batch_size: int) -> tuple[int, bool]:
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    with closing(open_database(database)) as connection, write_transaction(connection):
        checkpoint = connection.execute(
            "SELECT last_id, status FROM backfill_checkpoints WHERE job = ?", (JOB,)
        ).fetchone()
        cursor, status = checkpoint if checkpoint else (0, "in_progress")
        if status == "complete":
            return cursor, True

        rows = connection.execute("""
            SELECT id, amount_cents, revision FROM accounts WHERE id > ?
            ORDER BY id LIMIT ?
        """, (cursor, batch_size)).fetchall()
        if rows:
            cursor = rows[-1][0]
        else:
            rows = connection.execute("""
                SELECT a.id, a.amount_cents, a.revision
                FROM accounts AS a LEFT JOIN account_projection AS p ON p.account_id = a.id
                WHERE p.account_id IS NULL OR p.amount_cents <> a.amount_cents
                      OR p.source_revision <> a.revision
                ORDER BY a.id LIMIT ?
            """, (batch_size,)).fetchall()
            if not rows:
                status = "complete"

        for row in rows:
            put_projection(connection, row)
        connection.execute("""
            INSERT INTO backfill_checkpoints (job, last_id, status) VALUES (?, ?, ?)
            ON CONFLICT(job) DO UPDATE SET last_id = excluded.last_id, status = excluded.status
        """, (JOB, cursor, status))
        return cursor, status == "complete"


def rollback_backfill(database) -> int:
    with closing(open_database(database)) as connection, write_transaction(connection):
        removed = connection.execute("""
            DELETE FROM backfill_checkpoints WHERE job = ? AND status = 'in_progress'
        """, (JOB,)).rowcount
        if not removed:
            return 0
        return connection.execute("DELETE FROM account_projection").rowcount


# -- Install --
from pathlib import Path
import sys

NOTES = """
### Online backfill

`online_backfill.py` uses the schema from `backfill_spec.json`. The
backfill_checkpoints job account_projection stores the highest forward ID
committed in the same transaction as its projection rows. After the forward
range empties, repairs keep that cursor fixed and copy stale or missing rows
from accounts. An empty repair pass marks the job complete.

Verify that an insert below last_id and an update above it survive a resumed
batch. Rollback deletes only the unfinished projection and cursor together.
Accounts, applied migration rows, and completed projections are preserved.
"""

if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    code = Path(__file__).read_text(encoding="utf-8").split("\n# -- Install --\n", 1)[0]
    (workspace / "online_backfill.py").write_text(code + "\n", encoding="utf-8")
    with (workspace / "HANDOFF.md").open("a", encoding="utf-8") as handoff:
        handoff.write(NOTES)
