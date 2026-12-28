"""Self-contained HTML, Markdown, and terminal before/after RelayBench comparison reports."""

from __future__ import annotations

import html
import json
import math
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

from .metrics import is_clean_pass


def load_run_source(source: str | Path) -> tuple[dict[str, Any], str]:
    """Load an evaluation JSON artifact from a path or bundled `demo:base` / `demo:candidate`."""
    raw = str(source)
    if raw.startswith("demo:"):
        key = raw.split(":", 1)[1].strip()
        filename = {"base": "base.json", "candidate": "candidate.json"}.get(key)
        if not filename:
            raise FileNotFoundError(f"Unknown demo run: {raw!r}. Try demo:base or demo:candidate.")
        data_file = resources.files("tbench_relay").joinpath("data", filename)
        return json.loads(data_file.read_text(encoding="utf-8")), raw
    p = Path(source)
    return json.loads(p.read_text(encoding="utf-8")), str(p)


def load_demo_handoff() -> str:
    return resources.files("tbench_relay").joinpath("data", "HANDOFF.md").read_text(encoding="utf-8")


def build_comparison(candidate: Mapping[str, Any], baseline: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build structured task-by-task delta comparison between candidate and optional baseline."""
    base_tasks = {str(t["slug"]): t for t in (baseline.get("tasks") or [])} if baseline else {}
    rows: list[dict[str, Any]] = []
    for task in candidate.get("tasks") or []:
        slug = str(task["slug"])
        b = base_tasks.get(slug)
        c_mean = float(task.get("mean_partial_credit", 0.0))
        b_mean = float(b.get("mean_partial_credit", 0.0)) if b else None
        c_pass = float(task.get("pass_at_1_rate", 0.0))
        b_pass = float(b.get("pass_at_1_rate", 0.0)) if b else None
        rows.append(
            {
                "slug": slug,
                "domain": task.get("domain", ""),
                "candidate_mean_score": c_mean,
                "baseline_mean_score": b_mean,
                "delta_mean_pp": round((c_mean - b_mean) * 100.0, 2) if b_mean is not None else None,
                "candidate_pass_rate": c_pass,
                "baseline_pass_rate": b_pass,
                "delta_pass_pp": round((c_pass - b_pass) * 100.0, 2) if b_pass is not None else None,
                "candidate_cost_usd": float(task.get("mean_cost_usd", 0.0)),
                "baseline_cost_usd": float(b.get("mean_cost_usd", 0.0)) if b else None,
            }
        )
    return {
        "candidate_run_id": candidate.get("run_id"),
        "baseline_run_id": baseline.get("run_id") if baseline else None,
        "candidate_execution": candidate.get("execution") or {},
        "baseline_execution": baseline.get("execution") if baseline else None,
        "candidate_overall": candidate.get("overall") or {},
        "baseline_overall": baseline.get("overall") if baseline else None,
        "rows": rows,
    }


def render_comparison_markdown(comp: Mapping[str, Any]) -> str:
    ce = comp.get("candidate_execution") or {}
    co = comp.get("candidate_overall") or {}
    bo = comp.get("baseline_overall") or {}
    lines = [
        "# Tbench RelayBench Evaluation Report",
        "",
        f"- **Candidate run:** `{comp.get('candidate_run_id')}` (`provenance={ce.get('provenance')}`, `coverage={ce.get('coverage')}`, `driver={ce.get('driver_actual')}`)",
    ]
    if comp.get("baseline_run_id"):
        lines.append(f"- **Baseline run:** `{comp.get('baseline_run_id')}`")
    lines.extend(
        [
            f"- **Overall Mean Partial Credit:** `{float(co.get('mean_partial_credit', 0.0)) * 100:.1f}%`"
            + (
                f" (baseline `{float(bo.get('mean_partial_credit', 0.0)) * 100:.1f}%`, delta `{(float(co.get('mean_partial_credit', 0.0)) - float(bo.get('mean_partial_credit', 0.0))) * 100:+.1f}pp`)"
                if bo
                else ""
            ),
            f"- **Overall Pass@1 Rate:** `{float(co.get('pass_at_1_rate', 0.0)) * 100:.1f}%`",
            "",
            "| Suite | Baseline Score | Candidate Score | Delta | Candidate Pass@1 | Mean Cost |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for r in comp.get("rows") or []:
        b_str = f"{r['baseline_mean_score'] * 100:.1f}%" if r["baseline_mean_score"] is not None else "-"
        d_str = f"{r['delta_mean_pp']:+.1f}pp" if r["delta_mean_pp"] is not None else "-"
        lines.append(
            f"| `{r['slug']}` | {b_str} | {r['candidate_mean_score'] * 100:.1f}% | {d_str} | "
            f"{r['candidate_pass_rate'] * 100:.1f}% | ${r['candidate_cost_usd']:.4f} |"
        )
    return "\n".join(lines) + "\n"


def _chart_data(run: Mapping[str, Any]) -> dict[str, Any]:
    """Use all trials for cost and final Pass@1. Keep a fixed cohort for leg retention."""
    tasks = run.get("tasks") or []
    if not tasks or any(not task.get("trials") for task in tasks):
        return {}
    trials = [r for t in tasks for r in t["trials"]]
    costs = [r.get("cost_usd") for r in trials]
    # Local drivers can write a numeric zero even when billing is untracked.
    execution = run.get("execution") or {}
    known_cost = execution.get("accounting_complete") is not False and all(
        type(c) in (float, int) and math.isfinite(c) and c >= 0 for c in costs
    )
    n = len(trials)
    if (run.get("overall") or {}).get("n_trials", n) != n or execution.get("trials_executed", n) != n:
        return {}
    depths = {len(r.get("legs") or []) for r in trials}
    depth = next(iter(depths)) if len(depths) == 1 else 0
    retained = [0] * depth
    if depth:
        for trial in trials:
            for i, leg in enumerate(trial["legs"]):
                if not isinstance(leg, Mapping) or not is_clean_pass(
                    {"final_score": leg.get("score"), "legs": [leg]}
                ):
                    break
                retained[i] += 1
    return {
        "mix": sorted((t["slug"], len(t["trials"])) for t in tasks),
        "point": (sum(costs) / n, sum(map(is_clean_pass, trials)) / n) if known_cost else None,
        "retained": retained,
        "n": n,
    }


def _frontier(points: list[tuple[float, float]]) -> list[int]:
    return [
        i
        for i, (cost, rate) in enumerate(points)
        if not any(c <= cost and p >= rate and (c < cost or p > rate) for c, p in points)
    ]


def _charts(candidate: Mapping[str, Any], baseline: Mapping[str, Any] | None) -> str:
    data = [_chart_data(candidate)]
    if baseline is not None:
        data.append(_chart_data(baseline))
    if not all(data):
        return '<p class="sub">Charts require complete trial records.</p>'
    if len(data) == 2 and data[0]["mix"] != data[1]["mix"]:
        return '<p class="sub">Different suite or trial counts. No pooled comparison shown.</p>'
    colors = ["#5ce5c8", "#a3b2d0"]
    names = ["Candidate", "Baseline"]

    def mark(x: float, y: float, label: str, anchor: str = "start", fill: str = "#acbad0") -> str:
        return f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" font-size="12" text-anchor="{anchor}">{label}</text>'

    def svg(title: str, h: int, content: list[str]) -> str:
        return f'<svg role="img" viewBox="0 0 410 {h}" width="100%"><title>{title}</title>{"".join(content)}</svg>'

    def cost_chart() -> str:
        points = [d["point"] for d in data]
        if any(point is None for point in points):
            return '<p class="sub">Cost comparison unavailable because cost tracking is incomplete.</p>'
        best = _frontier(points)
        low, high = min(c for c, _ in points), max(c for c, _ in points)
        pad = max((high - low) * 0.45, high * 0.025, 0.0001)
        left, right = max(0.0, low - pad), high + pad

        plot = []
        for rate in (0, 0.25, 0.5, 0.75, 1):
            y = 160 - 142 * rate
            plot += [f'<path d="M46 {y}H376" stroke="#303e54"/>', mark(38, y + 4, f"{rate:.0%}", "end")]
        for i in range(3):
            plot.append(mark(46 + i * 165, 182, f"${left + (right - left) * i / 2:.4f}", "middle"))
        for i, (cost, rate) in enumerate(points):
            x, y = 46 + 330 * (cost - left) / (right - left), 160 - 142 * rate
            if i in best:
                plot.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{10 + i * 3}" stroke="{colors[i]}" fill="none"/>'
                )
            plot.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{6 - i * 2}" fill="{colors[i]}"/>')
            plot.append(mark(6, 208 + i * 19, f"{names[i]}  ·  ${cost:.4f}  ·  {rate:.1%}", fill=colors[i]))
        cost_svg = svg("Mean cost in USD per trial and final pass rate", 236, plot)
        return (
            f'<div class="card"><b>Cost vs final Pass@1</b>{cost_svg}'
            "<small>A ring marks a Pareto-efficient run. Lower mean cost and higher pass rate are better.</small></div>"
        )

    def retention_chart() -> str:
        if not data[0]["retained"] or any(len(d["retained"]) != len(data[0]["retained"]) for d in data):
            return '<p class="sub">Leg retention requires matching, non-empty leg counts.</p>'
        bars = []
        for step in range(len(data[0]["retained"])):
            for i, d in enumerate(data):
                count = d["retained"][step]
                y = 12 + step * 58 + i * 18
                if not i:
                    bars.append(mark(4, y + 12, f"Leg {step + 1}"))
                bars += [
                    f'<rect x="54" y="{y}" width="262" height="10" rx="3" fill="#29364b"/>',
                    f'<rect x="54" y="{y}" width="{262 * count / d["n"]:.2f}" height="10" rx="3" fill="{colors[i]}"/>',
                    mark(325, y + 10, f"{count}/{d['n']}", fill=colors[i]),
                ]
        end = 58 * len(data[0]["retained"])
        for i in range(len(data)):
            bars.append(mark(6, end + 34 + i * 19, names[i], fill=colors[i]))
        retention = svg("Trials with full scores through each leg", end + 62, bars)
        return (
            f'<div class="card"><b>Full-score retention</b>{retention}'
            "<small>Each bar counts trials that passed every leg so far. "
            "Measuring the effect of removing a leg requires separate runs.</small></div>"
        )

    return f'<div class="charts">{cost_chart()}{retention_chart()}</div>'


def render_comparison_html(
    comp: Mapping[str, Any],
    *,
    candidate: Mapping[str, Any] | None = None,
    baseline: Mapping[str, Any] | None = None,
) -> str:
    """Render a zero-dependency self-contained dark-mode HTML comparison report."""
    ce = comp.get("candidate_execution") or {}
    co = comp.get("candidate_overall") or {}
    bo = comp.get("baseline_overall") or {}
    esc = html.escape
    rows_html: list[str] = []
    for r in comp.get("rows") or []:
        b_str = f"{r['baseline_mean_score'] * 100:.1f}%" if r["baseline_mean_score"] is not None else "-"
        d_val = r["delta_mean_pp"]
        d_cls = "pos" if (d_val is not None and d_val > 0) else ("neg" if (d_val is not None and d_val < 0) else "neu")
        d_str = f"{d_val:+.1f}pp" if d_val is not None else "-"
        cost = "Untracked" if ce.get("accounting_complete") is False else f"${r['candidate_cost_usd']:.4f}"
        rows_html.append(
            "<tr>"
            f"<td><code>{esc(str(r['slug']))}</code></td>"
            f"<td>{b_str}</td>"
            f"<td><strong>{r['candidate_mean_score'] * 100:.1f}%</strong></td>"
            f"<td class='{d_cls}'>{d_str}</td>"
            f"<td>{r['candidate_pass_rate'] * 100:.1f}%</td>"
            f"<td>{cost}</td>"
            "</tr>"
        )

    c_pct = float(co.get("mean_partial_credit", 0.0)) * 100.0
    b_pct = float(bo.get("mean_partial_credit", 0.0)) * 100.0 if bo else None
    delta_badge = f"{c_pct - b_pct:+.1f}pp vs baseline" if b_pct is not None else "Single run"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>RelayBench Report - {esc(str(comp.get('candidate_run_id') or 'run'))}</title>
<style>
  :root {{ --bg:#0b0f17; --card:#121826; --border:#232c3d; --fg:#e5e7eb; --muted:#9ca3af; --pos:#22c55e; --neg:#ef4444; --acc:#60a5fa; }}
  body {{ margin:0; padding:32px; font-family:ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--fg); }}
  .wrap {{ max-width:960px; margin:0 auto; }}
  h1 {{ margin:0 0 8px; font-size:24px; letter-spacing:-0.02em; }}
  .sub {{ color:var(--muted); font-size:14px; margin-bottom:24px; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-bottom:24px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px; }}
  .label {{ font-size:12px; color:var(--muted); text-transform:uppercase; letter-spacing:0.06em; }}
  .val {{ font-size:26px; font-weight:700; margin-top:6px; }}
  .charts {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,350px),1fr)); gap:12px; margin:0 0 22px; }}
  .charts svg {{ display:block; margin:12px 0; }}
  .charts small {{ color:#acbad0; display:block; line-height:1.45; }}
  .scroll {{ overflow-x:auto; }}
  @media(max-width:540px) {{ body {{ padding:12px; }} }}
  table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--border); border-radius:10px; overflow:hidden; }}
  th, td {{ text-align:left; padding:12px 14px; border-bottom:1px solid var(--border); font-size:14px; }}
  th {{ color:var(--muted); font-weight:600; font-size:12px; text-transform:uppercase; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:13px; color:var(--acc); }}
  .pos {{ color:var(--pos); font-weight:600; }}
  .neg {{ color:var(--neg); font-weight:600; }}
  .neu {{ color:var(--muted); }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Tbench RelayBench Diff Report</h1>
  <div class="sub">
    Candidate <code>{esc(str(comp.get('candidate_run_id')))}</code> ·
    Provenance <code>{esc(str(ce.get('provenance')))}</code> ·
    Coverage <code>{esc(str(ce.get('coverage')))}</code> ·
    Leaderboard Eligible <code>{esc(str(ce.get('leaderboard_eligible')))}</code>
  </div>
  <div class="cards">
    <div class="card"><div class="label">Mean Partial Credit</div><div class="val">{c_pct:.1f}%</div></div>
    <div class="card"><div class="label">Comparison</div><div class="val">{esc(delta_badge)}</div></div>
    <div class="card"><div class="label">Pass@1 Rate</div><div class="val">{float(co.get('pass_at_1_rate', 0.0)) * 100:.1f}%</div></div>
    <div class="card"><div class="label">Executed Trials</div><div class="val">{esc(str(ce.get('trials_executed', 0)))} / {esc(str(ce.get('trials_expected', 0)))}</div></div>
  </div>
  {_charts(candidate, baseline) if candidate is not None else ""}
  <div class="scroll"><table>
    <thead><tr><th>Suite</th><th>Baseline</th><th>Candidate</th><th>Delta</th><th>Pass@1</th><th>Mean Cost</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table></div>
</div>
</body>
</html>
"""
