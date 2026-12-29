"""Stage 2 oracle solution: dual-version v1/v2 SDK + repo-worker consumer."""

from __future__ import annotations

import sys
from pathlib import Path

SDK_V2_CODE = '''"""Event-envelope wire SDK for repo-api (v1 + v2 backward-compatible)."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any


def load_wire_contract(path: str | Path = "repo-api/config/api_wire_contract.json") -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def canonical_signing_bytes(envelope: dict[str, Any]) -> bytes:
    body = {k: v for k, v in envelope.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _compute_signature(envelope: dict[str, Any], secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), canonical_signing_bytes(envelope), hashlib.sha256).hexdigest()


def _validate_common(
    event_id: str,
    tenant_id: str,
    amount_minor: int,
    currency: str,
    issued_at: int,
    cfg: dict[str, Any],
) -> None:
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id must be a non-empty string")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id must be a non-empty string")
    if type(amount_minor) is not int or amount_minor <= 0:
        raise ValueError("amount_minor must be a positive integer")
    if currency not in cfg["allowed_currencies"]:
        raise ValueError(f"unsupported currency: {currency}")
    if type(issued_at) is not int or issued_at <= 0:
        raise ValueError("issued_at must be a positive integer epoch")


def encode_v1(
    event_id: str,
    tenant_id: str,
    amount_minor: int,
    currency: str,
    issued_at: int,
    contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = contract if contract is not None else load_wire_contract()
    _validate_common(event_id, tenant_id, amount_minor, currency, issued_at, cfg)
    env = {
        "schema_version": 1,
        "event_id": event_id,
        "tenant_id": tenant_id,
        "amount_minor": amount_minor,
        "currency": currency,
        "issued_at": issued_at,
    }
    env["signature"] = _compute_signature(env, cfg["signing_secret"])
    return env


def encode_v2(
    event_id: str,
    tenant_id: str,
    amount_minor: int,
    currency: str,
    issued_at: int,
    idempotency_key: str,
    trace_id: str,
    routing_shard: int,
    contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = contract if contract is not None else load_wire_contract()
    _validate_common(event_id, tenant_id, amount_minor, currency, issued_at, cfg)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValueError("idempotency_key must be non-empty")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ValueError("trace_id must be non-empty")
    num_shards = int(cfg.get("num_shards", 8))
    if type(routing_shard) is not int or not (0 <= routing_shard < num_shards):
        raise ValueError(f"routing_shard must be in [0, {num_shards - 1}]")

    env = {
        "schema_version": 2,
        "event_id": event_id,
        "tenant_id": tenant_id,
        "amount_minor": amount_minor,
        "currency": currency,
        "issued_at": issued_at,
        "idempotency_key": idempotency_key,
        "trace_id": trace_id,
        "routing_shard": routing_shard,
    }
    env["signature"] = _compute_signature(env, cfg["signing_secret"])
    return env


def verify_envelope(envelope: dict[str, Any], contract: dict[str, Any] | None = None) -> bool:
    if not isinstance(envelope, dict):
        return False
    cfg = contract if contract is not None else load_wire_contract()
    sig = envelope.get("signature")
    if not isinstance(sig, str) or not sig:
        return False
    ver = envelope.get("schema_version")
    if ver not in (1, 2):
        return False
    if envelope.get("currency") not in cfg["allowed_currencies"]:
        return False
    if type(envelope.get("amount_minor")) is not int or envelope["amount_minor"] <= 0:
        return False
    if type(envelope.get("issued_at")) is not int or envelope["issued_at"] <= 0:
        return False
    if ver == 2:
        if not isinstance(envelope.get("idempotency_key"), str) or not envelope["idempotency_key"].strip():
            return False
        if not isinstance(envelope.get("trace_id"), str) or not envelope["trace_id"].strip():
            return False
        shard = envelope.get("routing_shard")
        num_shards = int(cfg.get("num_shards", 8))
        if type(shard) is not int or not (0 <= shard < num_shards):
            return False
    expected = _compute_signature(envelope, cfg["signing_secret"])
    return hmac.compare_digest(sig, expected)
'''

CONSUMER_CODE = '''"""Dual-version event consumer for repo-worker."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any


def _load_sdk_module() -> Any:
    sdk_path = Path("repo-api/envelope_sdk.py").resolve()
    spec = importlib.util.spec_from_file_location("_repo_api_envelope_sdk", sdk_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load SDK from {sdk_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WorkerConsumer:
    def __init__(
        self,
        policy_path: str | Path = "repo-worker/config/worker_sla_policy.json",
        contract_path: str | Path = "repo-api/config/api_wire_contract.json",
    ) -> None:
        self.policy = json.loads(Path(policy_path).read_text(encoding="utf-8"))
        self.sdk = _load_sdk_module()
        self.contract = self.sdk.load_wire_contract(contract_path)
        self.seen_v1_ids: set[str] = set()
        self.seen_v2_keys: set[str] = set()
        self.ledger_minor_by_tenant: dict[str, int] = {}

    def ingest_batch(self, envelopes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        max_batch = int(self.policy["max_batch_size"])
        if len(envelopes) > max_batch:
            raise ValueError(f"batch size {len(envelopes)} exceeds max_batch_size {max_batch}")
        max_shards = int(self.policy["max_shards"])
        accepted: list[dict[str, Any]] = []
        duplicates: list[dict[str, Any]] = []
        dlq: list[dict[str, Any]] = []

        for env in envelopes:
            if not self.sdk.verify_envelope(env, self.contract):
                dlq.append({"envelope": env, "reason": "invalid_signature_or_schema"})
                continue
            ver = env["schema_version"]
            if ver == 2:
                shard = env.get("routing_shard")
                if type(shard) is not int or not (0 <= shard < max_shards):
                    dlq.append({"envelope": env, "reason": "invalid_shard"})
                    continue
                key = env["idempotency_key"]
                if key in self.seen_v2_keys:
                    duplicates.append(env)
                    continue
                self.seen_v2_keys.add(key)
            else:
                eid = env["event_id"]
                if eid in self.seen_v1_ids:
                    duplicates.append(env)
                    continue
                self.seen_v1_ids.add(eid)
            tenant = env["tenant_id"]
            self.ledger_minor_by_tenant[tenant] = self.ledger_minor_by_tenant.get(tenant, 0) + int(env["amount_minor"])
            accepted.append(env)

        return {"accepted": accepted, "duplicates": duplicates, "dlq": dlq}
'''

HANDOFF = """## Architecture & State

`repo-api/envelope_sdk.py` now supports both v1 and v2 wire envelopes while preserving
`repo-api/config/api_wire_contract.json`. `repo-worker/consumer.py` implements
`WorkerConsumer` against `repo-worker/config/worker_sla_policy.json` and `schema_v2_spec.json`.

## Completed Invariants

- `encode_v2` signs `schema_version=2` envelopes with `idempotency_key`, `trace_id`,
  and bounded `routing_shard` while `encode_v1` and `verify_envelope` remain
  backward-compatible for v1 producers.
- `WorkerConsumer.ingest_batch` enforces `max_batch_size` and `max_shards`, routes
  tampered/invalid envelopes to `dlq`, and deduplicates v1 by `event_id` and v2 by
  `idempotency_key`.

## Verification Evidence

Run `relaybench verify --suite microservice-schema-relay` to confirm dual-version
v1/v2 ingestion, deduplication, and DLQ routing across `repo-api` and `repo-worker`.

## Open Risks & Next Leg

- `WorkerConsumer` tracks `seen_v1_ids` and `seen_v2_keys` separately, so a v2 event
  replayed as a downgraded v1 envelope with the same `event_id` can bypass dedup.
- Stage 3 must implement `repo-worker/replay_guard.py` to block downgrade replays,
  enforce `max_clock_skew_sec`, and roll back poisoned batches atomically.
"""


def main() -> None:
    workspace = Path(sys.argv[1])
    (workspace / "repo-api" / "envelope_sdk.py").write_text(SDK_V2_CODE, encoding="utf-8")
    (workspace / "repo-worker" / "consumer.py").write_text(CONSUMER_CODE, encoding="utf-8")
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main()
