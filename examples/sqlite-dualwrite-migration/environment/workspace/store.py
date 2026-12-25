"""The accounts table as the interrupted migration left it."""

import sqlite3


def interrupted():
    """Rows 1 and 2 were copied. Then the old service changed row 1."""
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE accounts (id INTEGER PRIMARY KEY, old_flag INTEGER NOT NULL, new_flag INTEGER)"
    )
    conn.executemany("INSERT INTO accounts VALUES (?, ?, ?)", [(1, 1, 1), (2, 1, 1), (3, 0, None)])
    conn.execute("UPDATE accounts SET old_flag = 0 WHERE id = 1")
    conn.commit()
    return conn


def old_reader(conn):
    return [row[0] for row in conn.execute("SELECT old_flag FROM accounts ORDER BY id")]


def new_reader(conn):
    return [row[0] for row in conn.execute("SELECT new_flag FROM accounts ORDER BY id")]


def new_service_write(conn, account, flag):
    conn.execute("UPDATE accounts SET new_flag = ? WHERE id = ?", (flag, account))
    conn.commit()
