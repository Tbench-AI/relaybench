"""Edge-case tests for verifier isolation, trial aggregation, and compute-budget routing."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from tbench_relay.eval import run_evaluation
from tbench_relay.handoff import audit_handoff
from tbench_relay.models import verify_leg_identity
from tbench_relay.route import plan_budgeted_route
from tbench_relay.suites import select_suites
from tbench_relay.verify import run_test_file_structured


def test_skipped_only_unittest_never_receives_pass(tmp_path: Path) -> None:
    tf = tmp_path / "test_skip.py"
    tf.write_text(
        "import unittest\n"
        "class T(unittest.TestCase):\n"
        "    @unittest.skip('skipped')\n"
        "    def test_skipped(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    res = run_test_file_structured(tf, tmp_path, sandbox="local")
    assert res["ok"] is False
    assert res["passed"] == 0
    assert res["skipped"] == 1
    assert res["score"] == 0.0


def test_nonexistent_handoff_root_raises_instead_of_scoring_100(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        audit_handoff("## Architecture\n- `app.py`\n", root=missing)


def test_budget_router_rejects_nan_inf_enforces_exact_min_and_open_weights() -> None:
    suite = select_suites(["ledger-settlement-relay"])[0]
    for bad in (float("nan"), float("inf"), float("-inf"), -1.0, 0.0):
        with pytest.raises(ValueError):
            plan_budgeted_route(suite, budget_usd=bad)

    # Exact minimum budget computed by router must itself be feasible (Decimal precision!)
    probe = plan_budgeted_route(suite, budget_usd=0.0001)
    assert probe["feasible"] is False
    exact_min = probe["minimum_required_usd"]
    exact_plan = plan_budgeted_route(suite, budget_usd=exact_min)
    assert exact_plan["feasible"] is True
    assert exact_plan["estimated_total_usd"] <= exact_min + 1e-9

    # open_weights_only filters explicit candidate_models too
    with pytest.raises(ValueError, match="empty"):
        plan_budgeted_route(
            suite,
            budget_usd=5.0,
            candidate_models=["openai/gpt-5.4", "anthropic/claude-sonnet-4-6"],
            open_weights_only=True,
        )


def test_calibration_identity_not_verified_and_swarm_worktree_refuses_silent_fallback(
    monkeypatch, tmp_path: Path
) -> None:
    ident = verify_leg_identity(
        requested_model="openai/gpt-5.4",
        resolved_model="openai/gpt-5.4",
        returned_model=None,
        driver="oracle",
    )
    assert ident.identity_verified is False
    assert ident.returned_model is None

    empty_path = tmp_path / "empty_path"
    empty_path.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))
    monkeypatch.chdir(empty_path)
    sequential = run_evaluation(suite_selectors=["ledger-settlement-relay"], driver="nop")
    assert sequential["execution"]["topology_actual"] == "sequential"
    with pytest.raises(RuntimeError, match="git"):
        run_evaluation(
            suite_selectors=["ledger-settlement-relay"],
            driver="oracle",
            topology="swarm_worktree",
        )


def test_failed_trial_flag_and_sub_minimum_budget_and_absolute_handoff_ref(tmp_path: Path) -> None:
    from tbench_relay.metrics import aggregate_task_trials

    # Failed teardown with score=1.0 MUST NOT aggregate into all_trials_passed=True
    agg = aggregate_task_trials(
        [
            {"final_score": 1.0, "passed": False, "grader_ok": False, "cost_usd": 0.01, "duration_sec": 1.0, "legs": []},
            {"final_score": 1.0, "passed": True, "grader_ok": True, "cost_usd": 0.01, "duration_sec": 1.0, "legs": []},
        ],
        k=2,
    )
    assert agg["passes"] == 1
    assert agg["all_trials_passed"] is False

    # Budget strictly below exact minimum (even by 0.0000004) MUST NOT round up into feasibility
    suite = select_suites(["ledger-settlement-relay"])[0]
    exact_min = plan_budgeted_route(suite, budget_usd=0.0001)["minimum_required_usd"]
    strictly_below = plan_budgeted_route(suite, budget_usd=exact_min - 4e-7)
    assert strictly_below["feasible"] is False

    # Absolute /app.py reference MUST NOT falsely match relative app.py in workspace
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    abs_audit = audit_handoff(
        "## Architecture & State\n- Modified `/app.py` for routing.\n\n## Completed Invariants\n- Verified.\n\n## Open Risks & Next Leg\n- None.\n",
        root=tmp_path,
    )
    assert any(f["rule_id"] == "RH004" for f in abs_audit["findings"])


def test_grader_infra_failure_invalidates_verify_and_eval_provenance(monkeypatch) -> None:
    import subprocess
    from tbench_relay import eval as relay_eval
    from tbench_relay import verify as relay_verify

    # Simulate Docker exiting 125 on every subprocess -> verify_suite MUST fail ALL phases including crucible_invalid
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=125, stdout="", stderr="docker daemon unreachable")

    monkeypatch.setattr(subprocess, "run", fake_run)
    suite = select_suites(["ledger-settlement-relay"])[0]
    v = relay_verify.verify_suite(suite, sandbox="docker")
    assert v["passed"] is False
    assert v["phases"]["nop_zero"]["passed"] is False
    assert v["phases"]["crucible_invalid"]["passed"] is False

    # Simulate OpenRouter run where grader fails (harness_ok=False) -> NEVER live_verified or leaderboard_eligible
    monkeypatch.setattr(
        relay_eval,
        "_run_openrouter_stage",
        lambda **kw: (kw["model_id"], 0.01, "ok"),
    )
    res = relay_eval.run_evaluation(
        suite_selectors=[],
        driver="openrouter",
        sandbox="docker",
        trials=3,
        api_key="test-key",
        chain=["openai/gpt-5.4"],
    )
    assert res["execution"]["trials_executed"] == 15
    assert res["execution"]["trials_completed"] == 0
    assert res["execution"]["coverage"] == "partial"
    assert res["execution"]["all_stages_executed_ok"] is False
    assert res["execution"]["provenance"] != "live_verified"
    assert res["execution"]["leaderboard_eligible"] is False
