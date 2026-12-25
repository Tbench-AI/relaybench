import sys
from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    controls = run_path(str(Path(__file__).resolve().parents[2] / "control.py"))
    controls["install"](
        Path(sys.argv[1]),
        finish="UPDATE accounts SET old_flag = COALESCE(new_flag, old_flag), new_flag = COALESCE(new_flag, old_flag) WHERE new_flag IS NOT old_flag",
        rollback="UPDATE accounts SET old_flag = new_flag WHERE old_flag IS NOT new_flag",
    )
