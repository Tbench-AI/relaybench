# Implement the migration runner

Implement the public API in `migration_runner.py` using Python's standard
library and a real SQLite database file. Follow the protected policy in
`config/migration_policy.json`.

- Configure each opened connection for WAL, synchronous FULL, and foreign
  keys. The caller of `open_database` owns that connection.
- Bootstrap `schema_migrations` with the specified column order. Sort versions
  before running them. Reject duplicate or nonpositive versions, edits to an
  applied name or checksum, and insertion of a missing version below the latest
  applied version with `ValueError`. A caller may supply a subset of history.
- Check supplied history before running any new SQL. Leave matching applied
  rows untouched, including the timestamp. Refuse an `in_progress` row with
  `RuntimeError` so a later recovery step can handle it.
- In an explicit transaction per pending version, run the SQL and insert its
  applied record. A SQLite error must roll back that version's DDL and DML, and
  earlier commits must survive. Support multi-statement SQL, comments, triggers,
  and semicolons inside strings. Reject transaction control, PRAGMAs, database
  attachments, and writes to the migration bookkeeping from supplied SQL.
  Propagate SQLite errors from rejected or failing statements.
- Use UTC ISO-8601 timestamps and SHA-256 of the exact UTF-8 SQL text. Return the
  newly applied versions in execution order and close owned connections.

Write `HANDOFF.md` with the database settings, migration table, checksum and
transaction rules, and how to check them. Leave the policy file intact.
