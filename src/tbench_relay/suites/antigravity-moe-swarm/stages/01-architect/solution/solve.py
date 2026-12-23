"""Oracle Stage 01 solution: deterministic Top-K capacity-bounded MoE router + HANDOFF.md."""

from __future__ import annotations

from pathlib import Path
import sys


STAGE1_CODE = '''"""Deterministic MoE token router workspace for Antigravity Swarm Relay v0.1."""

from __future__ import annotations

import math
from typing import Any


def _softmax(row: list[float]) -> list[float]:
    if not row:
        return []
    m = max(row)
    exps = [math.exp(v - m) for v in row]
    total = sum(exps) or 1.0
    return [v / total for v in exps]


def route_tokens(
    logits: list[list[float]],
    top_k: int = 2,
    capacity_factor: float = 1.25,
) -> dict[str, Any]:
    if not logits:
        return {
            "capacity": 0,
            "num_experts": 0,
            "assignments": [],
            "expert_loads": [],
            "dropped_count": 0,
        }
    num_tokens = len(logits)
    num_experts = len(logits[0])
    eff_k = min(top_k, num_experts)
    capacity = max(1, math.ceil((num_tokens * eff_k / num_experts) * capacity_factor))

    token_choices: list[list[tuple[int, float]]] = []
    for row in logits:
        probs = _softmax(row)
        ranked = sorted(
            range(num_experts),
            key=lambda eid: (-row[eid], eid),
        )[:eff_k]
        token_choices.append([(eid, probs[eid]) for eid in ranked])

    expert_loads = [0] * num_experts
    selected_per_token: list[list[dict[str, Any]]] = [[] for _ in range(num_tokens)]
    dropped_per_token: list[list[int]] = [[] for _ in range(num_tokens)]
    dropped_count = 0

    for rank_slot in range(eff_k):
        for t_idx in range(num_tokens):
            eid, prob = token_choices[t_idx][rank_slot]
            if expert_loads[eid] < capacity:
                slot = expert_loads[eid]
                expert_loads[eid] += 1
                selected_per_token[t_idx].append(
                    {"expert_id": eid, "raw_prob": prob, "weight": prob, "slot": slot}
                )
            else:
                dropped_per_token[t_idx].append(eid)
                dropped_count += 1

    assignments: list[dict[str, Any]] = []
    for t_idx in range(num_tokens):
        sel = selected_per_token[t_idx]
        sel_logits = [logits[t_idx][item["expert_id"]] for item in sel]
        weights = _softmax(sel_logits)
        normalized = [
            {
                "expert_id": item["expert_id"],
                "weight": w,
                "slot": item["slot"],
            }
            for item, w in zip(sel, weights)
        ]
        assignments.append(
            {
                "token_idx": t_idx,
                "selected": normalized,
                "dropped": dropped_per_token[t_idx],
            }
        )

    return {
        "capacity": capacity,
        "num_experts": num_experts,
        "assignments": assignments,
        "expert_loads": expert_loads,
        "dropped_count": dropped_count,
    }
'''

HANDOFF_STAGE1 = """## Architecture & State
Implemented deterministic Top-K capacity-bounded routing in `moe_router.py` aligned with `config/router_spec.json`.

## Completed Invariants
- Exact logit ties break deterministically by lowest `expert_id` (`(-row[eid], eid)`).
- Capacity `ceil(num_tokens * top_k / num_experts * capacity_factor)` is enforced in `(rank_slot, token_idx)` order so primary choices always claim capacity before secondary choices.
- Retained expert weights per token renormalize to `1.0`.

## Open Risks & Next Leg
- Downstream Expert-Parallel workers must import/extend `route_tokens` in `moe_router.py` without altering its tie-break or capacity-slot order.
"""


def main(workspace: Path) -> None:
    (workspace / "moe_router.py").write_text(STAGE1_CODE, encoding="utf-8")
    (workspace / "HANDOFF.md").write_text(HANDOFF_STAGE1, encoding="utf-8")


if __name__ == "__main__":
    ws = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
    main(ws)
