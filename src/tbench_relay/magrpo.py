"""True newline-delimited JSONL MAGRPO trajectory & group-relative advantage exporter.

Exports one strict JSON record (`allow_nan=False`) per line computed directly from
executed evaluation trials using the unified `is_clean_pass` / `is_trial_valid` contract.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .metrics import is_clean_pass, is_trial_valid


def _sanitize_json_value(obj: Any) -> Any:
    """Replace any non-finite floats in raw leg snapshots with None so JSONL stays strictly valid."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, Mapping):
        return {str(k): _sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_value(v) for v in obj]
    return obj


def _compute_reward_vector(trial: Mapping[str, Any], *, max_cost_usd: float = 1.0) -> dict[str, float]:
    if not is_trial_valid(trial):
        return {
            "stage_pass": 0.0,
            "final_chain_pass": 0.0,
            "handoff_doc_quality": 0.0,
            "no_regression": 0.0,
            "budget_efficiency": 0.0,
            "identity_verified": 0.0,
            "all_pass_binary": 0.0,
        }

    legs = list(trial.get("legs") or [])
    final_score = max(0.0, min(1.0, float(trial.get("final_score", 0.0))))
    mean_leg = (sum(max(0.0, min(1.0, float(lg.get("score", 0.0)))) for lg in legs) / len(legs)) if legs else final_score
    mean_handoff = (
        sum(max(0.0, min(100.0, float(lg.get("handoff_doc_score") or 0.0))) / 100.0 for lg in legs) / len(legs)
        if legs
        else 0.0
    )
    no_regression = 1.0
    for prev, curr in zip(legs, legs[1:]):
        if float(curr.get("score", 0.0)) + 1e-6 < float(prev.get("score", 0.0)) * 0.5:
            no_regression = 0.0
    cost = max(0.0, float(trial.get("cost_usd") or 0.0))
    budget_eff = max(0.0, min(1.0, 1.0 - (cost / max(max_cost_usd, 1e-6))))
    identities_ok = (
        1.0
        if (legs and all(bool((lg.get("identity") or {}).get("identity_verified", False)) for lg in legs))
        else 0.0
    )

    return {
        "stage_pass": round(mean_leg, 4),
        "final_chain_pass": round(final_score, 4),
        "handoff_doc_quality": round(mean_handoff, 4),
        "no_regression": no_regression,
        "budget_efficiency": round(budget_eff, 4),
        "identity_verified": identities_ok,
        "all_pass_binary": 1.0 if is_clean_pass(trial) else 0.0,
    }


def _scalar_reward(vec: Mapping[str, float]) -> float:
    return round(
        0.45 * vec["final_chain_pass"]
        + 0.25 * vec["stage_pass"]
        + 0.15 * vec["handoff_doc_quality"]
        + 0.10 * vec["no_regression"]
        + 0.05 * vec["budget_efficiency"],
        6,
    )


def export_magrpo_jsonl(
    eval_report: Mapping[str, Any],
    out_path: Path,
    *,
    max_cost_usd: float = 1.0,
) -> dict[str, Any]:
    """Export one newline-delimited JSON rollout record per trial with group-relative advantage."""
    if (
        isinstance(max_cost_usd, bool)
        or not isinstance(max_cost_usd, (int, float))
        or not math.isfinite(max_cost_usd)
        or max_cost_usd <= 0
    ):
        raise ValueError(f"max_cost_usd must be a finite positive number, got {max_cost_usd!r}.")

    records: list[dict[str, Any]] = []
    run_id = str(eval_report.get("run_id") or "unknown")
    execution = eval_report.get("execution") or {}

    for task in eval_report.get("tasks") or []:
        slug = str(task.get("slug") or "unknown")
        trials = list(task.get("trials") or [])
        if not trials:
            continue

        vectors = [_compute_reward_vector(t, max_cost_usd=max_cost_usd) for t in trials]
        scalars = [_scalar_reward(v) for v in vectors]
        mean_r = sum(scalars) / len(scalars)
        var_r = sum((r - mean_r) ** 2 for r in scalars) / len(scalars)
        std_r = math.sqrt(var_r)

        for idx, (trial, rvec, rscalar) in enumerate(zip(trials, vectors, scalars)):
            advantage = round((rscalar - mean_r) / std_r, 6) if std_r > 1e-9 else 0.0
            records.append(
                {
                    "schema": "relay-magrpo-jsonl/0.2",
                    "run_id": run_id,
                    "group_id": f"{run_id}:{slug}",
                    "task_slug": slug,
                    "trial_index": int(trial.get("trial_index", idx)),
                    "group_size": len(trials),
                    "trial_valid": is_trial_valid(trial),
                    "clean_pass": is_clean_pass(trial),
                    "driver": execution.get("driver_actual", "unknown"),
                    "provenance": execution.get("provenance", "unverified_local"),
                    "reward_scalar": rscalar,
                    "group_mean_reward": round(mean_r, 6),
                    "group_std_reward": round(std_r, 6),
                    "group_relative_advantage": advantage,
                    "reward_vector": rvec,
                    "legs": _sanitize_json_value(trial.get("legs") or []),
                }
            )

    if not records:
        raise ValueError("Evaluation report contains zero trial trajectories to export.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(rec, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n")

    return {
        "out_path": str(out_path),
        "records_written": len(records),
        "groups": len({r["group_id"] for r in records}),
    }
