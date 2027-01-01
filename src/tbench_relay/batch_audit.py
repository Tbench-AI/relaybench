"""Batch clean-room directory transcript auditor (`relaybench audit-dir`)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .audit import audit_transcript


def audit_transcript_directory(
    directory: Path,
    *,
    container: str | None = None,
    protected_globs: Sequence[str] = ("config/suite_spec.json",),
    forbidden_patterns: Sequence[str] = (),
) -> dict[str, Any]:
    """Audit every `.jsonl` transcript file under `directory` for clean-room compliance."""
    files = sorted(directory.rglob("*.jsonl"))
    results: list[dict[str, Any]] = []
    violation_counts: dict[str, int] = {}
    clean_count = 0

    for fpath in files:
        rep = audit_transcript(
            fpath,
            container=container,
            protected_globs=tuple(protected_globs),
            forbidden_patterns=tuple(forbidden_patterns),
        )
        is_clean = bool(rep.get("clean_room"))
        if is_clean:
            clean_count += 1
        viols = rep.get("violations") or []
        for v in viols:
            code = str(v.get("rule_id") or v.get("code") or "UNKNOWN")
            violation_counts[code] = violation_counts.get(code, 0) + 1
        results.append(
            {
                "path": str(fpath.relative_to(directory)).replace("\\", "/"),
                "clean_room": is_clean,
                "violations_count": len(viols),
            }
        )

    return {
        "directory": str(directory),
        "total_files": len(files),
        "clean_files": clean_count,
        "violating_files": len(files) - clean_count,
        "all_clean": len(files) > 0 and clean_count == len(files),
        "violation_counts": dict(sorted(violation_counts.items())),
        "files": results,
    }


def render_batch_audit_markdown(report: dict[str, Any]) -> str:
    """Render batch transcript audit summary as Markdown."""
    verdict = "CLEAN" if report["all_clean"] else "VIOLATIONS FOUND"
    lines = [
        f"### RelayBench Batch Clean-Room Audit (`{verdict}`)",
        "",
        f"- **Transcripts audited**: {report['total_files']} ({report['clean_files']} clean, {report['violating_files']} violating)",
        "",
        "| Transcript | Status | Violations |",
        "| :--- | :---: | ---: |",
    ]
    for f in report["files"]:
        tag = "CLEAN" if f["clean_room"] else "FAIL"
        lines.append(f"| `{f['path']}` | **{tag}** | {f['violations_count']} |")
    return "\n".join(lines) + "\n"
