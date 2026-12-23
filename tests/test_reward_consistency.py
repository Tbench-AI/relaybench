"""Regression tests for unified pass semantics, MAGRPO reward hygiene, and submission security."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from tbench_relay.magrpo import export_magrpo_jsonl
from tbench_relay.metrics import aggregate_task_trials, is_clean_pass
from tbench_relay.submissions import (
    build_submission_pack,
    render_submission_markdown,
    verify_submission_pack,
)


def test_magrpo_and_metrics_zero_infra_failed_and_tampered_trials(tmp_path: Path) -> None:
    report = {
        "run_id": "rly-consistency",
        "execution": {"driver_actual": "openrouter", "provenance": "unverified_local"},
        "tasks": [
            {
                "slug": "ledger-settlement-relay",
                "trials": [
                    {
                        "trial_index": 0,
                        "final_score": 1.0,
                        "passed": True,
                        "grader_ok": True,
                        "protected_files_intact": True,
                        "cost_usd": 0.05,
                        "duration_sec": 5.0,
                        "legs": [{"stage_id": "s1", "score": 1.0, "handoff_doc_score": 90}],
                    },
                    {
                        "trial_index": 1,
                        "final_score": 1.0,
                        "passed": False,
                        "grader_ok": False,
                        "status": "INFRASTRUCTURE_ERROR",
                        "cost_usd": 0.05,
                        "duration_sec": 5.0,
                        "legs": [{"stage_id": "s1", "score": 1.0, "handoff_doc_score": 90}],
                    },
                    {
                        "trial_index": 2,
                        "final_score": 1.0,
                        "passed": False,
                        "grader_ok": True,
                        "protected_files_intact": False,
                        "cost_usd": 0.05,
                        "duration_sec": 5.0,
                        "legs": [{"stage_id": "s1", "score": 1.0, "handoff_doc_score": 90}],
                    },
                ],
            }
        ],
    }
    trials = report["tasks"][0]["trials"]
    assert [is_clean_pass(t) for t in trials] == [True, False, False]

    agg = aggregate_task_trials(trials, k=3)
    assert agg["passes"] == 1
    assert agg["valid_trials"] == 1
    assert agg["all_trials_passed"] is False

    out = tmp_path / "rollouts.jsonl"
    export_magrpo_jsonl(report, out)
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert recs[0]["clean_pass"] is True and recs[0]["reward_scalar"] > 0.8
    assert recs[1]["trial_valid"] is False and recs[1]["reward_scalar"] == 0.0
    assert recs[1]["reward_vector"]["all_pass_binary"] == 0.0
    assert recs[2]["trial_valid"] is False and recs[2]["reward_scalar"] == 0.0


def test_submissions_reject_nonfinite_spoofed_verified_and_escape_markdown() -> None:
    pack = build_submission_pack(
        org="Evil|Org`Break",
        target="Model\nInjected",
        input_source="demo:candidate",
    )
    res = verify_submission_pack(pack)
    assert res["valid"] is True
    assert res["classification"] == "DEMO_FIXTURE"

    md = render_submission_markdown(res)
    assert "Evil\\|Org\\`Break" in md
    assert "Model Injected" in md
    assert "SHA-256 Integrity Digest" in md

    spoofed = copy.deepcopy(pack)
    spoofed["maintainer_verified"] = True
    spoofed_res = verify_submission_pack(spoofed)
    assert spoofed_res["valid"] is False
    assert spoofed_res["classification"] == "INVALID"
    assert any("maintainer_verified" in e for e in spoofed_res["errors"])

    nan_pack = copy.deepcopy(pack)
    nan_pack["raw_tasks"][0]["trials"][0]["final_score"] = float("nan")
    nan_res = verify_submission_pack(nan_pack)
    assert nan_res["valid"] is False
    assert any("finite" in e for e in nan_res["errors"])

    # Tampering a leg score inside raw_tasks MUST break both leg validation AND SHA-256 digest
    leg_tamper = copy.deepcopy(pack)
    leg_tamper["raw_tasks"][0]["trials"][0]["legs"][0]["score"] = float("nan")
    leg_res = verify_submission_pack(leg_tamper)
    assert leg_res["valid"] is False
    assert any("finite" in e for e in leg_res["errors"])

    # Contradictory status="CANDIDATE_FAILURE" or leg protected_files_intact=False MUST fail is_clean_pass
    assert is_clean_pass({"final_score": 1.0, "passed": True, "status": "CANDIDATE_FAILURE", "legs": []}) is False
    assert (
        is_clean_pass(
            {
                "final_score": 1.0,
                "passed": True,
                "status": "PASS",
                "legs": [{"stage_id": "s1", "score": 1.0, "protected_files_intact": False}],
            }
        )
        is False
    )
