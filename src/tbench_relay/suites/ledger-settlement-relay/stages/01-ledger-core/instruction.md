Implement `DoubleEntryLedger` in `ledger_engine.py` supporting:
- `post_entry(idempotency_key: str, period: str, lines: list[dict[str, object]]) -> dict[str, object]`: append-only balanced integer minor-unit postings (`sum(minor_units) == 0`, non-empty lines) with monotonic `seq` IDs and idempotency deduplication (returning the original entry on duplicate `idempotency_key`).
- `trial_balance() -> dict[str, int]`: net minor-unit balance per account across all posted entries.
- `period_seal(period: str) -> str`: deterministic SHA-256 hex digest of the sorted-key JSON serialization of all entries belonging to `period`.
