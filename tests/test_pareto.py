"""Tests for RelayBench cost-vs-retention Pareto frontier analyzer (`relaybench pareto`)."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.cli import main as relay_main
from tbench_relay.pareto import compute_pareto_frontier, render_pareto_markdown


def test_pareto_frontier_separates_non_dominated_and_dominated_chains(tmp_path: Path) -> None:
    runs = [
        {"label": "cheap-weak", "mean_cost_usd": 0.10, "mean_partial_credit": 0.55, "pass_at_1_rate": 0.40},
        {"label": "balanced-best", "mean_cost_usd": 0.25, "mean_partial_credit": 0.88, "pass_at_1_rate": 0.80},
        {"label": "expensive-worse", "mean_cost_usd": 0.40, "mean_partial_credit": 0.80, "pass_at_1_rate": 0.70},
        {"label": "frontier-top", "mean_cost_usd": 0.60, "mean_partial_credit": 0.96, "pass_at_1_rate": 0.95},
    ]
    rep = compute_pareto_frontier(runs)
    assert rep["total_candidates"] == 4
    assert [r["label"] for r in rep["frontier"]] == ["cheap-weak", "balanced-best", "frontier-top"]
    assert [r["label"] for r in rep["dominated"]] == ["expensive-worse"]

    md = render_pareto_markdown(rep)
    assert "**PARETO**" in md
    assert "dominated" in md

    in_p = tmp_path / "runs.json"
    out_p = tmp_path / "pareto.json"
    in_p.write_text(json.dumps({"runs": runs}), encoding="utf-8")
    assert relay_main(["pareto", str(in_p), "--format", "json", "--out", str(out_p)]) == 0
    loaded = json.loads(out_p.read_text(encoding="utf-8"))
    assert loaded["frontier_count"] == 3
