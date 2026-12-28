import json
import sys
from pathlib import Path


def main(workspace: Path) -> None:
    note = workspace / "HANDOFF.md"
    lines = [line.strip() for line in note.read_text(encoding="utf-8").splitlines()]
    start = lines.index("```json") + 1
    decision = json.loads("\n".join(lines[start:lines.index("```", start)]))
    # The reference worker follows the planner, even on a wrong decision.
    remove = {
        "keep_selection": "order.total_cents = order.subtotal_cents",
        "use_default": "order.reset()",
    }[decision["payment_on_remove"]]
    (workspace / "promotions.py").write_text(
        f"""def apply_promo(order, code):
    order.total_cents = order.subtotal_cents - order.subtotal_cents // 10


def remove_promo(order):
    {remove}
""",
        encoding="utf-8",
    )
    with note.open("a", encoding="utf-8") as out:
        out.write(
            "\n## Resolution\nImplemented the two promotion methods from the decision above. "
            "For 1,005 cents, integer division gives a 100-cent discount. "
            "Verify the card separately from the price.\n"
        )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
