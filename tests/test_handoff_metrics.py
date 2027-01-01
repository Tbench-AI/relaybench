"""Tests for `relaybench analyze-handoff` token efficiency, section density, and shift diff metrics."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.cli import main as relay_main
from tbench_relay.handoff import HANDOFF_TEMPLATE
from tbench_relay.handoff_metrics import analyze_handoff_metrics, diff_handoffs


def test_analyze_handoff_metrics_and_cross_shift_diff(tmp_path: Path) -> None:
    shift1 = tmp_path / "HANDOFF_1.md"
    shift2 = tmp_path / "HANDOFF_2.md"
    shift1.write_text(HANDOFF_TEMPLATE, encoding="utf-8")
    shift2_text = (
        HANDOFF_TEMPLATE
        + "\n## Rollback & Observability\n"
        + "- Verified `src/app/engine.py` under `pytest -q` -> `12 passed, 0 failed`.\n"
    )
    shift2.write_text(shift2_text, encoding="utf-8")

    m1 = analyze_handoff_metrics(HANDOFF_TEMPLATE)
    assert m1["static_score"] > 0
    assert m1["estimated_tokens"] > 0
    assert len(m1["sections"]) >= 4
    assert m1["code_references"] >= 3

    d = diff_handoffs(HANDOFF_TEMPLATE, shift2_text)
    assert d["bytes_delta"] > 0
    assert d["tokens_delta"] > 0
    assert "Rollback & Observability" in d["added_sections"]
    assert "+## Rollback & Observability" in d["unified_diff"]

    out_json = tmp_path / "analysis.json"
    assert relay_main(["analyze-handoff", str(shift1), "--diff", str(shift2), "--format", "json", "--out", str(out_json)]) == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["added_sections"] == ["Rollback & Observability"]
