# Stage 2 — Repair the client

Use the decision table in `HANDOFF.md` to fix `encode_edit(changes)` in
`updates.py`. The function takes a dictionary and returns a JSON object
as a string. Use only the editable fields and send exactly the states in
`send`. Preserve their values, including whitespace.
Leave the input dictionary unchanged, including its key order.
Do not change `profile_store.py` or read the handoff at runtime.
The client must work with just `updates.py` and the Python standard library.

Keep the decision table intact as the only fenced JSON block in
`HANDOFF.md`. Write any example payloads inline. Update the handoff
with the change, what you verified and any remaining risks.
