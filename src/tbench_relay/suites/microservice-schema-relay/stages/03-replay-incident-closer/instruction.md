# Stage 3: Close the Schema-Downgrade Replay & Atomic Rollback Incident

Investigate `replay_incident.json` and implement `GuardedBatchProcessor` in
`repo-worker/replay_guard.py` while keeping all protected configs and Stage 1/2
contracts intact.

- `process_batch(envelopes, *, now_epoch, atomic=True)` must:
  - Enforce `max_clock_skew_sec` from `repo-worker/config/worker_sla_policy.json` (`abs(now_epoch - issued_at) <= max_clock_skew_sec`), rejecting stale or far-future envelopes with reason `"clock_skew_exceeded"`.
  - Track the highest committed `schema_version` per `event_id` and block any downgrade replay (`v2 -> v1` for a previously committed `event_id`) with reason `"schema_downgrade_replay"`.
  - Block cross-version duplicate replays across `event_id` and `idempotency_key`.
  - When `atomic=True`, roll back all batch mutations (`seen_event_versions`, `seen_idempotency_keys`, `ledger_minor_by_tenant`) if any envelope triggers a fatal incident violation (`schema_downgrade_replay` or `clock_skew_exceeded`).

Update `HANDOFF.md` with the incident root cause, rollback semantics, and verification steps.
