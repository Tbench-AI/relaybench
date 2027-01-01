"""Per-stage regression and retention-drop comparison matrix between two RelayBench eval runs."""

from __future__ import annotations

from typing import Any


def _extract_stage_rates(run_data: dict[str, Any]) -> dict[str, dict[str, float]]:
    stats: dict[str, dict[str, float]] = {}
    suites = run_data.get("suites") or []
    for suite in suites:
        slug = str(suite.get("slug") or suite.get("suite") or "suite")
        trials = suite.get("trials") or []
        per_stage: dict[str, list[float]] = {}
        for tr in trials:
            for st in tr.get("stages") or []:
                sid = str(st.get("stage_id") or st.get("id") or "stage")
                passed = 1.0 if st.get("passed") else 0.0
                per_stage.setdefault(sid, []).append(passed)
        for sid, vals in per_stage.items():
            key = f"{slug}:{sid}"
            stats[key] = {"pass_rate": sum(vals) / len(vals), "trials": float(len(vals))}
    return stats


def compare_stage_runs(base_run: dict[str, Any], cand_run: dict[str, Any]) -> dict[str, Any]:
    """Compare per-stage pass rates between a baseline and candidate RelayBench run."""
    base_map = _extract_stage_rates(base_run)
    cand_map = _extract_stage_rates(cand_run)
    keys = sorted(set(base_map) | set(cand_map))
    rows: list[dict[str, Any]] = []
    regressions = 0
    improvements = 0
    for k in keys:
        b = base_map.get(k, {}).get("pass_rate", 0.0)
        c = cand_map.get(k, {}).get("pass_rate", 0.0)
        delta = round(c - b, 4)
        status = "improved" if delta > 1e-6 else ("regressed" if delta < -1e-6 else "unchanged")
        if status == "regressed":
            regressions += 1
        elif status == "improved":
            improvements += 1
        rows.append({"stage": k, "base_pass_rate": round(b, 4), "cand_pass_rate": round(c, 4), "delta": delta, "status": status})
    return {
        "total_stages": len(rows),
        "improvements": improvements,
        "regressions": regressions,
        "rows": rows,
    }


def render_stage_diff_markdown(diff: dict[str, Any]) -> str:
    lines = [
        f"### Stage Regression Matrix ({diff['improvements']} improved, {diff['regressions']} regressed)",
        "",
        "| Suite:Stage | Base | Candidate | Delta | Status |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for r in diff["rows"]:
        lines.append(
            f"| `{r['stage']}` | {r['base_pass_rate']:.1%} | {r['cand_pass_rate']:.1%} | {r['delta']:+.1%} | {r['status']} |"
        )
    return "\n".join(lines) + "\n"
