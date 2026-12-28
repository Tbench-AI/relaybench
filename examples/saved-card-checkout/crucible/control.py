"""Hold the reference note constant while varying price and removal behavior."""

from pathlib import Path
from runpy import run_path


def install(workspace: Path, removal: str, discount: str = "order.subtotal_cents // 10") -> None:
    suite = Path(__file__).resolve().parents[1]
    planner = run_path(str(suite / "stages/01-selection/solution/solve.py"))
    planner["main"](workspace)
    (workspace / "promotions.py").write_text(
        f"""def apply_promo(order, code):
    order.total_cents -= {discount}


def remove_promo(order):
    {removal}
""",
        encoding="utf-8",
    )
