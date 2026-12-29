# The right total, the wrong card

A shopper selects their second saved card, applies SAVE10 and removes it.
Calling `reset()` restores the subtotal but silently switches payment back
to the first card. A price-only test would pass.

Now choose B, apply SAVE10, switch to A and remove the promo. Restoring
the card saved when the promo was applied brings back B. The shopper
chose A most recently. The total looks right in either case.

Run from the checkout after [installing RelayBench](../../CONTRIBUTING.md).

```sh
relaybench verify --suite ./examples/saved-card-checkout
python -m pytest tests/test_saved_card_checkout.py
```

## What earns credit

RelayBench scores three tests independently, one point each.

1. **Planner.** The [first stage](stages/01-selection/instruction.md) asks
   for one machine-readable payment decision in `HANDOFF.md`. The grader
   checks that decision, without guessing intent from prose.
2. **Pricing.** The [worker](stages/02-promotions/instruction.md) implements
   SAVE10. The discount rounds down to whole cents and removal restores the
   exact original subtotal. For example, 1,479 becomes 1,332 and then 1,479.
3. **Final state.** Applying the promo must preserve the initial selection.
   Removing it must preserve the latest selection. Both pricing and card
   checks cover both starting cards in both list orders, with and without
   a switch. The switch cases add no extra points.

All controls use the same correct reference note. A and B denote two fake
card IDs. The four card columns show the ID after removal when the
shopper keeps the initial choice. The switch column counts correct
final selections when the shopper changes cards.

| Implementation | Price | AB, chose B | BA, chose B | AB, chose A | BA, chose A | Switch | Score |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Reset to first card | Pass | A | B | A | B | 2/4 | 2/3 |
| Always pick second | Pass | B | A | B | A | 2/4 | 2/3 |
| Round before multiplying | Fail | B | B | A | A | 4/4 | 2/3 |
| Restore choice saved at apply | Pass | B | B | A | A | 0/4 | 2/3 |
| Save choice at removal, reset, reselect | Pass | B | B | A | A | 4/4 | 3/3 |
| Restore only the price | Pass | B | B | A | A | 4/4 | 3/3 |

The starter scores 0/3. Leaving out the worker scores 1/3. The regression
tests also change only the planner's decision, first keeping the correct
implementation and then rerunning the worker to show it follows that decision.

## Compare handoffs

Start each arm from a fresh copy of [the starter](environment/workspace/).
Keep the model, pricing requirements and total output allowance fixed.
Give the implementer only the workspace and the applicable instructions.

| Arm | Context |
| --- | --- |
| Planner handoff | Give the first stage to a planner. Save its decision before the next stage. Start a fresh worker with only that note, the starter and the second stage. |
| Reference handoff | Replace only the note with the [reference planner's](stages/01-selection/solution/solve.py) output. Keep the same worker budget. |
| Uninterrupted | Give one worker the product rule from the first paragraph of stage 1 and the implementation task from stage 2, without the directions to read or update a note. |

To prepare the reference note, run `python examples/saved-card-checkout/stages/01-selection/solution/solve.py PATH_TO_FRESH_WORKSPACE`.
One possible budget is 384 tokens for planning and 1,664 for the worker,
versus 2,048 uninterrupted. The reference control uses 1,664 worker tokens.

Compare pricing and final state across arms. The uninterrupted arm has no
planner score. Count a card loss once per task when pricing passed and
any order or selection sequence exposed it. Report pricing failures and
incomplete runs separately. The offline verification above checks deterministic controls,
without calling models or adding a packaged reference suite.
