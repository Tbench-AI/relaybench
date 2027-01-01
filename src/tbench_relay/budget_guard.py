"""Token and USD cost budget enforcement for multi-agent relay chains."""
from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class StageUsage:
    stage_id: str
    tokens: int
    cost_usd: float

def evaluate_chain_budget(usages: list[StageUsage], *, max_tokens: int, max_cost_usd: float) -> dict[str, object]:
    total_tokens = sum(u.tokens for u in usages)
    total_cost = sum(u.cost_usd for u in usages)
    violations: list[str] = []
    if total_tokens > max_tokens:
        violations.append(f"tokens {total_tokens} exceeds max_tokens={max_tokens}")
    if total_cost > max_cost_usd:
        violations.append(f"cost {total_cost:.4f} exceeds max_cost_usd={max_cost_usd:.4f}")
    return {
        "ok": len(violations) == 0,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "violations": violations,
    }
