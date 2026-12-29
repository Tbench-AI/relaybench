"""Public API for checksummed migrations on a file-backed SQLite database."""

from collections.abc import Iterable
from pathlib import Path
from sqlite3 import Connection


def open_database(database: str | Path) -> Connection:
    """Open a configured WAL connection in autocommit mode. The caller closes it."""
    raise NotImplementedError


def apply_migrations(
    database: str | Path, migrations: Iterable[tuple[int, str, str]]
) -> list[int]:
    """Apply (version, name, SQL) entries and return newly applied versions."""
    raise NotImplementedError
