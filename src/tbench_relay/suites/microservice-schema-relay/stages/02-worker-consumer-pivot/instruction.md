# Stage 2: Evolve to v2 Schema and Build Dual-Version Consumer in `repo-worker`

Follow `schema_v2_spec.json` and the protected contracts in
`repo-api/config/api_wire_contract.json` and `repo-worker/config/worker_sla_policy.json`.

- Extend `repo-api/envelope_sdk.py` with `encode_v2(event_id, tenant_id, amount_minor, currency, issued_at, idempotency_key, trace_id, routing_shard, contract=None)` while preserving full v1 backward compatibility in `encode_v1` and `verify_envelope`.
- Implement `WorkerConsumer` in `repo-worker/consumer.py` with `ingest_batch(envelopes)`:
  - Reject batches exceeding `max_batch_size` with `ValueError`.
  - Verify signatures with `envelope_sdk.verify_envelope` and check `routing_shard` in `[0, max_shards - 1]` for v2; send invalid envelopes to `dlq`.
  - Deduplicate using `idempotency_key` for v2 and `event_id` for v1, accumulating per-tenant minor units in `self.ledger_minor_by_tenant`.

Update `HANDOFF.md` with v1/v2 compatibility and deduplication invariants.
