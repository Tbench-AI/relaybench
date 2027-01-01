"""Budget-enforcing HANDOFF.md compactor preserving required sections and code references."""

from __future__ import annotations

import re
from typing import Any

from .handoff import DEFAULT_HANDOFF_MAX_BYTES, audit_handoff

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^```")


def _split_sections(text: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    cur_head = ""
    cur_lines: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE_RE.match(line.strip()):
            in_fence = not in_fence
        if not in_fence and _HEADING_RE.match(line):
            if cur_head or cur_lines:
                sections.append((cur_head, cur_lines))
            cur_head = line
            cur_lines = []
        else:
            cur_lines.append(line)
    if cur_head or cur_lines:
        sections.append((cur_head, cur_lines))
    return sections


def _compact_lines(lines: list[str], *, strip_blank_runs: bool = True) -> list[str]:
    out: list[str] = []
    prev_blank = False
    for ln in lines:
        s = ln.rstrip()
        if not s:
            if strip_blank_runs and prev_blank:
                continue
            prev_blank = True
            out.append("")
        else:
            prev_blank = False
            out.append(s)
    return out


def compact_handoff_text(
    text: str,
    *,
    max_bytes: int = DEFAULT_HANDOFF_MAX_BYTES,
) -> dict[str, Any]:
    """Deterministically compact a HANDOFF.md document to fit within `max_bytes`.

    Preserves all headings, backticked file/command references, and bullet items
    as long as possible before trimming lower-priority prose lines from the largest
    sections.
    """
    if max_bytes < 256:
        raise ValueError("max_bytes must be >= 256")
    orig_bytes = len(text.encode("utf-8"))
    before_audit = audit_handoff(text, max_bytes=max_bytes)

    sections = [(h, _compact_lines(ls)) for h, ls in _split_sections(text)]

    def render(secs: list[tuple[str, list[str]]]) -> str:
        parts: list[str] = []
        for h, ls in secs:
            if h:
                parts.append(h)
            parts.extend(ls)
        return "\n".join(parts).strip() + "\n"

    rendered = render(sections)
    trimmed_lines = 0

    # Pass 1: drop non-bullet, non-code-ref narrative prose lines from longest section first
    while len(rendered.encode("utf-8")) > max_bytes:
        cand_sec = -1
        cand_idx = -1
        best_len = -1
        for si, (_h, ls) in enumerate(sections):
            for li in range(len(ls) - 1, -1, -1):
                line = ls[li].strip()
                if not line or "`" in line or line.startswith(("-", "*", "1.", "2.", "3.")):
                    continue
                if len(ls) > best_len:
                    best_len = len(ls)
                    cand_sec, cand_idx = si, li
                    break
        if cand_sec < 0:
            break
        sections[cand_sec][1].pop(cand_idx)
        trimmed_lines += 1
        rendered = render(sections)

    # Pass 2: if still over budget, trim trailing non-empty lines from largest section (keep >= 1 line per section)
    while len(rendered.encode("utf-8")) > max_bytes:
        nonempty_secs = [
            (len("\n".join(ls).encode("utf-8")), si)
            for si, (_h, ls) in enumerate(sections)
            if sum(1 for x in ls if x.strip()) > 1
        ]
        if not nonempty_secs:
            break
        _, si = max(nonempty_secs)
        ls = sections[si][1]
        for li in range(len(ls) - 1, -1, -1):
            if ls[li].strip():
                ls.pop(li)
                trimmed_lines += 1
                break
        rendered = render(sections)

    # Final hard UTF-8 safe cap if headers alone exceed max_bytes
    raw = rendered.encode("utf-8")
    if len(raw) > max_bytes:
        rendered = raw[: max_bytes - 1].decode("utf-8", errors="ignore").rstrip() + "\n"

    after_bytes = len(rendered.encode("utf-8"))
    after_audit = audit_handoff(rendered, max_bytes=max_bytes)
    return {
        "original_bytes": orig_bytes,
        "compacted_bytes": after_bytes,
        "bytes_saved": max(0, orig_bytes - after_bytes),
        "within_budget": after_bytes <= max_bytes,
        "trimmed_lines": trimmed_lines,
        "score_before": before_audit["score"],
        "score_after": after_audit["score"],
        "text": rendered,
    }
