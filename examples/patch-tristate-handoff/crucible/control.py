"""Keep the same correct handoff and vary only the client predicate."""

from pathlib import Path
from runpy import run_path


def install(workspace: Path, predicate: str = "") -> None:
    suite = Path(__file__).resolve().parents[1]
    planner = run_path(str(suite / "stages/01-contract/solution/solve.py"))
    planner["main"](workspace)
    condition = f" and {predicate}" if predicate else ""
    (workspace / "updates.py").write_text(
        f"""import json


def encode_edit(changes):
    patch = {{}}
    for field, value in changes.items():
        if field in ("city", "nickname"){condition}:
            patch[field] = value
    return json.dumps(patch)
""",
        encoding="utf-8",
    )
