# Copyright 2026 Tbench Inc.
# SPDX-License-Identifier: LicenseRef-Apache-2.0-NC
"""Reproducible multi-agent swarm & cross-harness cost-vs-handoff leaderboard."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def build_leaderboard_rows(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize and rank multi-agent / cross-harness RelayBench results.

    Ranks primarily by higher `pass_rate`, then lower `rewrite_churn_pct`,
    then lower `cost_per_solved_stage_usd` (if provided).
    """
    rows: list[dict[str, Any]] = []
    for raw in entries:
        solved = int(raw.get("stages_solved", 0))
        total = max(1, int(raw.get("stages_total", 1)))
        total_cost = raw.get("total_cost_usd")
        if total_cost is not None:
            cps: float | None = round(float(total_cost) / solved, 4) if solved > 0 else None
        elif raw.get("cost_per_solved_stage_usd") is not None:
            cps = round(float(raw["cost_per_solved_stage_usd"]), 4)
        else:
            cps = None
        pass_rate = float(raw.get("pass_rate", solved / total))
        churn = float(raw.get("rewrite_churn_pct", 0.0))
        handoff_score = float(raw.get("handoff_contract_score", 0.0))
        rows.append(
            {
                "harness": str(raw.get("harness", "unknown")),
                "models": str(raw.get("models", "-")),
                "topology": str(raw.get("topology", "relay")),
                "stages_solved": solved,
                "stages_total": total,
                "pass_rate": round(pass_rate, 4),
                "rewrite_churn_pct": round(churn, 2),
                "cost_per_solved_stage_usd": cps,
                "handoff_contract_score": round(handoff_score, 3),
                "clean_room": bool(raw.get("clean_room", True)),
            }
        )

    rows.sort(
        key=lambda r: (
            -r["pass_rate"],
            r["rewrite_churn_pct"],
            r["cost_per_solved_stage_usd"] if r["cost_per_solved_stage_usd"] is not None else float("inf"),
            r["harness"],
        )
    )
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank
    return rows


def render_leaderboard_markdown(rows: Sequence[Mapping[str, Any]], title: str = "RelayBench Multi-Agent Handoff Leaderboard") -> str:
    """Render ranked rows as a deterministic Markdown table."""
    lines = [
        f"## {title}",
        "",
        "| Rank | Harness | Models | Topology | Pass Rate | Rewrite Churn | Cost / Solved Stage | Handoff Score | Clean-Room |",
        "| ---: | --- | --- | --- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for r in rows:
        cps = r.get("cost_per_solved_stage_usd")
        cps_str = f"${cps:.2f}" if cps is not None else "-"
        cr = "PASS" if r.get("clean_room") else "FAIL"
        lines.append(
            f"| {r['rank']} | `{r['harness']}` | {r['models']} | {r['topology']} | "
            f"{r['pass_rate'] * 100:.1f}% | {r['rewrite_churn_pct']:.1f}% | {cps_str} | "
            f"{r['handoff_contract_score']:.2f} | {cr} |"
        )
    return "\n".join(lines) + "\n"
