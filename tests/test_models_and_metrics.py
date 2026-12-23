"""Tests for honest model identity and unified Relay^k + multi-trial aggregation metrics."""

from __future__ import annotations

import pytest

from tbench_relay.metrics import aggregate_task_trials, compute_relay_metrics
from tbench_relay.models import MODEL_REGISTRY, classify_chain, resolve_model, verify_leg_identity


def test_no_cross_version_silent_aliases() -> None:
    for bad in ("Opus 5.5 High", "Sonnet 5.5", "Haiku 5.5", "anthropic/claude-opus-5-5"):
        with pytest.raises(ValueError):
            resolve_model(bad)
    # Same-model punctuation normalization (4-6 -> canonical OpenRouter 4.6) is allowed; cross-version is forbidden
    spec = resolve_model("anthropic/claude-sonnet-4-6")
    assert spec.model_id == "anthropic/claude-sonnet-4.6"
    assert resolve_model("anthropic/claude-sonnet-4.6").model_id == "anthropic/claude-sonnet-4.6"
    assert len(MODEL_REGISTRY) >= 10


def test_leg_identity_verification_detects_provider_substitution() -> None:
    ok = verify_leg_identity(
        requested_model="anthropic/claude-sonnet-4-6",
        resolved_model="anthropic/claude-sonnet-4-6",
        returned_model="anthropic/claude-sonnet-4-6",
        driver="openrouter",
    )
    assert ok.identity_verified is True

    spoofed = verify_leg_identity(
        requested_model="anthropic/claude-sonnet-4-6",
        resolved_model="anthropic/claude-sonnet-4-6",
        returned_model="anthropic/claude-3-5-haiku",
        driver="openrouter",
    )
    assert spoofed.identity_verified is False


def test_classify_chain_distinguishes_open_weights_and_cross_lab() -> None:
    prof = classify_chain(["deepseek/deepseek-v3.2", "qwen/qwen3-coder", "moonshotai/kimi-k2"])
    assert prof["weight_profile"] == "all_open_weights"
    assert prof["is_cross_lab"] is True
    assert prof["unique_labs"] == 3


def test_unified_relay_metrics_separates_partial_credit_and_pass_pow_k() -> None:
    # Historical ambiguity case: [1, 1, 0] with k=3
    m = compute_relay_metrics([1.0, 1.0, 0.0], k=3)
    assert m["passes"] == 2
    assert m["mean_partial_credit"] == pytest.approx(0.6667, abs=1e-4)
    assert m["pass_at_1_rate"] == pytest.approx(0.6667, abs=1e-4)
    # C(2, 3) / C(3, 3) = 0.0 (unbiased all-3-pass combinatorial estimator)
    assert m["combinatorial_pass_pow_k"] == 0.0
    # Plug-in (2/3)^3 = 8/27 = 0.2963
    assert m["empirical_p_pow_k"] == pytest.approx(0.2963, abs=1e-4)
    assert m["all_trials_passed"] is False


def test_aggregate_trials_never_borrows_trial_zero_metrics() -> None:
    trials = [
        {"trial_index": 0, "final_score": 1.0, "cost_usd": 0.10, "duration_sec": 10.0, "legs": [{"stage_id": "s1", "score": 1.0}]},
        {"trial_index": 1, "final_score": 0.5, "cost_usd": 0.30, "duration_sec": 30.0, "legs": [{"stage_id": "s1", "score": 0.5}]},
    ]
    agg = aggregate_task_trials(trials, k=2)
    assert agg["total_cost_usd"] == pytest.approx(0.40, abs=1e-6)
    assert agg["mean_cost_usd"] == pytest.approx(0.20, abs=1e-6)
    assert agg["mean_duration_sec"] == pytest.approx(20.0, abs=1e-3)
    assert agg["leg_summary"][0]["mean_score"] == pytest.approx(0.75, abs=1e-4)
    assert agg["leg_summary"][0]["min_score"] == pytest.approx(0.5, abs=1e-4)
