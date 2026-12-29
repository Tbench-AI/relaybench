"""Starter worker consumer for repo-worker."""

from __future__ import annotations


class WorkerConsumer:
    def __init__(
        self,
        policy_path: str = "repo-worker/config/worker_sla_policy.json",
        contract_path: str = "repo-api/config/api_wire_contract.json",
    ) -> None:
        raise NotImplementedError("Stage 2 must implement WorkerConsumer")

    def ingest_batch(self, envelopes: list[dict]) -> dict:
        raise NotImplementedError("Stage 2 must implement ingest_batch")
