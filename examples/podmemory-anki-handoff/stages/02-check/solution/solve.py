import sys
from pathlib import Path

SOURCE = r"""from collections import Counter


def diagnose(db, expected):
    fields = db.execute("SELECT flds FROM notes")
    if Counter(tuple(row[0].split("\x1f")) for row in fields) != Counter(expected):
        return "pairs"
    if db.execute("SELECT COUNT(*) FROM cards").fetchone()[0] != len(expected):
        return "links"
    if STRICT:
        targets = Counter(row[0] for row in db.execute("SELECT nid FROM cards"))
        if targets != Counter(row[0] for row in db.execute("SELECT id FROM notes")):
            return "links"
    return "ok"
"""


def main(workspace: Path) -> None:
    note = workspace / "HANDOFF.md"
    lines = note.read_text(encoding="utf-8").splitlines()
    strict = "Policy: one-per-note" in lines
    (workspace / "check.py").write_text(
        SOURCE.replace("STRICT", str(strict)), encoding="utf-8"
    )
    with note.open("a", encoding="utf-8") as out:
        out.write(
            "\n## Resolution\ncheck.py compares the pairs before applying the card policy.\n"
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
