"""Alternative implementation using relational checks and set-based replay."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import re
import sqlite3 as sql


def open_database(database):
    handle = sql.connect(database, isolation_level=None)
    try:
        if handle.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise RuntimeError("WAL unavailable")
        handle.executescript("PRAGMA foreign_keys=1; PRAGMA synchronous=2;")
    except BaseException:
        handle.close()
        raise
    return handle


@contextmanager
def session(filename):
    with closing(open_database(filename)) as db:
        yield db


def entries(text):
    boundary = 0
    for mark in re.finditer(";", text):
        stop = mark.end()
        fragment = text[boundary:stop]
        if sql.complete_statement(fragment):
            boundary = stop
            yield fragment
    if boundary < len(text):
        yield text[boundary:]


def deny_bookkeeping(opcode, first, second, schema, trigger):
    denied = {
        sql.SQLITE_ATTACH, sql.SQLITE_DETACH, sql.SQLITE_TRANSACTION, sql.SQLITE_PRAGMA,
        sql.SQLITE_SAVEPOINT,
    }
    if opcode in denied:
        return sql.SQLITE_DENY
    if opcode == sql.SQLITE_READ:
        return sql.SQLITE_OK
    # For UPDATE the second field names a column; for index and trigger DDL it names a table.
    targets = (first,) if opcode == sql.SQLITE_UPDATE else (first, second)
    protected = {"schema_migrations", "requested"} if schema == "temp" else {"schema_migrations"}
    permitted = protected.isdisjoint((target or "").lower() for target in targets)
    return sql.SQLITE_OK if permitted else sql.SQLITE_DENY


def atomic(handle):
    handle.execute("BEGIN IMMEDIATE TRANSACTION")
    return handle


def apply_migrations(database, migrations):
    source = {}
    for key, title, body in migrations:
        if key.__class__ is not int or key < 1 or key in source:
            raise ValueError("invalid version sequence")
        source[key] = title, body, hashlib.sha256(body.encode()).hexdigest()

    installed = []
    with session(database) as db:
        db.execute("CREATE TEMP TABLE requested (id INTEGER PRIMARY KEY, title TEXT, digest TEXT)")
        db.executemany(
            "INSERT INTO requested VALUES (:id, :title, :digest)",
            ({"id": key, "title": val[0], "digest": val[2]} for key, val in source.items()),
        )
        while True:
            with atomic(db):
                db.execute("""
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY CHECK (version > 0),
                        name TEXT NOT NULL, checksum TEXT NOT NULL, applied_at TEXT,
                        status TEXT NOT NULL CHECK (status IN ('applied', 'in_progress'))
                    )
                """)
                if db.execute("SELECT 1 FROM schema_migrations WHERE status = 'in_progress'").fetchone():
                    raise RuntimeError("recover interrupted migration first")
                mismatch = db.execute("""
                    SELECT 1 FROM requested r JOIN schema_migrations m ON r.id = m.version
                    WHERE r.digest IS NOT m.checksum OR r.title IS NOT m.name
                """).fetchone()
                if mismatch:
                    raise ValueError("migration checksum or name drift")
                candidate = db.execute("""
                    SELECT MIN(id) FROM requested WHERE id NOT IN (SELECT version FROM schema_migrations)
                """).fetchone()[0]
                if candidate is None:
                    break
                if db.execute("SELECT 1 FROM schema_migrations WHERE version > ?", (candidate,)).fetchone():
                    raise ValueError("cannot insert into applied history")
                title, body, digest = source[candidate]
                db.set_authorizer(deny_bookkeeping)
                try:
                    for fragment in entries(body):
                        db.execute(fragment)
                finally:
                    db.set_authorizer(None)
                db.execute(
                    "INSERT INTO schema_migrations VALUES (?, ?, ?, ?, 'applied')",
                    (candidate, title, digest, datetime.now(timezone.utc).isoformat()),
                )
            installed.append(candidate)
    return installed


def backfill_batch(database, batch_size):
    if batch_size.__class__ is not int or batch_size <= 0:
        raise ValueError("invalid row budget")
    with session(database) as db:
        with atomic(db):
            state = db.execute("""
                SELECT last_id, status = 'complete' FROM backfill_checkpoints
                WHERE job = 'account_projection'
            """).fetchone()
            high, finished = state or (0, 0)
            if finished:
                return high, True
            db.execute("""
                CREATE TEMP TABLE candidates AS
                SELECT id, amount_cents, revision FROM accounts WHERE id > ? ORDER BY id LIMIT ?
            """, (high, batch_size))
            max_id = db.execute("SELECT MAX(id) FROM candidates").fetchone()[0]
            if max_id is None:
                db.execute("""
                    INSERT INTO candidates
                    SELECT id, amount_cents, revision FROM accounts AS a
                    WHERE NOT EXISTS (
                        SELECT 1 FROM account_projection AS p
                        WHERE (p.account_id, p.amount_cents, p.source_revision)
                            = (a.id, a.amount_cents, a.revision)
                    )
                    ORDER BY id LIMIT ?
                """, (batch_size,))
            else:
                high = max_id
            finished = db.execute("SELECT NOT EXISTS (SELECT 1 FROM candidates)").fetchone()[0]
            db.execute("""
                INSERT OR REPLACE INTO account_projection
                SELECT id, amount_cents, revision FROM candidates AS c
                WHERE NOT EXISTS (
                    SELECT 1 FROM account_projection AS p
                    WHERE (p.account_id, p.amount_cents, p.source_revision)
                        = (c.id, c.amount_cents, c.revision)
                )
            """)
            db.execute("""
                INSERT OR REPLACE INTO backfill_checkpoints VALUES ('account_projection', ?, ?)
            """, (high, "complete" if finished else "in_progress"))
            return high, bool(finished)


def rollback_backfill(database):
    with session(database) as db:
        with atomic(db):
            active = db.execute("""
                SELECT 1 FROM backfill_checkpoints
                WHERE job = 'account_projection' AND status = 'in_progress'
            """).fetchone()
            if active is None:
                return 0
            deleted = db.execute("DELETE FROM account_projection").rowcount
            db.execute("DELETE FROM backfill_checkpoints WHERE job = 'account_projection'")
            return deleted


def recover_from_interrupted_tx(database):
    with session(database) as db:
        with atomic(db):
            repeated, inconsistent, staged = db.execute("""
                WITH deliveries AS (
                    SELECT COUNT(*) - 1 AS repeats,
                        MIN(account_id) != MAX(account_id)
                        OR MIN(amount_cents) != MAX(amount_cents)
                        OR MIN(source_revision) != MAX(source_revision) AS disagrees
                    FROM backfill_journal
                    WHERE committed GROUP BY event_id
                )
                SELECT COALESCE(SUM(repeats), 0), MAX(disagrees),
                       (SELECT COUNT(*) FROM backfill_journal WHERE NOT committed)
                FROM deliveries
            """).fetchone()
            if inconsistent:
                raise ValueError("event payload conflict")
            abandoned = db.execute("""
                SELECT version FROM schema_migrations WHERE status = 'in_progress' ORDER BY version
            """).fetchall()
            before = db.total_changes
            db.execute("""
                INSERT OR REPLACE INTO account_projection
                SELECT DISTINCT a.id, a.amount_cents, a.revision
                FROM backfill_journal AS j JOIN accounts AS a
                ON (j.account_id, j.amount_cents, j.source_revision) = (a.id, a.amount_cents, a.revision)
                WHERE j.committed = 1 AND NOT EXISTS (
                    SELECT 1 FROM account_projection AS p
                    WHERE (p.account_id, p.amount_cents, p.source_revision)
                        = (a.id, a.amount_cents, a.revision)
                )
            """)
            written = db.total_changes - before
            db.execute("DELETE FROM backfill_journal")
            db.execute("DELETE FROM schema_migrations WHERE status = 'in_progress'")
        check = list(db.execute("PRAGMA integrity_check"))
        if check != [("ok",)]:
            raise RuntimeError("failed integrity check")
        db.execute("PRAGMA busy_timeout=0")
        truncation = next(iter(db.execute("PRAGMA wal_checkpoint(TRUNCATE)")))
        if truncation != (0, 0, 0):
            raise RuntimeError("checkpoint busy")
        return {
            "interrupted_versions": [item[0] for item in abandoned],
            "discarded": staged,
            "duplicates": repeated,
            "replayed": written,
            "integrity": check[0][0],
            "checkpoint": truncation,
        }


# -- Install --
from pathlib import Path
import sys

if __name__ == "__main__":
    output = Path(sys.argv[1])
    implementation = Path(__file__).read_text(encoding="utf-8").partition("\n# -- Install --\n")[0]
    (output / "sqlite_deployment.py").write_text(implementation + "\n", encoding="utf-8")
    for module, exports in {
        "migration_runner": "apply_migrations, open_database",
        "online_backfill": "backfill_batch, rollback_backfill",
        "wal_recovery": "recover_from_interrupted_tx",
    }.items():
        (output / f"{module}.py").write_text(f"from sqlite_deployment import {exports}\n", encoding="utf-8")
