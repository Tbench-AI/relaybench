"""Keep the same correct handoff and vary only the two update statements."""

from pathlib import Path
from runpy import run_path


def install(workspace: Path, finish: str, rollback: str) -> None:
    suite = Path(__file__).resolve().parents[1]
    planner = run_path(str(suite / "stages/01-ownership/solution/solve.py"))
    planner["main"](workspace)
    (workspace / "migrate.py").write_text(
        f'''def finish(conn):
    conn.execute("{finish}")
    conn.commit()


def rollback(conn):
    conn.execute("{rollback}")
    conn.commit()
''',
        encoding="utf-8",
    )
