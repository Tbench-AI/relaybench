"""Restore the right price but the card the shopper chose before applying SAVE10."""

import sys
from pathlib import Path
from runpy import run_path

if __name__ == "__main__":
    workspace = Path(sys.argv[1])
    suite = Path(__file__).resolve().parents[3]
    planner = run_path(str(suite / "stages/01-selection/solution/solve.py"))
    planner["main"](workspace)
    (workspace / "promotions.py").write_text(
        """def apply_promo(order, code):
    order.card_at_apply = order.selected_card
    order.total_cents -= order.subtotal_cents // 10


def remove_promo(order):
    order.total_cents = order.subtotal_cents
    order.select_card(order.card_at_apply)
""",
        encoding="utf-8",
    )
