import sys
from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    controls = run_path(str(Path(__file__).resolve().parents[2] / "control.py"))
    controls["install"](Path(sys.argv[1]), "value is not None")
