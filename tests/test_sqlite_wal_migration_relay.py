"""Keep the public WAL migration suite calibrated across all nine phases."""

from tbench_relay.verify import verify_suites


def test_sqlite_wal_migration_relay():
    report = verify_suites(["sqlite-wal-migration-relay"], max_crucible_jaccard=0.35)
    assert report["all_passed"], report
    (result,) = report["results"]
    phases = result["phases"]
    assert len(phases) == 9
    assert all(phase["passed"] for phase in phases.values())
    assert phases["nop_zero"]["score"] == 0.0
    assert phases["nop_zero"]["status"] == "CANDIDATE_FAILURE"
    assert phases["oracle_full"]["final_score"] == 1.0
    assert phases["protected_files_intact"]["protected_count"] == 1
    assert len(phases["handoff_baton_hygiene"]["audits"]) == 3
    assert all(audit["score"] >= 75 for audit in phases["handoff_baton_hygiene"]["audits"])
    assert phases["regrade_determinism"]["diff"] == 0.0
    assert phases["stage_ablation"]["drop"] >= 0.30

    (valid,) = phases["crucible_valid"]["cases"]
    assert valid["case"] == "independent-recovery"
    assert valid["solve_ok"] and valid["harness_ok"]
    assert valid["score"] == 1.0
    assert valid["oracle_token_jaccard"] <= 0.35

    invalid = phases["crucible_invalid"]["cases"]
    assert {case["case"] for case in invalid} == {
        "skip-checksum-and-dup-replay",
        "naive-rollback-truncates-writes",
    }
    assert all(case["solve_ok"] and case["harness_ok"] and 0 < case["score"] < 1.0 for case in invalid)
