# Stage 2: Finish the migration

Use the ownership table in `HANDOFF.md` to repair `finish(conn)` and write
`rollback(conn)` in `migrate.py`. Both take an open SQLite connection.

- `finish` runs just before cutover. Afterwards both columns must match.
- `rollback` runs after the new service has been writing. Afterwards the old
  service must read the latest values.
- Neither may change a value in the column that is correct at that time.
- Running either one again must write no rows.

Do not change `store.py` or read the handoff at runtime. Use only the Python
standard library. Keep the ownership table intact as the only fenced JSON
block in `HANDOFF.md`, and update the handoff with the change, what you
verified and any remaining risks.
