"""Handoff packet token-efficiency, section-density, and cross-shift diff analyzer."""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

from .handoff import DEFAULT_HANDOFF_MAX_BYTES, audit_handoff

_HEADING_RE = re.compile(r"^\s*#{1,3}\s+(.+?)\s*$")
_CODE_SPAN_RE = re.compile(r"`[^`\n]+`")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")


def analyze_handoff_metrics(
    text: str,
    *,
    root: Path | None = None,
    max_bytes: int = DEFAULT_HANDOFF_MAX_BYTES,
) -> dict[str, Any]:
    """Compute structural quality, estimated token cost, information density, and section breakdown."""
    audit = audit_handoff(text, root=root, max_bytes=max_bytes)
    raw_bytes = len(text.encode("utf-8"))
    lines = text.splitlines()
    non_empty = [ln for ln in lines if ln.strip()]
    words = re.findall(r"\S+", text)
    est_tokens = max(1, int(round(len(words) * 1.33))) if words else 0

    code_spans = _CODE_SPAN_RE.findall(text)
    bullet_lines = [ln for ln in non_empty if _BULLET_RE.match(ln)]

    sections: list[dict[str, Any]] = []
    cur_title = "(preamble)"
    cur_lines: list[str] = []
    for ln in lines:
        m = _HEADING_RE.match(ln)
        if m:
            if cur_lines:
                sec_text = "\n".join(cur_lines)
                sections.append(
                    {
                        "heading": cur_title,
                        "bytes": len(sec_text.encode("utf-8")),
                        "lines": len(cur_lines),
                        "code_refs": len(_CODE_SPAN_RE.findall(sec_text)),
                    }
                )
            cur_title = m.group(1)
            cur_lines = []
        else:
            cur_lines.append(ln)
    if cur_lines:
        sec_text = "\n".join(cur_lines)
        sections.append(
            {
                "heading": cur_title,
                "bytes": len(sec_text.encode("utf-8")),
                "lines": len(cur_lines),
                "code_refs": len(_CODE_SPAN_RE.findall(sec_text)),
            }
        )

    budget_utilization_pct = round(100.0 * raw_bytes / max(1, max_bytes), 2)
    grounding_density = round(len(code_spans) / max(1, len(non_empty)), 3)
    bullet_ratio = round(len(bullet_lines) / max(1, len(non_empty)), 3)

    return {
        "static_score": audit["score"],
        "bytes": raw_bytes,
        "max_bytes": max_bytes,
        "budget_utilization_pct": budget_utilization_pct,
        "estimated_tokens": est_tokens,
        "line_count": len(lines),
        "non_empty_lines": len(non_empty),
        "code_references": len(code_spans),
        "grounding_density": grounding_density,
        "bullet_ratio": bullet_ratio,
        "sections": sections,
        "findings_count": len(audit.get("findings") or []),
        "findings": audit.get("findings") or [],
    }


def diff_handoffs(
    before_text: str,
    after_text: str,
    *,
    before_label: str = "shift_1/HANDOFF.md",
    after_label: str = "shift_2/HANDOFF.md",
    root: Path | None = None,
) -> dict[str, Any]:
    """Compare two sequential HANDOFF.md packets across shifts for drift, bloat, and quality delta."""
    m_before = analyze_handoff_metrics(before_text, root=root)
    m_after = analyze_handoff_metrics(after_text, root=root)
    unified = "".join(
        difflib.unified_diff(
            before_text.splitlines(keepends=True),
            after_text.splitlines(keepends=True),
            fromfile=before_label,
            tofile=after_label,
        )
    )
    before_secs = {s["heading"] for s in m_before["sections"]}
    after_secs = {s["heading"] for s in m_after["sections"]}
    return {
        "before_label": before_label,
        "after_label": after_label,
        "score_delta": m_after["static_score"] - m_before["static_score"],
        "bytes_delta": m_after["bytes"] - m_before["bytes"],
        "tokens_delta": m_after["estimated_tokens"] - m_before["estimated_tokens"],
        "added_sections": sorted(after_secs - before_secs),
        "removed_sections": sorted(before_secs - after_secs),
        "before": m_before,
        "after": m_after,
        "unified_diff": unified,
    }
