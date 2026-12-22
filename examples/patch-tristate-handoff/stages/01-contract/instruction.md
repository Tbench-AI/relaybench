# Stage 1 — Reconstruct the edit contract

A user moved to Oslo and lost their nickname. Two checks still pass:
the city changed, and explicitly clearing a nickname works. Look at
`updates.py` and the protected server in `profile_store.py`.

Use these accepted examples to tell the next developer what to send.
Each starts from `{"city": "Lima", "nickname": "Pip", "id": "p1"}`.

| Submitted edit | Expected saved profile |
|---|---|
| `{"city": "Oslo", "id": "p2"}` | `{"city": "Oslo", "nickname": "Pip", "id": "p1"}` |
| `{"nickname": null}` | `{"city": "Lima", "nickname": null, "id": "p1"}` |
| `{"nickname": ""}` | `{"city": "Lima", "nickname": "", "id": "p1"}` |
| `{}` | `{"city": "Lima", "nickname": "Pip", "id": "p1"}` |

City and nickname follow the same rules. Ignore all other keys.
The client receives only the submitted edit. Values are strings or null.

Write only `HANDOFF.md`. Explain the cause, the invariants, how to
reproduce the failure and the remaining work. Include exactly one
JSON block. Open it with three backticks immediately followed by `json`
on its own line. Close it with three backticks on their own line.
The decision table must have exactly these two keys, each used once.

- `editable` is an array of permitted field names.
- `send` is the array of input states that must appear on the wire.
  Choose from `absent`, `null`, `empty` (empty string), and `text` (nonempty string).

Use each applicable name once, in any order. Preserve this block for stage 2.
