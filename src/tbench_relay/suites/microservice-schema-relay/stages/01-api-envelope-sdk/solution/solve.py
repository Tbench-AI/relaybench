"""Stage 1 oracle solution: v1 event-envelope SDK in repo-api."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from pathlib import Path

SDK_CODE = '''"""Event-envelope wire SDK for repo-api (v1)."""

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


def encode_v1(
    event_id: str,
    tenant_id: str,
    amount_minor: int,
    currency: str,
    issued_at: int,
    contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = contract if contract is not None else load_wire_contract()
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


def verify_envelope(envelope: dict[str, Any], contract: dict[str, Any] | None = None) -> bool:
    if not isinstance(envelope, dict):
        return False
    cfg = contract if contract is not None else load_wire_contract()
    sig = envelope.get("signature")
    if not isinstance(sig, str) or not sig:
        return False
    ver = envelope.get("schema_version")
    if ver != 1:
        return False
    if envelope.get("currency") not in cfg["allowed_currencies"]:
        return False
    if type(envelope.get("amount_minor")) is not int or envelope["amount_minor"] <= 0:
        return False
    expected = _compute_signature(envelope, cfg["signing_secret"])
    return hmac.compare_digest(sig, expected)
'''

HANDOFF = """## Architecture & State

`repo-api/envelope_sdk.py` implements the v1 wire envelope encoder and HMAC-SHA256
verifier backed by the protected contract in `repo-api/config/api_wire_contract.json`.
`repo-worker/config/worker_sla_policy.json` holds the downstream worker SLA limits.

## Completed Invariants

- Canonical signing bytes serialize all fields except `signature` with sorted keys
  and compact JSON separators.
- `encode_v1` enforces non-empty identifiers, positive integer `amount_minor`,
  allowed currencies (`USD`, `EUR`, `GBP`), and positive integer `issued_at`.
- `verify_envelope` validates schema v1 fields and verifies signatures via constant-time
  `hmac.compare_digest`.

## Verification Evidence

Run `relaybench verify --suite microservice-schema-relay` to check v1 signing,
tamper rejection, and currency validation across `repo-api/envelope_sdk.py`.

## Open Risks & Next Leg

- Stage 2 must add v2 (`idempotency_key`, `trace_id`, `routing_shard`) in
  `repo-api/envelope_sdk.py` without breaking v1 encoding or verification, then build
  the dual-version batch consumer in `repo-worker/consumer.py`.
"""


def main() -> None:
    workspace = Path(sys.argv[1])
    (workspace / "repo-api" / "envelope_sdk.py").write_text(SDK_CODE, encoding="utf-8")
    (workspace / "HANDOFF.md").write_text(HANDOFF, encoding="utf-8")


if __name__ == "__main__":
    main()
