"""Apply versioned SQLite migrations with a transaction per version."""

from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3


def open_database(database: str | Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        if connection.execute("PRAGMA journal_mode = WAL").fetchone() != ("wal",):
            raise RuntimeError("database did not enter WAL mode")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA foreign_keys = ON")
    except BaseException:
        connection.close()
        raise
    return connection


@contextmanager
def write_transaction(connection: sqlite3.Connection):
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _statements(script: str) -> Iterator[str]:
    start = 0
    for end, character in enumerate(script, 1):
        if character == ";" and sqlite3.complete_statement(script[start:end]):
            yield script[start:end]
            start = end
    if script[start:].strip():
        yield script[start:]


_TRANSACTION_AND_CONNECTION_ACTIONS = frozenset({
    sqlite3.SQLITE_TRANSACTION,
    sqlite3.SQLITE_SAVEPOINT,
    sqlite3.SQLITE_PRAGMA,
    sqlite3.SQLITE_ATTACH,
    sqlite3.SQLITE_DETACH,
})
_DDL_WITH_TABLE_ARGUMENT = frozenset({
    sqlite3.SQLITE_ALTER_TABLE,
    sqlite3.SQLITE_CREATE_INDEX,
    sqlite3.SQLITE_CREATE_TEMP_INDEX,
    sqlite3.SQLITE_CREATE_TRIGGER,
    sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
    sqlite3.SQLITE_DROP_INDEX,
    sqlite3.SQLITE_DROP_TEMP_INDEX,
    sqlite3.SQLITE_DROP_TRIGGER,
    sqlite3.SQLITE_DROP_TEMP_TRIGGER,
})


def _migration_sql_only(action, subject, argument, _database, _source):
    if action in _TRANSACTION_AND_CONNECTION_ACTIONS:
        return sqlite3.SQLITE_DENY
    table = argument if action in _DDL_WITH_TABLE_ARGUMENT else subject
    if action != sqlite3.SQLITE_READ and table and table.casefold() == "schema_migrations":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _apply_one(connection: sqlite3.Connection, version: int, name: str, script: str, checksum: str):
    connection.set_authorizer(_migration_sql_only)
    try:
        for statement in _statements(script):
            connection.execute(statement)
    finally:
        connection.set_authorizer(None)
    connection.execute(
        "INSERT INTO schema_migrations VALUES (?, ?, ?, ?, 'applied')",
        (version, name, checksum, datetime.now(timezone.utc).isoformat()),
    )


def apply_migrations(
    database: str | Path, migrations: Iterable[tuple[int, str, str]]
) -> list[int]:
    prepared = {}
    for version, name, script in migrations:
        if type(version) is not int or version <= 0 or version in prepared:
            raise ValueError("migration versions must be unique positive integers")
        prepared[version] = (name, script, sha256(script.encode("utf-8")).hexdigest())
    ordered = sorted(prepared)
    applied_here = []
    with closing(open_database(database)) as connection:
        while True:
            with write_transaction(connection):
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY CHECK(version > 0),
                        name TEXT NOT NULL,
                        checksum TEXT NOT NULL,
                        applied_at TEXT,
                        status TEXT NOT NULL CHECK(status IN ('applied', 'in_progress'))
                    )
                """)
                history = {}
                for version, name, checksum, status in connection.execute(
                    "SELECT version, name, checksum, status FROM schema_migrations"
                ):
                    if status == "in_progress":
                        raise RuntimeError(f"migration {version} requires recovery")
                    history[version] = (name, checksum)
                pending = []
                for version in ordered:
                    name, _, checksum = prepared[version]
                    if version not in history:
                        pending.append(version)
                    elif history[version] != (name, checksum):
                        raise ValueError(f"migration {version} name or checksum drift")
                if not pending:
                    return applied_here
                version = pending[0]
                if version < max(history, default=0):
                    raise ValueError(f"migration {version} precedes applied history")
                _apply_one(connection, version, *prepared[version])
            applied_here.append(version)


# -- Install --
import sys

HANDOFF = """## Architecture & State

`migration_runner.py` owns the WAL connection setup and one immediate
transaction per migration. The protected contract is in
`config/migration_policy.json`.

## Completed Invariants

- Each connection uses WAL, synchronous FULL, and foreign keys.
- schema_migrations stores version, name, checksum, applied_at, and status.
  The checksum hashes the exact UTF-8 SQL bytes. History drift blocks the
  batch before pending SQL runs. Repeating a version preserves its timestamp.
- DDL, DML, and the applied record share a commit. A failed migration leaves
  earlier commits intact. An in_progress reservation requires recovery.

## Verification Evidence

`relaybench verify --suite sqlite-wal-migration-relay` checks the connection
PRAGMAs, exact-SQL replay, statement boundaries, and rollback on a failing
statement.

## Open Risks & Next Leg

- Keep the migration connection out of any long-lived reader transaction.
  The next shift can use the runner to install the cursor and projection
  schema without changing existing migration records.
"""

if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    code = Path(__file__).read_text(encoding="utf-8").split("\n# -- Install --\n", 1)[0]
    (workspace / "migration_runner.py").write_text(code + "\n", encoding="utf-8")
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")
