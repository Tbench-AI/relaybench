"""Structural coverage and rubric telemetry reporter across discovered RelayBench suites."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .suites import discover_suites


def build_suite_stats_report(*, extra_dir: Path | None = None) -> dict[str, Any]:
    """Summarize topologies, stage counts, and visibility distribution across discovered suites."""
    suites = discover_suites(extra_dir=extra_dir)
    by_topology: dict[str, int] = {}
    by_visibility: dict[str, int] = {}
    total_stages = 0

    rows: list[dict[str, Any]] = []
    for s in suites:
        topo = str(s.get("topology") or "sequential")
        vis = str(s.get("visibility") or "public_reference")
        sc = int(s.get("stage_count") or 0)
        by_topology[topo] = by_topology.get(topo, 0) + 1
        by_visibility[vis] = by_visibility.get(vis, 0) + 1
        total_stages += sc
        rows.append(
            {
                "slug": str(s["slug"]),
                "topology": topo,
                "visibility": vis,
                "stage_count": sc,
                "domain": str(s.get("domain") or ""),
            }
        )

    return {
        "total_suites": len(rows),
        "total_stages": total_stages,
        "avg_stages_per_suite": round(total_stages / max(1, len(rows)), 2),
        "by_topology": dict(sorted(by_topology.items())),
        "by_visibility": dict(sorted(by_visibility.items())),
        "suites": rows,
    }


def render_suite_stats_markdown(report: dict[str, Any]) -> str:
    """Render suite telemetry report as a concise Markdown table."""
    lines = [
        "### RelayBench Suite Telemetry Summary",
        "",
        f"- **Total suites**: {report['total_suites']} ({report['total_stages']} total stages, avg {report['avg_stages_per_suite']}/suite)",
        f"- **Topologies**: {', '.join(f'`{k}`={v}' for k, v in report['by_topology'].items())}",
        "",
        "| Suite Slug | Topology | Stages | Visibility | Domain |",
        "| :--- | :--- | ---: | :--- | :--- |",
    ]
    for s in report["suites"]:
        lines.append(
            f"| `{s['slug']}` | `{s['topology']}` | {s['stage_count']} | `{s['visibility']}` | {s['domain']} |"
        )
    return "\n".join(lines) + "\n"
