"""Monte Carlo multi-stage handoff retention and cost confidence-interval simulator."""

from __future__ import annotations

import math
import random
from typing import Any

from .models import MODEL_REGISTRY

_MODELS_BY_ID = {m.model_id: m for m in MODEL_REGISTRY}

_TIER_BASE_PASS = {
    "frontier": 0.90,
    "strong": 0.80,
    "balanced": 0.70,
    "fast": 0.58,
}


def simulate_model_chain(
    chain: list[str],
    *,
    trials: int = 500,
    handoff_penalty: float = 0.08,
    tokens_per_stage_in: int = 12000,
    tokens_per_stage_out: int = 2500,
    seed: int = 42,
) -> dict[str, Any]:
    """Simulate end-to-end multi-stage relay completion probability and cost distribution."""
    if not chain:
        raise ValueError("chain must contain at least one model_id")
    if trials < 10:
        raise ValueError("trials must be >= 10")
    if not (0.0 <= handoff_penalty <= 0.95):
        raise ValueError("handoff_penalty must be in [0.0, 0.95]")

    rng = random.Random(seed)
    stage_probs: list[float] = []
    stage_costs: list[float] = []
    for idx, mid in enumerate(chain):
        spec = _MODELS_BY_ID.get(mid)
        base_p = _TIER_BASE_PASS.get(spec.capability_tier, 0.72) if spec else 0.72
        eff_p = max(0.05, min(0.99, base_p * ((1.0 - handoff_penalty) ** idx)))
        stage_probs.append(eff_p)
        if spec:
            cost = (tokens_per_stage_in / 1_000_000.0) * spec.input_usd_per_1m + (
                tokens_per_stage_out / 1_000_000.0
            ) * spec.output_usd_per_1m
        else:
            cost = 0.05
        stage_costs.append(cost)

    successes = 0
    stage_reach = [0] * len(chain)
    total_costs: list[float] = []
    for _ in range(trials):
        trial_cost = 0.0
        alive = True
        for i, (p, c) in enumerate(zip(stage_probs, stage_costs)):
            trial_cost += c
            if rng.random() <= p:
                stage_reach[i] += 1
            else:
                alive = False
                break
        if alive:
            successes += 1
        total_costs.append(trial_cost)

    p_hat = successes / trials
    se = math.sqrt(max(p_hat * (1.0 - p_hat), 0.0) / trials)
    ci_lo = max(0.0, p_hat - 1.96 * se)
    ci_hi = min(1.0, p_hat + 1.96 * se)
    mean_cost = sum(total_costs) / trials
    analytic_pass = 1.0
    for p in stage_probs:
        analytic_pass *= p
    return {
        "chain": chain,
        "stages": len(chain),
        "trials": trials,
        "handoff_penalty": handoff_penalty,
        "stage_pass_probs": [round(p, 4) for p in stage_probs],
        "stage_survival_rates": [round(c / trials, 4) for c in stage_reach],
        "end_to_end_pass_rate": round(p_hat, 4),
        "analytic_pass_rate": round(analytic_pass, 4),
        "ci_95": [round(ci_lo, 4), round(ci_hi, 4)],
        "mean_cost_usd": round(mean_cost, 6),
        "cost_per_success_usd": round(mean_cost / p_hat, 6) if p_hat > 0 else None,
    }
