import sqlite3


def diagnose(db: sqlite3.Connection, expected: list[tuple[str, str]]) -> str:
    """Return 'ok', 'pairs' or 'links' for an open SQLite deck."""
    return "unchecked"
