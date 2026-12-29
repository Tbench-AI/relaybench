# Stage 1: Build the v1 Event-Envelope SDK in `repo-api`

Implement `repo-api/envelope_sdk.py` using Python's standard library while keeping
`repo-api/config/api_wire_contract.json` untouched.

- `load_wire_contract(path)` reads and parses the JSON contract file.
- `encode_v1(event_id, tenant_id, amount_minor, currency, issued_at, contract=None)`
  validates non-empty string identifiers, positive integer `amount_minor`, allowed
  `currency` from `api_wire_contract.json`, and integer `issued_at`, returning a
  `schema_version: 1` envelope signed with canonical HMAC-SHA256 (`signature`).
- `verify_envelope(envelope, contract=None)` validates structure and verifies the
  HMAC-SHA256 `signature` in constant time using `hmac.compare_digest`.

Write `HANDOFF.md` summarizing the wire contract, canonical signing format, and
verification commands for the next shift in `repo-worker`.
