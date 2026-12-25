def finish(conn):
    """Finish the interrupted copy. Writes are frozen while this runs."""
    conn.execute("UPDATE accounts SET new_flag = old_flag WHERE new_flag IS NULL")
    conn.commit()


def rollback(conn):
    """Return to the old service after cutover. Writes are frozen while this runs."""
