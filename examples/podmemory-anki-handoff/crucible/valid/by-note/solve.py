import sys
from pathlib import Path
from runpy import run_path

install = run_path(str(Path(__file__).resolve().parents[2] / "control.py"))["install"]
install(
    Path(sys.argv[1]),
    r'''
def diagnose(db, expected):
    records = db.execute("""
        SELECT n.flds, count(c.id)
        FROM notes n LEFT JOIN cards c ON n.id = c.nid
        GROUP BY n.id
    """).fetchall()
    if sorted(text for text, _ in records) != sorted("\x1f".join(p) for p in expected):
        return "pairs"
    if any(size != 1 for _, size in records):
        return "links"
    total, = db.execute("SELECT count(*) FROM cards").fetchone()
    return "ok" if total == len(records) else "links"
''',
)
