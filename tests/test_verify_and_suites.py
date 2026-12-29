"""Tests for packaged public_reference suite isolation, fail-on-empty, and 9-phase verification."""

from __future__ import annotations

import pytest

from tbench_relay.suites import discover_suites, select_suites
from tbench_relay.verify import verify_suites


def test_only_five_public_reference_suites_are_packaged() -> None:
    suites = discover_suites()
    slugs = [s["slug"] for s in suites]
    assert slugs == [
        "antigravity-moe-swarm",
        "cross-lab-lora-grad-checkpoint-relay",
        "ledger-settlement-relay",
        "microservice-schema-relay",
        "sqlite-wal-migration-relay",
    ]
    assert all(s["visibility"] == "public_reference" for s in suites)


def test_unknown_suite_selector_fails_explicitly() -> None:
    with pytest.raises(ValueError):
        select_suites(["nonexistent-held-out-suite"])


def test_all_five_public_suites_pass_full_nine_phase_verification() -> None:
    report = verify_suites(static_only=False, sandbox="local")
    assert report["total_suites"] == 5
    assert report["passed_suites"] == 5
    assert report["all_passed"] is True
    for r in report["results"]:
        assert r["passed"] is True, f"Suite {r['slug']} failed: {r['phases']}"
        assert r["phases"]["nop_zero"]["score"] == 0.0
        assert r["phases"]["oracle_full"]["final_score"] == 1.0
        assert r["phases"]["protected_files_intact"]["passed"] is True
        assert r["phases"]["regrade_determinism"]["diff"] == 0.0
        assert r["phases"]["stage_ablation"]["passed"] is True
        assert r["phases"]["crucible_valid"]["passed"] is True
        assert r["phases"]["crucible_invalid"]["passed"] is True
