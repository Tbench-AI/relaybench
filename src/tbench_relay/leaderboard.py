"""Aggregate verified RelayBench submission bundles into ranked leaderboard tables."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from .submissions import verify_submission_file


def collect_leaderboard_rows(submissions_dir: Path, *, verified_only: bool = True) -> list[dict[str, Any]]:
    """Scan a directory tree for `submission.json` bundles and return ranked rows."""
    rows: list[dict[str, Any]] = []
    if not submissions_dir.exists():
        return rows
    for path in sorted(submissions_dir.rglob("submission.json")):
        try:
            ver = verify_submission_file(path)
        except Exception:
            ver = {"ok": False, "errors": ["failed to parse submission"]}
        is_valid = bool(ver.get("valid", ver.get("ok", False)))
        if verified_only and not is_valid:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        metrics = data.get("metrics") or {}
        rows.append({
            "org": str(data.get("org") or "unknown"),
            "target": str(data.get("target") or path.parent.name),
            "weight_class": str(data.get("weight_class") or "unknown"),
            "verified": is_valid,
            "pass_rate": float(metrics.get("end_to_end_pass_rate", metrics.get("pass_rate", 0.0)) or 0.0),
            "retention": float(metrics.get("handoff_retention", metrics.get("retention", 0.0)) or 0.0),
            "mean_cost_usd": float(metrics.get("mean_cost_usd", metrics.get("cost_usd", 0.0)) or 0.0),
            "path": str(path),
        })
    rows.sort(key=lambda r: (-r["pass_rate"], -r["retention"], r["mean_cost_usd"], r["target"]))
    for idx, row in enumerate(rows, start=1):
        row["rank"] = idx
    return rows


def render_leaderboard_markdown(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| Rank | Org | Target | Class | Pass Rate | Retention | Cost (USD) | Verified |",
        "| ---: | --- | --- | --- | ---: | ---: | ---: | :---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['rank']} | {r['org']} | `{r['target']}` | {r['weight_class']} | "
            f"{r['pass_rate']:.1%} | {r['retention']:.1%} | ${r['mean_cost_usd']:.4f} | "
            f"{'YES' if r['verified'] else 'NO'} |"
        )
    return "\n".join(lines) + "\n"


def render_leaderboard_csv(rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    fields = ["rank", "org", "target", "weight_class", "pass_rate", "retention", "mean_cost_usd", "verified"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()
