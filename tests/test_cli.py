"""End-to-end CLI integration tests for `relaybench`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tbench_relay.cli import main


def test_cli_full_developer_workflow(tmp_path: Path, capsys) -> None:
    assert main(["suites"]) == 0
    assert main(["models", "--open-weights"]) == 0

    ho = tmp_path / "HANDOFF.md"
    assert main(["handoff", "init", str(ho)]) == 0
    assert ho.is_file()
    assert main(["handoff", "score", "demo:handoff", "--explain"]) == 0

    # Route dry-run (feasible & infeasible)
    assert main(["route", "--suite", "ledger-settlement-relay", "--budget-usd", "0.50", "--open-weights", "--dry-run"]) == 0
    assert main(["route", "--suite", "ledger-settlement-relay", "--budget-usd", "0.0001"]) == 1

    # Scaffold & verify
    assert main(["new-task", "cli-test-relay", "--stages", "3", "--out-dir", str(tmp_path)]) == 0
    assert main(["verify", "--suite", str(tmp_path / "cli-test-relay")]) == 0

    # Eval -> MAGRPO JSONL -> HTML diff report
    run_json = tmp_path / "run.json"
    rollouts = tmp_path / "rollouts.jsonl"
    diff_html = tmp_path / "diff.html"
    assert main(["eval", "--suite", "ledger-settlement-relay", "--driver", "oracle", "--trials", "2", "--out", str(run_json)]) == 0
    assert main(["magrpo-export", "--input", str(run_json), "--out", str(rollouts)]) == 0
    lines = rollouts.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[0])["task_slug"] == "ledger-settlement-relay"

    assert main(["report", "demo:candidate", "--base", "demo:base", "--format", "html", "--out", str(diff_html)]) == 0
    assert "Tbench RelayBench Diff Report" in diff_html.read_text(encoding="utf-8")


@pytest.mark.parametrize("command", ["lint", "score"])
@pytest.mark.parametrize("comment_posted", [True, False])
@pytest.mark.parametrize(("min_score", "expected"), [("0", 0), ("101", 1)])
def test_comment_pr_never_changes_handoff_exit_code(monkeypatch, command, comment_posted, min_score, expected) -> None:
    bodies = []

    def fake_post(body, **kwargs):
        bodies.append(body)
        if comment_posted:
            return {"status": "created", "posted": True}
        return {"status": "skipped", "posted": False, "reason": "insufficient_permission", "http_status": 403}

    monkeypatch.setattr("tbench_relay.cli.post_or_update_pr_comment", fake_post)
    args = ["handoff", command, "demo:handoff", "--min-score", min_score]
    assert main(args) == expected
    assert bodies == []
    assert main([*args, "--comment-pr"]) == expected
    assert len(bodies) == 1
    assert ("**PASS**" in bodies[0]) is (expected == 0)
