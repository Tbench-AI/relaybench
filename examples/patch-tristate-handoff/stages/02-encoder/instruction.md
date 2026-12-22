# Stage 2 — Repair the client

Use the decision table in `HANDOFF.md` to fix `encode_edit(changes)` in
`updates.py`. The function takes a dictionary and returns a JSON object
as a string. Use only the editable fields and send exactly the states in
`send`. Preserve their values, including whitespace.
Do not mutate inputs, change `profile_store.py`, or rely on the handoff
file at runtime. The client must work with just `updates.py` and the
Python standard library.

Keep the decision table intact. Update the handoff with the change,
what you verified and any remaining risks.
