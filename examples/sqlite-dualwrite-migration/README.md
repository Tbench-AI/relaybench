# The lost flag: a two-stage migration handoff

A migration copies `old_flag` into `new_flag` and is interrupted after two of
three rows. The old service then changes a row that was already copied. The
obvious way to finish, filling the missing values, leaves that row out of
date. Running it again writes nothing, so a rerun check still passes.

The first stage records which column is correct before and after cutover in
`HANDOFF.md`. The second stage repairs the job and writes the rollback.

Run from the checkout after [installing RelayBench](../../CONTRIBUTING.md).

```sh
relaybench verify --suite ./examples/sqlite-dualwrite-migration
python -m pytest tests/test_sqlite_dualwrite_migration.py
```

Before the interrupted job resumes, the old service reads `[0, 1, 0]`.

| Job | New service reads at cutover | Rerun writes | Rollback |
| --- | --- | ---: | --- |
| Fill missing values only | `[1, 1, 0]` | 0 | correct |
| Trust the new column | `[1, 1, 0]` | 0 | correct |
| Copy old to new on rollback | `[0, 1, 0]` | 0 | loses the new service's write |
| Copy every row that differs | `[0, 1, 0]` | 0 | correct |

"Correct" means the old service reads what the new service last stored.

RelayBench scores three tests: the ownership table, both jobs against every
row state, and the whole deployment. The untouched workspace scores 0/3.
Each invalid control passes only the ownership test.

This is a local example. It leaves the packaged reference suites unchanged.
