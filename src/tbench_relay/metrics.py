"""Single-source-of-truth RelayBench reliability, partial-credit, and multi-trial aggregation metrics.

Resolves the historical discrepancy between continuous score averaging and binary
all-trials-pass reliability by reporting both explicitly alongside exact Wilson CIs
and unified `is_clean_pass()` / `is_trial_valid()` predicates shared across metrics,
eval, MAGRPO, and submissions.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

_NON_CANDIDATE_FAILURE_STATUSES: frozenset[str] = frozenset(
    {
        "INFRASTRUCTURE_ERROR",
        "VERIFIER_ERROR",
        "TIMEOUT",
        "INVALID_RESULT",
    }
)


def _is_finite_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def is_trial_valid(trial: Mapping[str, Any]) -> bool:
    """Return True iff the trial and every leg executed without infra, verifier, tamper, or NaN/range errors."""
    if trial.get("grader_ok") is False:
        return False
    if trial.get("protected_files_intact") is False:
        return False
    if trial.get("error"):
        return False
    status = str(trial.get("status") or "").strip().upper()
    if status in _NON_CANDIDATE_FAILURE_STATUSES:
        return False
    raw_score = trial.get("final_score", 0.0)
    if not _is_finite_number(raw_score) or not (0.0 <= float(raw_score) <= 1.0):
        return False
    raw_cost = trial.get("cost_usd", 0.0)
    if raw_cost is not None and (not _is_finite_number(raw_cost) or float(raw_cost) < 0.0):
        return False

    for leg in trial.get("legs") or []:
        if not isinstance(leg, Mapping):
            return False
        if leg.get("grader_ok") is False:
            return False
        if leg.get("protected_files_intact") is False:
            return False
        if leg.get("stage_ok") is False:
            return False
        if leg.get("error"):
            return False
        lstatus = str(leg.get("status") or "").strip().upper()
        if lstatus in _NON_CANDIDATE_FAILURE_STATUSES:
            return False
        lscore = leg.get("score", 0.0)
        if not _is_finite_number(lscore) or not (0.0 <= float(lscore) <= 1.0):
            return False
        if "handoff_doc_score" in leg and leg["handoff_doc_score"] is not None:
            hscore = leg["handoff_doc_score"]
            if not _is_finite_number(hscore) or not (0.0 <= float(hscore) <= 100.0):
                return False
    return True


def is_clean_pass(trial: Mapping[str, Any], *, pass_threshold: float = 1.0 - 1e-9) -> bool:
    """Single canonical predicate for whether a trial cleanly passed evaluation."""
    if not is_trial_valid(trial):
        return False
    score = float(trial.get("final_score", 0.0))
    if score < pass_threshold:
        return False
    if trial.get("passed") is False:
        return False
    status = str(trial.get("status") or "").strip().upper()
    if status and status != "PASS":
        return False
    legs = list(trial.get("legs") or [])
    if legs:
        final_leg = legs[-1]
        if isinstance(final_leg, Mapping):
            f_status = str(final_leg.get("status") or "").strip().upper()
            if f_status and f_status != "PASS":
                return False
            if float(final_leg.get("score", 0.0)) < pass_threshold:
                return False
    return True


def is_recovery_pass(trial: Mapping[str, Any], *, pass_threshold: float = 1.0 - 1e-9) -> bool:
    """Return True if a trial passed strictly OR recovered cleanly after an intermediate stump/timeout."""
    if is_clean_pass(trial, pass_threshold=pass_threshold):
        return True
    if trial.get("grader_ok") is False or trial.get("protected_files_intact") is False:
        return False
    return bool(trial.get("chain_recovery_pass") is True)


def wilson_95(successes: int, trials: int) -> dict[str, Any]:
    """Exact 95% Wilson score confidence interval."""
    if trials <= 0:
        return {"successes": 0, "trials": 0, "rate": 0.0, "lower": 0.0, "upper": 0.0}
    z = 1.959963984540054
    k = max(0, min(successes, trials))
    n = float(trials)
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))
    return {
        "successes": k,
        "trials": trials,
        "rate": round(p, 4),
        "lower": round(max(0.0, center - margin), 4),
        "upper": round(min(1.0, center + margin), 4),
    }


def compute_relay_metrics(
    trial_scores: Sequence[float],
    *,
    k: int | None = None,
    pass_threshold: float = 1.0 - 1e-9,
    trial_passed_flags: Sequence[bool] | None = None,
) -> dict[str, Any]:
    """Compute unified single-contract Relay^k and partial-credit metrics for one task's trials."""
    if not trial_scores:
        raise ValueError("Require at least one trial score.")
    clamped: list[float] = []
    for s in trial_scores:
        if not _is_finite_number(s):
            raise ValueError(f"Trial score must be a finite number, got {s!r}.")
        clamped.append(max(0.0, min(1.0, float(s))))
    n = len(clamped)
    if trial_passed_flags is not None and len(trial_passed_flags) != n:
        raise ValueError("trial_passed_flags must have the same length as trial_scores.")
    eff_k = n if k is None else int(k)
    if eff_k < 1:
        raise ValueError("k must be >= 1.")

    if trial_passed_flags is None:
        passes = sum(1 for s in clamped if s >= pass_threshold)
    else:
        passes = sum(1 for s, ok in zip(clamped, trial_passed_flags) if bool(ok) and s >= pass_threshold)
    pass_rate = passes / float(n)
    mean_partial = sum(clamped) / float(n)

    if n >= eff_k:
        comb_pass_k = math.comb(passes, eff_k) / float(math.comb(n, eff_k)) if passes >= eff_k else 0.0
    else:
        comb_pass_k = None

    emp_p_k = pass_rate ** eff_k
    return {
        "n_trials": n,
        "k": eff_k,
        "passes": passes,
        "mean_partial_credit": round(mean_partial, 4),
        "pass_at_1_rate": round(pass_rate, 4),
        "combinatorial_pass_pow_k": round(comb_pass_k, 4) if comb_pass_k is not None else None,
        "empirical_p_pow_k": round(emp_p_k, 4),
        "all_trials_passed": passes == n,
        "wilson_95": wilson_95(passes, n),
    }


def aggregate_task_trials(trials: Sequence[Mapping[str, Any]], *, k: int | None = None) -> dict[str, Any]:
    """Aggregate all trials explicitly - never borrowing trial-0 cost, duration, or leg metrics."""
    if not trials:
        raise ValueError("Cannot aggregate empty trial list.")

    scores = [float(t.get("final_score", 0.0)) if is_trial_valid(t) else 0.0 for t in trials]
    passed_flags = [is_clean_pass(t) for t in trials]
    costs = [float(t.get("cost_usd") or 0.0) if _is_finite_number(t.get("cost_usd", 0.0)) else 0.0 for t in trials]
    durations = [
        float(t.get("duration_sec") or 0.0) if _is_finite_number(t.get("duration_sec", 0.0)) else 0.0 for t in trials
    ]
    rel = compute_relay_metrics(scores, k=k, trial_passed_flags=passed_flags)

    per_leg_scores: dict[str, list[float]] = {}
    for t in trials:
        for leg in t.get("legs") or []:
            if not isinstance(leg, Mapping):
                continue
            lid = str(leg.get("stage_id", "unknown"))
            raw_lscore = leg.get("score", 0.0)
            leg_score = (
                float(raw_lscore)
                if (
                    leg.get("grader_ok", True)
                    and leg.get("protected_files_intact", True)
                    and _is_finite_number(raw_lscore)
                    and 0.0 <= float(raw_lscore) <= 1.0
                )
                else 0.0
            )
            per_leg_scores.setdefault(lid, []).append(leg_score)

    leg_summary = [
        {
            "stage_id": lid,
            "mean_score": round(sum(vals) / len(vals), 4),
            "min_score": round(min(vals), 4),
            "max_score": round(max(vals), 4),
            "trials": len(vals),
        }
        for lid, vals in per_leg_scores.items()
    ]

    recovery_passes = sum(1 for t in trials if is_recovery_pass(t))
    recovered_from_stump_count = sum(1 for t in trials if bool(t.get("recovered_from_stump")))

    return {
        **rel,
        "strict_passes": rel["passes"],
        "chain_recovery_passes": recovery_passes,
        "chain_recovery_pass_rate": round(recovery_passes / float(len(trials)), 4),
        "recovered_from_stump_count": recovered_from_stump_count,
        "valid_trials": sum(1 for t in trials if is_trial_valid(t)),
        "total_cost_usd": round(sum(costs), 6),
        "mean_cost_usd": round(sum(costs) / len(costs), 6),
        "total_duration_sec": round(sum(durations), 3),
        "mean_duration_sec": round(sum(durations) / len(durations), 3),
        "leg_summary": leg_summary,
        "trials": list(trials),
    }
