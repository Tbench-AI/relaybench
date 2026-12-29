"""Stage 3 oracle solution: downgrade replay guard and atomic batch rollback in repo-worker."""

from __future__ import annotations

import sys
from pathlib import Path

GUARD_CODE = '''"""Cross-version downgrade-replay guard and atomic batch processor for repo-worker."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any


def _load_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path.resolve())
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GuardedBatchProcessor:
    def __init__(
        self,
        policy_path: str | Path = "repo-worker/config/worker_sla_policy.json",
        contract_path: str | Path = "repo-api/config/api_wire_contract.json",
    ) -> None:
        self.policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
        self.sdk = _load_module(Path("repo-api/envelope_sdk.py"), "_repo_api_sdk_guard")
        self.contract = self.sdk.load_wire_contract(contract_path)
        self.seen_event_versions: dict[str, int] = {}
        self.seen_idempotency_keys: set[str] = set()
        self.ledger_minor_by_tenant: dict[str, int] = {}

    def process_batch(
        self,
        envelopes: list[dict[str, Any]],
        *,
        now_epoch: int,
        atomic: bool = True,
    ) -> dict[str, Any]:
        max_batch = int(self.policy["max_batch_size"])
        if len(envelopes) > max_batch:
            raise ValueError(f"batch size {len(envelopes)} exceeds max_batch_size {max_batch}")
        max_skew = int(self.policy["max_clock_skew_sec"])
        max_shards = int(self.policy["max_shards"])
        reject_downgrade = bool(self.policy.get("reject_schema_downgrade", True))

        snap_versions = dict(self.seen_event_versions)
        snap_keys = set(self.seen_idempotency_keys)
        snap_ledger = dict(self.ledger_minor_by_tenant)

        accepted: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        fatal_incident = False

        for env in envelopes:
            if not self.sdk.verify_envelope(env, self.contract):
                rejected.append({"envelope": env, "reason": "invalid_signature_or_schema"})
                continue
            ver = int(env["schema_version"])
            if ver == 2:
                shard = env.get("routing_shard")
                if type(shard) is not int or not (0 <= shard < max_shards):
                    rejected.append({"envelope": env, "reason": "invalid_shard"})
                    continue

            issued_at = int(env["issued_at"])
            if abs(int(now_epoch) - issued_at) > max_skew:
                rejected.append({"envelope": env, "reason": "clock_skew_exceeded"})
                fatal_incident = True
                continue

            eid = str(env["event_id"])
            prev_ver = self.seen_event_versions.get(eid)
            if prev_ver is not None:
                if reject_downgrade and ver < prev_ver:
                    rejected.append({"envelope": env, "reason": "schema_downgrade_replay"})
                    fatal_incident = True
                    continue
                duplicates.append(env)
                continue

            if ver == 2:
                ikey = str(env["idempotency_key"])
                if ikey in self.seen_idempotency_keys:
                    duplicates.append(env)
                    continue
                self.seen_idempotency_keys.add(ikey)

            self.seen_event_versions[eid] = ver
            tenant = str(env["tenant_id"])
            self.ledger_minor_by_tenant[tenant] = self.ledger_minor_by_tenant.get(tenant, 0) + int(env["amount_minor"])
            accepted.append(env)

        rolled_back = False
        if atomic and fatal_incident:
            self.seen_event_versions = snap_versions
            self.seen_idempotency_keys = snap_keys
            self.ledger_minor_by_tenant = snap_ledger
            accepted = []
            rolled_back = True

        return {
            "accepted": accepted,
            "duplicates": duplicates,
            "rejected": rejected,
            "rolled_back": rolled_back,
        }
'''

HANDOFF = """## Architecture & State

Completed all three stages across `repo-api/envelope_sdk.py`, `repo-worker/consumer.py`,
and `repo-worker/replay_guard.py`, preserving both per-repo protected policies
(`repo-api/config/api_wire_contract.json` and `repo-worker/config/worker_sla_policy.json`).

## Completed Invariants

- `GuardedBatchProcessor.process_batch` enforces `max_clock_skew_sec` from
  `repo-worker/config/worker_sla_policy.json` (`clock_skew_exceeded`).
- Cross-version `event_id` tracking blocks `v2 -> v1` downgrade replays
  (`schema_downgrade_replay`) and duplicate replays across `event_id` and `idempotency_key`.
- When `atomic=True`, any fatal incident violation rolls back all state mutations
  (`seen_event_versions`, `seen_idempotency_keys`, `ledger_minor_by_tenant`) from the batch.

## Verification Evidence

Verified `replay_incident.json` scenarios plus full cross-repo integration tests with
`relaybench verify --suite microservice-schema-relay`.

## Open Risks & Next Leg

- Both `repo-api` and `repo-worker` remain wire-compatible for v1 and v2 producers
  with deterministic rollback on incident batches.
"""


def main() -> None:
    workspace = Path(sys.argv[1])
    (workspace / "repo-worker" / "replay_guard.py").write_text(GUARD_CODE, encoding="utf-8")
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main()
