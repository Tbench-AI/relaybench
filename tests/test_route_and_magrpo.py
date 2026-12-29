"""Tests for strictly binding C-A-F routing, honest eval provenance, and true JSONL MAGRPO export."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.eval import run_evaluation
from tbench_relay.magrpo import export_magrpo_jsonl
from tbench_relay.route import plan_budgeted_route
from tbench_relay.suites import select_suites


def test_budgeted_router_enforces_strictly_binding_budget() -> None:
    suite = select_suites(["ledger-settlement-relay"])[0]
    infeasible = plan_budgeted_route(suite, budget_usd=0.001)
    assert infeasible["feasible"] is False
    assert infeasible["estimated_total_usd"] is None
    assert infeasible["minimum_required_usd"] > 0.001

    feasible = plan_budgeted_route(suite, budget_usd=0.50, open_weights_only=True)
    assert feasible["feasible"] is True
    assert feasible["estimated_total_usd"] <= 0.50
    assert feasible["chain_profile"]["weight_profile"] == "all_open_weights"


def test_eval_provenance_marks_oracle_partial_run_not_leaderboard_eligible() -> None:
    res = run_evaluation(
        suite_selectors=["ledger-settlement-relay"],
        driver="oracle",
        trials=2,
        sandbox="local",
    )
    ex = res["execution"]
    assert ex["tasks_expected"] == 4
    assert ex["tasks_executed"] == 1
    assert ex["trials_executed"] == 2
    assert ex["coverage"] == "partial"
    assert ex["driver_actual"] == "oracle"
    assert ex["provenance"] == "calibration"
    assert ex["leaderboard_eligible"] is False
    assert res["overall"]["mean_partial_credit"] == 1.0


def test_magrpo_export_writes_true_newline_delimited_jsonl(tmp_path: Path) -> None:
    ev = run_evaluation(
        suite_selectors=["ledger-settlement-relay"],
        driver="oracle",
        trials=2,
        sandbox="local",
    )
    out = tmp_path / "rollouts.jsonl"
    summary = export_magrpo_jsonl(ev, out)
    assert summary["records_written"] == 2
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        rec = json.loads(line)
        assert rec["schema"] == "relay-magrpo-jsonl/0.2"
        assert "group_relative_advantage" in rec
        assert "reward_vector" in rec
