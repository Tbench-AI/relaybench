import sys
from pathlib import Path

PLAN = """# Study deck export

## Architecture
Join cards.nid to notes.id in schema.sql. Split notes.flds on U+001F.

## Completed and verified invariants
Policy: one-per-note
Compare the multiset of question and answer pairs before checking links.
Changing the order of whole pairs preserves the study material.

## Verification evidence
With two notes, a pair of cards referencing the first note gives counts
2 and 0 instead of 1 and 1, even though both tables contain two rows.

## Unresolved risks and next shift
Implement diagnose in check.py. Test missing questions and swapped answers
separately. Do not apply this policy to decks with multiple card templates.
"""


def main(workspace: Path) -> None:
    (workspace / "HANDOFF.md").write_text(PLAN, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
