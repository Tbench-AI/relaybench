import sys
from pathlib import Path

HANDOFF = """# Flag migration

## Architecture
`migrate.py` copies `old_flag` into `new_flag`. `store.py` rebuilds the
database as the interrupted copy left it.

## Completed and verified invariants
Rows 1 and 2 were copied. The old service then changed row 1, so a filled
`new_flag` can still be out of date. Trust the column named below.

```json
{"before_cutover": "old_flag", "after_cutover": "new_flag"}
```

## Verification evidence
Run this in the workspace. The starter prints [0, 1, 0] [1, 1, 0].
```sh
python -c "import store, migrate; c = store.interrupted(); migrate.finish(c); print(store.old_reader(c), store.new_reader(c))"
```

## Unresolved risks and next shift
Repair `finish` and write `rollback`. A rerun that writes nothing does not
prove the values are right.
"""


def main(workspace: Path) -> None:
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
