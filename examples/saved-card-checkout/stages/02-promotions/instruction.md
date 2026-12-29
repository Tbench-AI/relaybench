# Stage 2: Implement SAVE10

Complete `apply_promo(order, code)` and `remove_promo(order)` in
`promotions.py`. Use the payment decision from `HANDOFF.md`. Keep that
decision intact and append what you changed and checked.

Each order starts with a nonnegative integer subtotal in cents and two
distinct saved cards. A shopper selects one, applies `SAVE10` once, may
switch to the other card, then removes the promo once.
Deduct 10% of the subtotal, rounding the discount down
to whole cents. Removal must restore the exact original total. For
example, 1,005 cents becomes 905 cents and returns to 1,005 cents.

Use the existing interface. Leave `checkout.py` and the original order
inputs unchanged. The implementation must work without reading the
handoff at runtime. Only the Python standard library is available.
