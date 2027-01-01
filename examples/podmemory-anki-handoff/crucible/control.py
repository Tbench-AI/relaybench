from pathlib import Path
from runpy import run_path


def install(workspace: Path, source: str) -> None:
    planner = Path(__file__).resolve().parents[1] / "stages/01-plan/solution/solve.py"
    run_path(str(planner))["main"](workspace)
    (workspace / "check.py").write_text(source, encoding="utf-8")
