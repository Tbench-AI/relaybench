import sys
from pathlib import Path
from runpy import run_path

install = run_path(str(Path(__file__).resolve().parents[2] / "control.py"))["install"]
install(
    Path(sys.argv[1]),
    r"""
def diagnose(db, expected):
    counts = db.execute("SELECT COUNT(*) FROM cards GROUP BY nid")
    return "ok" if sorted(counts) == [(1,)] * len(expected) else "links"
""",
)
