"""Exercise the same offline grader that evaluates submitted agents."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tbench_relay.suites import select_suites
from tbench_relay.verify import grade_cumulative_workspace, verify_suites

SUITE = Path(__file__).resolve().parents[1] / "examples" / "podmemory-anki-handoff"


def test_verify_anki_handoff():
    report = verify_suites([str(SUITE)], max_crucible_jaccard=0.35)
    assert report["all_passed"], report
    phases = report["results"][0]["phases"]
    assert phases["nop_zero"]["score"] == 0
    assert phases["regrade_determinism"]["diff"] == 0
    assert phases["stage_ablation"]["ablated_score"] == 0.1667
    assert {case["case"] for case in phases["crucible_valid"]["cases"]} == {"by-note"}
    invalid = phases["crucible_invalid"]["cases"]
    assert {case["case"]: case["score"] for case in invalid} == {
        "notes-only": 0.8333,
        "counts-only": 0.5,
    }


@pytest.mark.parametrize(
    "policy, source, expected",
    [
        ("one-per-note", None, 1.0),
        ("totals", None, 0.6667),
        ("one-per-note", "raise ImportError('broken import')", 0.1667),
        (
            "one-per-note",
            "def diagnose(db, expected): raise RuntimeError('setup')",
            0.1667,
        ),
    ],
)
def test_policy_and_setup_errors(tmp_path, policy, source, expected):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "deck")
    (workspace / "HANDOFF.md").write_text(f"Policy: {policy}\n", encoding="utf-8")
    if source is None:
        worker = SUITE / "stages/02-check/solution/solve.py"
        subprocess.run([sys.executable, str(worker), str(workspace)], check=True)
    else:
        (workspace / "check.py").write_text(source, encoding="utf-8")
    (meta,) = select_suites([str(SUITE)])
    grade = grade_cumulative_workspace(SUITE, meta, workspace)
    # Six checks. A broken import or setup earns only the planner point.
    assert grade["harness_ok"] and grade["total_tests"] == 6
    assert grade["score"] == expected, grade
