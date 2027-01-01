# Copyright 2026 Tbench Inc.
# SPDX-License-Identifier: LicenseRef-Apache-2.0-NC
"""Tests for additive Crucible Gate validator and leaderboard renderer."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.cli import main
from tbench_relay.crucible import (
    audit_transcript_clean_room,
    compute_token_jaccard,
    verify_crucible_summary,
)
from tbench_relay.leaderboard import build_leaderboard_rows, render_leaderboard_markdown


def test_compute_token_jaccard_bounds() -> None:
    assert compute_token_jaccard("", "") == 0.0
    assert compute_token_jaccard("def alpha(x): return x + 1", "def alpha(x): return x + 1") == 1.0
    assert compute_token_jaccard("def alpha(p): return p * 2", "class Beta: pass") < 0.35


def test_verify_crucible_summary_pass_and_failures() -> None:
    controls = [
        {"name": "starter", "reward": 0, "expected": 0},
        {"name": "oracle", "reward": 1, "expected": 1},
        {"name": "oracle-regrade", "reward": 1, "expected": 1},
        {"name": "alt-solution", "reward": 1, "expected": 1},
        {"name": "neg-drop-fence", "reward": 0, "expected": 0},
        {"name": "ablate-stage2", "reward": 0, "expected": 0},
    ]
    ok = verify_crucible_summary(
        controls,
        oracle_text="def solve_a(items): return sum(items)",
        alt_text="class Reducer: value = 0",
        max_jaccard=0.35,
    )
    assert ok["valid"] is True
    assert ok["passed_controls"] == 6
    assert ok["ablations_caught"] == 2
    assert ok["ablations_total"] == 2
    assert ok["regrade_diff"] == 0.0
    assert ok["token_jaccard"] is not None and ok["token_jaccard"] < 0.35

    bad_controls = [
        {"name": "starter", "reward": 0, "expected": 0},
        {"name": "oracle", "reward": 1, "expected": 1},
        {"name": "oracle-regrade", "reward": 0, "expected": 1},
        {"name": "alt-solution", "reward": 1, "expected": 1},
        {"name": "neg-drop-fence", "reward": 1, "expected": 0},
    ]
    bad = verify_crucible_summary(
        bad_controls,
        oracle_text="def same(x): return x",
        alt_text="def same(x): return x",
        max_jaccard=0.35,
    )
    assert bad["valid"] is False
    assert any("regrade_diff" in e for e in bad["errors"])
    assert any("ablations" in e for e in bad["errors"])
    assert any("Jaccard" in e for e in bad["errors"])


def test_audit_transcript_clean_room_wrapper(tmp_path: Path) -> None:
    tx = tmp_path / "tx.jsonl"
    tx.write_text(json.dumps({"tool": "bash", "cmd": "pytest -q"}) + "\n", encoding="utf-8")
    res = audit_transcript_clean_room(tx)
    assert "clean" in res
    assert isinstance(res["clean"], bool)
    assert res["clean"] == bool(res.get("clean_room"))


def test_leaderboard_ranking_and_markdown() -> None:
    rows = build_leaderboard_rows(
        [
            {
                "harness": "harness-b",
                "models": "m1 -> m2",
                "topology": "relay",
                "stages_solved": 2,
                "stages_total": 3,
                "rewrite_churn_pct": 12.0,
                "total_cost_usd": 1.0,
                "handoff_contract_score": 0.9,
                "clean_room": True,
            },
            {
                "harness": "harness-a",
                "models": "m1 -> m2 -> m3",
                "topology": "swarm_worktree",
                "stages_solved": 3,
                "stages_total": 3,
                "rewrite_churn_pct": 5.5,
                "total_cost_usd": 1.5,
                "handoff_contract_score": 0.98,
                "clean_room": True,
            },
        ]
    )
    assert [r["harness"] for r in rows] == ["harness-a", "harness-b"]
    assert rows[0]["rank"] == 1
    assert rows[0]["cost_per_solved_stage_usd"] == 0.5
    md = render_leaderboard_markdown(rows, title="Test Board")
    assert "## Test Board" in md
    assert "| 1 | `harness-a` |" in md
    assert "$0.50" in md


def test_cli_verify_crucible_and_leaderboard(tmp_path: Path, capsys) -> None:
    controls_path = tmp_path / "controls.json"
    controls_path.write_text(
        json.dumps(
            {
                "controls": [
                    {"name": "starter", "reward": 0, "expected": 0},
                    {"name": "oracle", "reward": 1, "expected": 1},
                    {"name": "oracle-regrade", "reward": 1, "expected": 1},
                    {"name": "alt-solution", "reward": 1, "expected": 1},
                    {"name": "neg-1", "reward": 0, "expected": 0},
                ]
            }
        ),
        encoding="utf-8",
    )
    oracle_p = tmp_path / "oracle.py"
    alt_p = tmp_path / "alt.py"
    oracle_p.write_text("def func_one(a): return a + 1\n", encoding="utf-8")
    alt_p.write_text("class SolverTwo: pass\n", encoding="utf-8")

    rc = main(["verify-crucible", str(controls_path), "--oracle", str(oracle_p), "--alt", str(alt_p), "--format", "json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is True

    entries_path = tmp_path / "entries.json"
    entries_path.write_text(
        json.dumps(
            [
                {"harness": "alpha", "stages_solved": 3, "stages_total": 3, "total_cost_usd": 0.9, "clean_room": True},
            ]
        ),
        encoding="utf-8",
    )
    rc2 = main(["leaderboard", str(entries_path), "--format", "markdown"])
    assert rc2 == 0
    out_md = capsys.readouterr().out
    assert "`alpha`" in out_md
    assert "100.0%" in out_md
