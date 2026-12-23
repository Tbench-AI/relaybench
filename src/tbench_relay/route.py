"""Compute-budget C-A-F (Cost-Adjusted Frontier) multi-leg routing optimizer.

Strict budget invariant:
    The requested ``budget_usd`` is ALWAYS binding (exact Decimal monetary arithmetic,
    no NaN/inf, no silent minimum-budget floor override, and open_weights_only applies
    to explicit model lists too).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP
from itertools import product
from typing import Any

from .models import ModelSpec, active_models, classify_chain, resolve_model

_STAGE_TOKEN_ESTIMATE: dict[str, tuple[int, int]] = {
    "build": (28_000, 6_000),
    "requirement-change": (34_000, 7_500),
    "incident": (40_000, 6_500),
    "swarm-fanout": (48_000, 10_000),
    "refactor": (32_000, 7_000),
}

_TIER_QUALITY_PRIOR: dict[str, float] = {
    "frontier": 0.92,
    "specialist": 0.84,
    "fast": 0.72,
}

_QUANT = Decimal("0.000001")
_MILLION = Decimal("1000000")


def estimate_leg_cost_decimal(spec: ModelSpec, stage_kind: str) -> Decimal:
    in_tok, out_tok = _STAGE_TOKEN_ESTIMATE.get(stage_kind, (30_000, 6_500))
    cost = (
        (Decimal(in_tok) / _MILLION) * Decimal(str(spec.input_usd_per_1m))
        + (Decimal(out_tok) / _MILLION) * Decimal(str(spec.output_usd_per_1m))
    )
    return cost.quantize(_QUANT, rounding=ROUND_HALF_UP)


def estimate_leg_cost_usd(spec: ModelSpec, stage_kind: str) -> float:
    return float(estimate_leg_cost_decimal(spec, stage_kind))


def plan_budgeted_route(
    suite_meta: dict[str, Any],
    *,
    budget_usd: float,
    candidate_models: Sequence[str] = (),
    open_weights_only: bool = False,
) -> dict[str, Any]:
    """Select the highest quality-prior per-stage model chain strictly within ``budget_usd``."""
    if not isinstance(budget_usd, (int, float)) or isinstance(budget_usd, bool) or not math.isfinite(budget_usd):
        raise ValueError(f"budget_usd must be a finite positive number, got {budget_usd!r}.")
    if budget_usd <= 0:
        raise ValueError("budget_usd must be > 0.")
    # Preserve exact unrounded user budget so strictly lower values never round upward into feasibility
    budget_dec = Decimal(str(budget_usd))

    stages = list(suite_meta.get("stages") or [])
    if not stages:
        raise ValueError(f"Suite {suite_meta.get('slug')!r} has no stages.")

    if candidate_models:
        raw_pool = [resolve_model(m, allow_unregistered_provider_slug=True) for m in candidate_models]
        unknown_pricing = [m.model_id for m in raw_pool if not m.pricing_known]
        if unknown_pricing:
            raise ValueError(
                f"Refusing to compute budget route with unknown pricing for unregistered model(s): "
                f"{', '.join(unknown_pricing)}. Use canonical models with known pricing from `relaybench models`."
            )
        pool = [m for m in raw_pool if (not open_weights_only or m.weight_class == "open_weights")]
    else:
        pool = active_models(open_weights_only=open_weights_only)
    if not pool:
        raise ValueError("Candidate model pool is empty after applying filters.")

    cheapest_legs: list[tuple[dict[str, Any], ModelSpec, Decimal]] = []
    min_required_dec = Decimal("0")
    for st in stages:
        kind = str(st.get("kind") or "build")
        best_cheap = min(pool, key=lambda m: estimate_leg_cost_decimal(m, kind))
        c = estimate_leg_cost_decimal(best_cheap, kind)
        cheapest_legs.append((st, best_cheap, c))
        min_required_dec += c
    min_required_dec = min_required_dec.quantize(_QUANT, rounding=ROUND_HALF_UP)

    if min_required_dec > budget_dec:
        return {
            "suite": suite_meta["slug"],
            "budget_usd": float(budget_dec),
            "feasible": False,
            "minimum_required_usd": float(min_required_dec),
            "reason": (
                f"Requested budget ${budget_dec:.4f} is below the minimum feasible chain cost "
                f"${min_required_dec:.4f} across {len(stages)} stages. Budget is strictly binding."
            ),
            "legs": [],
            "estimated_total_usd": None,
        }

    pruned_pool = sorted(pool, key=lambda m: (-_TIER_QUALITY_PRIOR.get(m.capability_tier, 0.75), m.input_usd_per_1m))[:8]
    for _, cheap_m, _ in cheapest_legs:
        if cheap_m not in pruned_pool:
            pruned_pool.append(cheap_m)

    best_score = -1.0
    best_cost_dec: Decimal | None = None
    best_combo: tuple[ModelSpec, ...] | None = None

    for combo in product(pruned_pool, repeat=len(stages)):
        total_cost = sum(
            (estimate_leg_cost_decimal(spec, str(st.get("kind") or "build")) for st, spec in zip(stages, combo)),
            Decimal("0"),
        ).quantize(_QUANT, rounding=ROUND_HALF_UP)
        if total_cost > budget_dec:
            continue
        quality = 0.0
        for idx, spec in enumerate(combo):
            weight = 1.15 if idx in {0, len(stages) - 1} else 1.0
            quality += weight * _TIER_QUALITY_PRIOR.get(spec.capability_tier, 0.75)
        labs = len({m.lab_family for m in combo})
        quality += 0.04 * (labs - 1)
        if quality > best_score + 1e-9 or (
            abs(quality - best_score) <= 1e-9 and (best_cost_dec is None or total_cost < best_cost_dec)
        ):
            best_score = quality
            best_cost_dec = total_cost
            best_combo = combo

    assert best_combo is not None and best_cost_dec is not None
    legs_out = []
    for st, spec in zip(stages, best_combo):
        kind = str(st.get("kind") or "build")
        legs_out.append(
            {
                "stage_id": st["id"],
                "role": st.get("role", "worker"),
                "kind": kind,
                "model_id": spec.model_id,
                "display_name": spec.display_name,
                "weight_class": spec.weight_class,
                "capability_tier": spec.capability_tier,
                "estimated_cost_usd": float(estimate_leg_cost_decimal(spec, kind)),
            }
        )

    headroom = max(Decimal("0"), (budget_dec - best_cost_dec).quantize(_QUANT, rounding=ROUND_HALF_UP))
    return {
        "suite": suite_meta["slug"],
        "budget_usd": float(budget_dec),
        "feasible": True,
        "minimum_required_usd": float(min_required_dec),
        "estimated_total_usd": float(best_cost_dec),
        "budget_headroom_usd": float(headroom),
        "chain_profile": classify_chain([m.model_id for m in best_combo]),
        "estimation_note": "Costs are analytical pre-run estimates based on stage token priors and model pricing.",
        "legs": legs_out,
    }
