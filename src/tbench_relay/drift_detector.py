"""Stage-to-stage schema and contract drift detector using SHA-256 fingerprints."""
from __future__ import annotations
import hashlib
import json

def fingerprint_contract(contract: dict[str, object]) -> str:
    canonical = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

def detect_contract_drift(baseline: dict[str, object], candidate: dict[str, object]) -> dict[str, object]:
    b_keys = set(baseline.keys())
    c_keys = set(candidate.keys())
    added = sorted(c_keys - b_keys)
    removed = sorted(b_keys - c_keys)
    changed = sorted(k for k in (b_keys & c_keys) if baseline[k] != candidate[k])
    return {
        "drifted": bool(added or removed or changed),
        "added": added,
        "removed": removed,
        "changed": changed,
        "baseline_sha256": fingerprint_contract(baseline),
        "candidate_sha256": fingerprint_contract(candidate),
    }
