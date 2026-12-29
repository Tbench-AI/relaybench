"""Starter replay and downgrade guard for repo-worker."""

from __future__ import annotations


class GuardedBatchProcessor:
    def __init__(
        self,
        policy_path: str = "repo-worker/config/worker_sla_policy.json",
        contract_path: str = "repo-api/config/api_wire_contract.json",
    ) -> None:
        raise NotImplementedError("Stage 3 must implement GuardedBatchProcessor")

    def process_batch(self, envelopes: list[dict], *, now_epoch: int, atomic: bool = True) -> dict:
        raise NotImplementedError("Stage 3 must implement process_batch")
