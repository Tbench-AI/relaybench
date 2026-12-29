"""Tests for multi_repo topology validation, per-repo protected locks, Docker mount args, and public suite."""

from __future__ import annotations

from pathlib import Path

import pytest

from tbench_relay.suite_validation import validate_suite_manifest
from tbench_relay.verify import _multi_repo_docker_mount_args, verify_suites


def test_multi_repo_manifest_validation_rejects_under_two_or_overlapping_repos() -> None:
    base_stage = {
        "id": "01-stage",
        "instruction": "stages/01/instruction.md",
        "solution": "stages/01/solution/solve.py",
        "verifier": "stages/01/tests/test_01.py",
    }
    with pytest.raises(ValueError, match="at least 2"):
        validate_suite_manifest(
            {
                "slug": "bad-single-repo",
                "schema_version": "relay-0.1",
                "topology": "multi_repo",
                "handoff_path": "HANDOFF.md",
                "handoff_max_bytes": 16384,
                "min_stage_ablation_drop": 0.25,
                "regrade_max_diff": 0.0,
                "protected_globs": [],
                "repos": [{"name": "repo-api", "path": "repo-api", "protected_globs": []}],
                "stages": [base_stage],
            }
        )

    with pytest.raises(ValueError, match="overlapping multi-repo paths"):
        validate_suite_manifest(
            {
                "slug": "bad-overlap",
                "schema_version": "relay-0.1",
                "topology": "multi_repo",
                "handoff_path": "HANDOFF.md",
                "handoff_max_bytes": 16384,
                "min_stage_ablation_drop": 0.25,
                "regrade_max_diff": 0.0,
                "protected_globs": [],
                "repos": [
                    {"name": "repo-a", "path": "services", "protected_globs": []},
                    {"name": "repo-b", "path": "services/worker", "protected_globs": []},
                ],
                "stages": [base_stage],
            }
        )


def test_multi_repo_docker_mount_args(tmp_path: Path) -> None:
    (tmp_path / "repo-api").mkdir()
    (tmp_path / "repo-worker").mkdir()
    args = _multi_repo_docker_mount_args(tmp_path, ["repo-api", "repo-worker"], mode="ro")
    assert len(args) == 4
    assert args[0] == "-v" and args[1].endswith(":/workspace/repo-api:ro")
    assert args[2] == "-v" and args[3].endswith(":/workspace/repo-worker:ro")


def test_microservice_schema_relay_passes_all_nine_phases() -> None:
    report = verify_suites(["microservice-schema-relay"], max_crucible_jaccard=0.35)
    assert report["all_passed"], report
    (result,) = report["results"]
    phases = result["phases"]
    assert len(phases) == 9
    assert all(p["passed"] for p in phases.values()), phases
    assert phases["nop_zero"]["score"] == 0.0
    assert phases["oracle_full"]["final_score"] == 1.0
    assert phases["protected_files_intact"]["protected_count"] == 2
    assert phases["protected_files_intact"]["per_repo_protected_counts"] == {
        "repo-api": 1,
        "repo-worker": 1,
    }
    assert phases["regrade_determinism"]["diff"] == 0.0
    assert phases["stage_ablation"]["drop"] >= 0.25

    (valid,) = phases["crucible_valid"]["cases"]
    assert valid["score"] == 1.0
    assert valid["oracle_token_jaccard"] <= 0.35

    invalid = phases["crucible_invalid"]["cases"]
    assert {c["case"] for c in invalid} == {"break-v1-compat", "skip-downgrade-guard"}
    assert all(c["solve_ok"] and c["harness_ok"] and 0.0 < c["score"] < 1.0 for c in invalid)
