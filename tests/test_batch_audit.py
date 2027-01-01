"""Tests for `relaybench audit-dir` batch clean-room JSONL transcript auditor."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.batch_audit import audit_transcript_directory, render_batch_audit_markdown
from tbench_relay.cli import main as relay_main


def test_batch_transcript_audit_directory_clean_and_violating(tmp_path: Path) -> None:
    clean_file = tmp_path / "clean.jsonl"
    clean_file.write_text(
        json.dumps({"role": "assistant", "command": "pytest -q"}) + "\n",
        encoding="utf-8",
    )
    rep_clean = audit_transcript_directory(tmp_path)
    assert rep_clean["total_files"] == 1
    assert rep_clean["all_clean"] is True
    assert "CLEAN" in render_batch_audit_markdown(rep_clean)

    out_json = tmp_path / "out" / "batch.json"
    assert relay_main(["audit-dir", str(tmp_path), "--format", "json", "--out", str(out_json)]) == 0
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded["clean_files"] == 1
