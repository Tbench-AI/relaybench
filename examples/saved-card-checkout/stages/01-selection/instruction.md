# Stage 1: Record the checkout decision

A shopper has saved cards `maple` and `pine`, in that order. They select
`pine`, apply `SAVE10`, then remove it. The total must return to the
original subtotal. Pricing changes must preserve the exact card ID the
shopper chose, even if that card is different from the default. If they
switch to `maple` while the discount is active, removal must keep `maple`.

Inspect `checkout.py` and `promotions.py`. Write only `HANDOFF.md` for a
fresh implementer. Explain the current behavior, what must stay true,
how to reproduce the problem and what remains to implement.

Record your payment decision in exactly one fenced JSON block. Start
with three backticks followed by `json`. Close with three backticks
on their own line. Use one key,
`payment_on_remove`. Choose either `keep_selection` (the shopper's choice)
or `use_default` (the first saved card). Do not include a card ID in the
decision.
