"""Cost-vs-retention Pareto frontier analyzer for RelayBench multi-stage evaluation runs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def compute_pareto_frontier(candidates: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Identify non-dominated (cost_usd, score) points where lower cost and higher score win."""
    normalized: list[dict[str, Any]] = []
    for idx, c in enumerate(candidates):
        label = str(c.get("label") or c.get("target") or c.get("chain") or f"run-{idx}")
        cost = float(c.get("mean_cost_usd", c.get("cost_usd", 0.0)))
        score = float(c.get("mean_partial_credit", c.get("score", 0.0)))
        pass_at_1 = float(c.get("pass_at_1_rate", c.get("pass_at_1", score)))
        normalized.append(
            {
                "label": label,
                "cost_usd": round(cost, 6),
                "score": round(score, 6),
                "pass_at_1": round(pass_at_1, 6),
                "score_per_dollar": round(score / cost, 4) if cost > 0.0 else None,
            }
        )

    frontier: list[dict[str, Any]] = []
    dominated: list[dict[str, Any]] = []
    for i, a in enumerate(normalized):
        is_dom = False
        for j, b in enumerate(normalized):
            if i == j:
                continue
            if (
                b["cost_usd"] <= a["cost_usd"]
                and b["score"] >= a["score"]
                and (b["cost_usd"] < a["cost_usd"] or b["score"] > a["score"])
            ):
                is_dom = True
                break
        if is_dom:
            dominated.append(a)
        else:
            frontier.append(a)

    frontier.sort(key=lambda x: (x["cost_usd"], -x["score"]))
    dominated.sort(key=lambda x: (x["cost_usd"], -x["score"]))
    return {
        "total_candidates": len(normalized),
        "frontier_count": len(frontier),
        "dominated_count": len(dominated),
        "frontier": frontier,
        "dominated": dominated,
    }


def render_pareto_markdown(report: dict[str, Any]) -> str:
    """Render Pareto frontier results as a concise GitHub-Flavored Markdown table."""
    lines = [
        "### RelayBench Cost-vs-Retention Pareto Frontier",
        "",
        "| Model Chain / Target | Cost (USD) | Mean Score | Pass@1 | Score / $ | Status |",
        "| :--- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for row in report["frontier"]:
        spd = f"{row['score_per_dollar']:.2f}" if row["score_per_dollar"] is not None else "n/a"
        lines.append(
            f"| `{row['label']}` | ${row['cost_usd']:.4f} | {row['score']*100:.1f}% | "
            f"{row['pass_at_1']*100:.1f}% | {spd} | **PARETO** |"
        )
    for row in report["dominated"]:
        spd = f"{row['score_per_dollar']:.2f}" if row["score_per_dollar"] is not None else "n/a"
        lines.append(
            f"| `{row['label']}` | ${row['cost_usd']:.4f} | {row['score']*100:.1f}% | "
            f"{row['pass_at_1']*100:.1f}% | {spd} | dominated |"
        )
    return "\n".join(lines) + "\n"
