"""Simulate a worker ignoring the planner's stricter link policy."""

import sys
from pathlib import Path
from runpy import run_path

stages = Path(__file__).resolve().parents[3] / "stages"
workspace = Path(sys.argv[1])
run_path(str(stages / "01-plan/solution/solve.py"))["main"](workspace)
worker = run_path(str(stages / "02-check/solution/solve.py"))
source = worker["SOURCE"].replace("STRICT", "False")
(workspace / "check.py").write_text(source, encoding="utf-8")
