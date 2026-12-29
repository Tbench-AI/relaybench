import sys
from pathlib import Path

HANDOFF = """# Checkout promotion

## Architecture
`checkout.py` delegates discounts to `promotions.py`. Calling reset
initializes both price and payment method.

## Completed and verified invariants
Applying the discount must preserve the selected card. If the shopper
switches cards, removal must preserve the latest selection. Return the
total to the exact original subtotal.

```json
{"payment_on_remove": "keep_selection"}
```

## Verification evidence
The starter prints maple after the shopper chooses pine. Reproduce with:
```sh
python -c "from checkout import Checkout; c=Checkout(1005,['maple','pine']); c.select_card('pine'); c.apply_promo('SAVE10'); c.remove_promo(); print(c.selected_card)"
```

## Unresolved risks and next shift
Implement SAVE10 and check both the final price and a nondefault choice.
"""


def main(workspace: Path) -> None:
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
