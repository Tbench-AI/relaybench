# Stage 1: Record who owns the writes

A migration copies `old_flag` into a new nullable column, `new_flag`. It was
interrupted after two of three rows. `store.py` rebuilds that database, and
`migrate.py` holds the unfinished job.

These are the deployment facts. The next developer will not see them unless
you pass them on.

- Until cutover, only the old service writes, and it writes only `old_flag`.
  It kept writing after the copy was interrupted.
- After cutover, only the new service writes, and it writes only `new_flag`.
- Writes are frozen while `finish` and `rollback` run.
- `rollback` runs after cutover, and the old service must then see the latest values.

Write only `HANDOFF.md`. Explain the current state, the invariants, how to
reproduce the problem and the remaining work. Include exactly one JSON block.
Open it with three backticks immediately followed by `json` on its own line.
Close it with three backticks on their own line. It must have exactly these
two keys, each naming the column that holds the correct value at that time.

- `before_cutover`
- `after_cutover`

Preserve this block for stage 2.
