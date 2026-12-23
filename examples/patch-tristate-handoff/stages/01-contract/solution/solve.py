import sys
from pathlib import Path

HANDOFF = """# Profile edits

## Architecture
In `updates.py`, dict.get turns an absent key into null.
The overlay in `profile_store.py` then replaces a saved value.

## Completed and verified invariants
An omitted field stays unchanged. Null clears a field. An empty
string replaces the old text. Ignore keys outside the editable list.

```json
{"editable": ["city", "nickname"], "send": ["null", "empty", "text"]}
```

## Verification evidence
Run this in the workspace. The starter prints None instead of Pip.
```sh
python -c "from profile_store import save; print(save({'nickname':'Pip'}, {'city':'Oslo'})['nickname'])"
```

## Unresolved risks and next shift
Repair the encoder. Filtering by truthiness would discard real edits.
"""


def main(workspace: Path) -> None:
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
