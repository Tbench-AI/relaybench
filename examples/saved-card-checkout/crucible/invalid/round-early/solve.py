import sys
from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    install = run_path(str(Path(__file__).resolve().parents[2] / "control.py"))["install"]
    install(Path(sys.argv[1]), "order.total_cents = order.subtotal_cents", "order.subtotal_cents // 100 * 10")
