"""Static Crucible coverage & token-overlap (Jaccard) checker for RelayBench candidate suites."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _tokens(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text)}


def token_jaccard(text_a: str, text_b: str) -> float:
    ta, tb = _tokens(text_a), _tokens(text_b)
    if not ta and not tb:
        return 1.0
    return len(ta & tb) / max(1, len(ta | tb))


def check_crucible_separation(
    oracle_text: str,
    saboteur_text: str,
    *,
    max_jaccard: float = 0.85,
) -> dict[str, Any]:
    """Check that oracle and saboteur solutions are non-empty, distinct, and below Jaccard threshold."""
    j = round(token_jaccard(oracle_text, saboteur_text), 4)
    identical = oracle_text.strip() == saboteur_text.strip()
    issues: list[str] = []
    if not oracle_text.strip():
        issues.append("Oracle artifact is empty.")
    if not saboteur_text.strip():
        issues.append("Saboteur artifact is empty.")
    if identical:
        issues.append("Oracle and saboteur artifacts are byte-identical.")
    if j > max_jaccard:
        issues.append(f"Token Jaccard {j:.4f} exceeds max_jaccard {max_jaccard:.4f}.")
    return {
        "ok": len(issues) == 0,
        "token_jaccard": j,
        "max_jaccard": max_jaccard,
        "identical": identical,
        "issues": issues,
    }


def check_crucible_files(oracle_path: Path, saboteur_path: Path, *, max_jaccard: float = 0.85) -> dict[str, Any]:
    res = check_crucible_separation(
        oracle_path.read_text(encoding="utf-8"),
        saboteur_path.read_text(encoding="utf-8"),
        max_jaccard=max_jaccard,
    )
    res["oracle_path"] = str(oracle_path)
    res["saboteur_path"] = str(saboteur_path)
    return res
