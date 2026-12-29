# Recover an interrupted WAL deployment

Read the injected `torn_checkpoint_incident.json` and the previous handoff.
Implement `recover_from_interrupted_tx(database) -> dict` in
`wal_recovery.py`. The deployment has the previous schema plus the journal
table from the incident bundle.

- Let SQLite open the WAL and ignore transactions without a commit frame. A
  durable `in_progress` migration record is a reservation under this
  deployment's protocol. Delete those records and leave applied migrations
  and the durable backfill cursor unchanged.
- In the same immediate transaction, process the durable journal in sequence
  order. Discard rows with `committed = 0`. Count repeated committed event
  IDs with the same payload as duplicates. A repeated committed event ID
  with a different payload fails the entire reconciliation with `ValueError`.
  Drain the journal in the same commit as the recovered projection.
- Project only records whose account ID, amount, and revision still match
  `accounts`. Stale or deleted account events have no effect. An unchanged
  projection is a no-op even if a previous event is delivered again.
- After the transaction, check `PRAGMA integrity_check` and run
  `PRAGMA wal_checkpoint(TRUNCATE)`. Raise `RuntimeError` if integrity is
  unhealthy or the checkpoint is busy. A busy checkpoint leaves the committed
  reconciliation safe to retry once the reader releases its snapshot.
- Return a dict with exactly these keys: `interrupted_versions` (sorted list),
  `discarded` (staging rows), `duplicates` (redundant committed records),
  `replayed` (projection changes), `integrity` (the string `"ok"`), and
  `checkpoint` (SQLite's three-integer result tuple). Close the connection
  before returning.

Update `HANDOFF.md` with verification of the recovery and how to retry a busy
checkpoint and resume normal migrations.
