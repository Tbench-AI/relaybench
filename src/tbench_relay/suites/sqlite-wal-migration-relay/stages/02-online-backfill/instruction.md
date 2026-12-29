# Resume an online backfill

The deployment now has the live account table and the version 2 schema described
in the injected `backfill_spec.json`. Use the existing migration runner to
install that schema when setting up a database. The following functions
operate on a database with that schema already installed.

Implement `online_backfill.py` with two functions:

- `backfill_batch(database, batch_size) -> tuple[int, bool]` copies at most
  `batch_size` rows, which must be a positive integer. Return the durable
  cursor and whether the job is complete. With no checkpoint, start at 0.
  Use one immediate transaction for the copied rows and cursor. The source
  remains authoritative. New writes and inserts may land on either side of
  the cursor between batches, so once the forward range is empty, repair
  missing or differing projections in ascending ID order. Preserve the
  forward cursor during repairs. A call that sees no remaining work marks
  the job complete. Calls after completion return the same cursor and true
  without writing. Continuous synchronization after completion is outside
  this job's lifecycle.
- `rollback_backfill(database) -> int` atomically removes the unfinished
  job's projection and cursor, returning the number of derived rows removed.
  With a missing or completed checkpoint, return 0. Application writers own
  `accounts` throughout. Preserve their writes and all migration history.

Close owned connections and update `HANDOFF.md` with the exact cursor,
completion boundary, and rollback contract.
