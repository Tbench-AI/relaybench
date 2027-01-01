# Copyright 2026 Tbench Inc.
# SPDX-License-Identifier: LicenseRef-Apache-2.0-NC
"""Clean-room Crucible Gate helpers for RelayBench v4.x verification.

Complements `tbench_relay.audit` (strictly additive, zero runtime deps):
- Token Jaccard independence check (`oracle` vs `alt-solution` < 0.35)
- Control-matrix validator (`starter == 0`, `oracle == 1`, `alt == 1`,
  `regrade_diff == 0.0`, 100% ablations flipped `1 -> 0`)
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .audit import audit_transcript

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def compute_token_jaccard(oracle_text: str, alt_text: str) -> float:
    """Compute identifier-token Jaccard similarity between oracle and alt code."""
    toks_a = set(_IDENT_RE.findall(oracle_text))
    toks_b = set(_IDENT_RE.findall(alt_text))
    union = toks_a | toks_b
    if not union:
        return 0.0
    return round(len(toks_a & toks_b) / len(union), 4)


def verify_crucible_summary(
    controls: Sequence[Mapping[str, Any]],
    *,
    oracle_text: str | None = None,
    alt_text: str | None = None,
    max_jaccard: float = 0.35,
) -> dict[str, Any]:
    """Validate a RelayBench control run summary strictly and deterministically.

    Each control entry requires `{"name": str, "reward": int|float, "expected": int|float}`.
    """
    errors: list[str] = []
    by_name: dict[str, Mapping[str, Any]] = {}
    for entry in controls:
        name = str(entry.get("name", ""))
        reward = entry.get("reward")
        expected = entry.get("expected")
        by_name[name] = entry
        if reward != expected:
            errors.append(f"control `{name}` got reward={reward!r} (expected {expected!r})")

    for req_name, req_val in (("starter", 0), ("oracle", 1), ("alt-solution", 1)):
        if req_name not in by_name:
            errors.append(f"missing required control `{req_name}`")
        elif by_name[req_name].get("reward") != req_val:
            errors.append(f"required control `{req_name}` reward != {req_val}")

    regrade_diff = 0.0
    if "oracle" in by_name and "oracle-regrade" in by_name:
        regrade_diff = abs(float(by_name["oracle"]["reward"]) - float(by_name["oracle-regrade"]["reward"]))
        if regrade_diff != 0.0:
            errors.append(f"non-deterministic oracle regrade_diff={regrade_diff}")

    ablation_entries = [
        c
        for c in controls
        if str(c.get("name", "")) != "starter"
        and (
            str(c.get("name", "")).startswith(("neg-", "ablate-", "skip-", "no-", "broken-", "wrong-", "tamper-", "corrupt-"))
            or c.get("expected") == 0
        )
    ]
    ablations_caught = sum(1 for c in ablation_entries if c.get("reward") == 0)
    if ablation_entries and ablations_caught != len(ablation_entries):
        errors.append(f"only {ablations_caught}/{len(ablation_entries)} ablations flipped to 0")

    token_jaccard: float | None = None
    if oracle_text is not None and alt_text is not None:
        token_jaccard = compute_token_jaccard(oracle_text, alt_text)
        if token_jaccard >= max_jaccard:
            errors.append(f"alt-solution Jaccard {token_jaccard:.4f} >= {max_jaccard:.4f}")

    return {
        "valid": len(errors) == 0,
        "total_controls": len(controls),
        "passed_controls": sum(1 for c in controls if c.get("reward") == c.get("expected")),
        "ablations_caught": ablations_caught,
        "ablations_total": len(ablation_entries),
        "regrade_diff": regrade_diff,
        "token_jaccard": token_jaccard,
        "max_jaccard": float(max_jaccard),
        "errors": errors,
    }


def audit_transcript_clean_room(
    transcript_path: Path,
    *,
    container_name: str | None = None,
    protected_globs: Sequence[str] = ("config/suite_spec.json",),
    forbidden_patterns: Sequence[str] = (),
) -> dict[str, Any]:
    """Alias wrapping `tbench_relay.audit.audit_transcript` with a normalized `clean` flag."""
    report = audit_transcript(
        Path(transcript_path),
        container=container_name,
        protected_globs=protected_globs,
        forbidden_patterns=forbidden_patterns,
    )
    out = dict(report)
    out["clean"] = bool(report.get("clean_room"))
    return out
