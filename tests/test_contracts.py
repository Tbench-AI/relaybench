"""Tests for RelayBench executable handoff contracts (`relaybench contract`)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from tbench_relay.cli import main
from tbench_relay.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ContractError,
    check_contract_static,
    extract_pins_facts,
    extract_run_facts,
    parse_contract,
    verify_contract_runtime,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_CONTRACT = REPO_ROOT / "examples" / "worker-reviewer.relay"


def _sample_run(
    *,
    status: str = "PASS",
    stage_ok: bool = True,
    grader_ok: bool = True,
    protected_files_intact: bool = True,
    passed_tests: int = 3,
    total_tests: int = 3,
    handoff_doc_score: int = 92,
    score: float = 1.0,
) -> dict[str, Any]:
    return {
        "tasks": [
            {
                "slug": "ledger-settlement-relay",
                "trials": [
                    {
                        "trial_index": 0,
                        "legs": [
                            {
                                "stage_id": "02-fx-settlement",
                                "role": "worker",
                                "status": status,
                                "stage_ok": stage_ok,
                                "grader_ok": grader_ok,
                                "protected_files_intact": protected_files_intact,
                                "score": score,
                                "passed_tests": passed_tests,
                                "total_tests": total_tests,
                                "handoff_doc_score": handoff_doc_score,
                            }
                        ],
                    }
                ],
            }
        ]
    }


def _sample_pins(
    *,
    status: str = "PASS",
    matched: int = 2,
    changed: list[Any] | None = None,
    added: list[Any] | None = None,
    removed: list[Any] | None = None,
    findings: list[Any] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "matched": matched,
        "changed": [] if changed is None else changed,
        "added": [] if added is None else added,
        "removed": [] if removed is None else removed,
        "findings": [] if findings is None else findings,
    }


def test_parse_example_contract_and_static_pass() -> None:
    text = EXAMPLE_CONTRACT.read_text(encoding="utf-8")
    spec = parse_contract(text, source=str(EXAMPLE_CONTRACT))
    assert spec.name == "SettlementReview"
    assert spec.sender == "Worker"
    assert spec.receiver == "Reviewer"
    res = check_contract_static(spec)
    assert res["ok"] is True
    assert res["satisfiable"] is True
    assert res["implies"] is True


def test_parse_rejects_unknown_fact_and_wrong_types() -> None:
    with pytest.raises(ContractError, match="unknown fact"):
        parse_contract("handoff H from A ensures magic_flag to B requires magic_flag")
    with pytest.raises(ContractError, match="boolean fact"):
        parse_contract("handoff H from A ensures tests_passed >= 1 to B requires tests_passed")
    with pytest.raises(ContractError, match="requires comparison operator"):
        parse_contract("handoff H from A ensures total_tests to B requires total_tests >= 1")
    with pytest.raises(ContractError, match="negative integer"):
        parse_contract("handoff H from A ensures total_tests >= -1 to B requires total_tests >= 0")
    with pytest.raises(ContractError, match="trailing token"):
        parse_contract("handoff H from A ensures tests_passed to B requires tests_passed extra")


def test_static_detects_missing_boolean_and_weak_int_guarantee() -> None:
    spec = parse_contract(
        """
        handoff ScoreGap
        from Worker
        ensures tests_passed and handoff_doc_score >= 70
        to Reviewer
        requires tests_passed and pins_verified and handoff_doc_score >= 85
        """
    )
    res = check_contract_static(spec)
    assert res["ok"] is False
    assert res["satisfiable"] is True
    assert res["implies"] is False
    assert len(res["failures"]) == 2
    by_fact = {f["fact"]: f for f in res["failures"]}
    assert by_fact["pins_verified"]["counterexample"]["pins_verified"] is False
    assert by_fact["handoff_doc_score"]["counterexample"]["handoff_doc_score"] == 70


def test_static_rejects_contradictory_ensures() -> None:
    spec = parse_contract(
        """
        handoff Impossible
        from Worker
        ensures total_tests >= 5 and total_tests <= 2
        to Reviewer
        requires pins_verified
        """
    )
    res = check_contract_static(spec)
    assert res["ok"] is False
    assert res["satisfiable"] is False
    assert res["error_code"] == "RC1001"


def test_static_domain_implications_sound() -> None:
    # tests_passed implies stage_ok, grader_ok, protected_files_intact, total_tests >= 1, passed_tests >= 1
    spec = parse_contract(
        """
        handoff DomainImplied
        from Worker
        ensures tests_passed and pins_verified
        to Reviewer
        requires stage_ok and grader_ok and protected_files_intact and total_tests >= 1 and passed_tests >= 1 and matched_pins >= 1
        """
    )
    res = check_contract_static(spec)
    assert res["ok"] is True

    # Contradiction via domain implication: tests_passed with total_tests == 0 is UNSAT
    bad = parse_contract(
        """
        handoff ZeroTestsPass
        from Worker
        ensures tests_passed and total_tests == 0
        to Reviewer
        requires tests_passed
        """
    )
    bad_res = check_contract_static(bad)
    assert bad_res["ok"] is False
    assert bad_res["satisfiable"] is False

    # Equality negation check: total_tests >= 2 does NOT imply total_tests == 2
    eq_fail = parse_contract(
        """
        handoff EqGap
        from Worker
        ensures total_tests >= 2
        to Reviewer
        requires total_tests == 2
        """
    )
    eq_res = check_contract_static(eq_fail)
    assert eq_res["ok"] is False
    assert eq_res["failures"][0]["counterexample"]["total_tests"] == 3

    # Unbounded integer counts: stage_ok must NOT imply total_tests <= 10**18
    big_cap = parse_contract(
        "handoff BigCap from A ensures stage_ok to B requires total_tests <= 1000000000000000000"
    )
    big_cap_res = check_contract_static(big_cap)
    assert big_cap_res["ok"] is False
    assert big_cap_res["satisfiable"] is True
    assert big_cap_res["failures"][0]["counterexample"]["total_tests"] == 10**18 + 1

    # Very large lower bounds remain satisfiable (no artificial finite cap)
    huge_lb = parse_contract(
        "handoff HugeLB from A ensures total_tests >= 100000000000000000000 to B requires total_tests >= 100000000000000000000"
    )
    huge_lb_res = check_contract_static(huge_lb)
    assert huge_lb_res["ok"] is True
    assert huge_lb_res["satisfiable"] is True


def test_extract_run_facts_conservative_and_strict() -> None:
    # Zero tests must NEVER yield tests_passed=True even if status == PASS and score == 1.0
    zero_facts = extract_run_facts(
        _sample_run(passed_tests=0, total_tests=0, score=1.0),
        suite="ledger-settlement-relay",
        trial=0,
        stage="02-fx-settlement",
    )
    assert zero_facts["tests_passed"] is False

    # Protected file violation yields tests_passed=False
    prot_facts = extract_run_facts(
        _sample_run(protected_files_intact=False),
        suite="ledger-settlement-relay",
        trial=0,
        stage="02-fx-settlement",
    )
    assert prot_facts["tests_passed"] is False

    # Rejects bool masquerading as int (isinstance(True, int) pitfall)
    bad_run = _sample_run()
    bad_run["tasks"][0]["trials"][0]["legs"][0]["total_tests"] = True
    with pytest.raises(ContractError, match="non-integer"):
        extract_run_facts(bad_run, suite="ledger-settlement-relay", trial=0, stage="02-fx-settlement")

    # Rejects passed_tests > total_tests
    inconsistent = _sample_run(passed_tests=4, total_tests=3)
    with pytest.raises(ContractError, match="Inconsistent test counts"):
        extract_run_facts(inconsistent, suite="ledger-settlement-relay", trial=0, stage="02-fx-settlement")

    # Rejects duplicate stage selection
    dup_run = _sample_run()
    dup_run["tasks"][0]["trials"][0]["legs"].append(dict(dup_run["tasks"][0]["trials"][0]["legs"][0]))
    with pytest.raises(ContractError, match="Expected exactly 1 leg"):
        extract_run_facts(dup_run, suite="ledger-settlement-relay", trial=0, stage="02-fx-settlement")


def test_extract_pins_closes_empty_pass_loophole() -> None:
    clean = extract_pins_facts(_sample_pins(status="PASS", matched=2))
    assert clean == {"pins_verified": True, "matched_pins": 2}

    # Unmatched server filter returns status=PASS, matched=0 -> MUST fail pins_verified
    empty_pass = extract_pins_facts(_sample_pins(status="PASS", matched=0))
    assert empty_pass == {"pins_verified": False, "matched_pins": 0}

    # Any changed/added/removed/findings entry fails pins_verified
    drifted = extract_pins_facts(_sample_pins(status="PASS", matched=2, changed=["docs:lookup"]))
    assert drifted["pins_verified"] is False


def test_runtime_verify_pass_and_failures(tmp_path: Path) -> None:
    run_path = tmp_path / "run.json"
    pins_path = tmp_path / "pins.json"
    run_path.write_text(json.dumps(_sample_run()), encoding="utf-8")
    pins_path.write_text(json.dumps(_sample_pins()), encoding="utf-8")

    spec = parse_contract(EXAMPLE_CONTRACT.read_text(encoding="utf-8"))
    ok = verify_contract_runtime(
        spec,
        run_path=run_path,
        suite="ledger-settlement-relay",
        trial=0,
        stage="02-fx-settlement",
        pins_path=pins_path,
    )
    assert ok["schema"] == CONTRACT_SCHEMA_VERSION
    assert ok["status"] == "PASS"
    assert ok["passed"] is True
    assert len(ok["evidence"]["run_sha256"]) == 64
    assert len(ok["evidence"]["pins_sha256"]) == 64

    # Missing --pins when contract uses pins_verified must fail with ContractError
    with pytest.raises(ContractError, match="--pins"):
        verify_contract_runtime(
            spec,
            run_path=run_path,
            suite="ledger-settlement-relay",
            trial=0,
            stage="02-fx-settlement",
            pins_path=None,
        )

    # Runtime breach: green handoff doc (score=92), failing tests (1/3)
    run_path.write_text(
        json.dumps(_sample_run(status="CANDIDATE_FAILURE", passed_tests=1, total_tests=3, score=0.33)),
        encoding="utf-8",
    )
    fail = verify_contract_runtime(
        spec,
        run_path=run_path,
        suite="ledger-settlement-relay",
        trial=0,
        stage="02-fx-settlement",
        pins_path=pins_path,
    )
    assert fail["status"] == "FAIL"
    assert fail["runtime"]["ensures"] is False
    assert fail["runtime"]["requires"] is False
    assert any(f["fact"] == "tests_passed" for f in fail["runtime"]["producer_failures"])
    assert any(f["fact"] == "tests_passed" for f in fail["runtime"]["consumer_failures"])


def test_cli_contract_check_and_verify(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out_check = tmp_path / "check.json"
    rc = main(["contract", "check", str(EXAMPLE_CONTRACT), "--format", "json", "--out", str(out_check)])
    assert rc == 0
    check_data = json.loads(out_check.read_text(encoding="utf-8"))
    assert check_data["status"] == "PASS"

    bad_contract = tmp_path / "bad.relay"
    bad_contract.write_text(
        "handoff Bad from Worker ensures handoff_doc_score >= 60 to Reviewer requires handoff_doc_score >= 90\n",
        encoding="utf-8",
    )
    rc_bad = main(["contract", "check", str(bad_contract)])
    assert rc_bad == 1
    assert "RC1002" in capsys.readouterr().out

    run_path = tmp_path / "run.json"
    pins_path = tmp_path / "pins.json"
    out_verify = tmp_path / "verify.json"
    run_path.write_text(json.dumps(_sample_run()), encoding="utf-8")
    pins_path.write_text(json.dumps(_sample_pins()), encoding="utf-8")
    rc_ver = main(
        [
            "contract",
            "verify",
            str(EXAMPLE_CONTRACT),
            "--run",
            str(run_path),
            "--suite",
            "ledger-settlement-relay",
            "--trial",
            "0",
            "--stage",
            "02-fx-settlement",
            "--pins",
            str(pins_path),
            "--format",
            "json",
            "--out",
            str(out_verify),
        ]
    )
    assert rc_ver == 0
    ver_data = json.loads(out_verify.read_text(encoding="utf-8"))
    assert ver_data["status"] == "PASS"


def test_z3_backend_behavior() -> None:
    spec = parse_contract(EXAMPLE_CONTRACT.read_text(encoding="utf-8"))
    if importlib.util.find_spec("z3") is None:
        with pytest.raises(ContractError, match="z3-solver"):
            check_contract_static(spec, engine="z3")
    else:
        for text in [
            EXAMPLE_CONTRACT.read_text(encoding="utf-8"),
            "handoff Bad from A ensures handoff_doc_score >= 70 to B requires handoff_doc_score >= 85",
            "handoff Unsat from A ensures total_tests >= 5 and total_tests <= 2 to B requires pins_verified",
            "handoff Dom from A ensures tests_passed to B requires stage_ok and total_tests >= 1 and passed_tests >= 1",
            "handoff BigCap from A ensures stage_ok to B requires total_tests <= 1000000000000000000",
            "handoff HugeLB from A ensures total_tests >= 100000000000000000000 to B requires total_tests >= 100000000000000000000",
            "handoff HugePassed from A ensures tests_passed and passed_tests >= 10000000000000000000 to B requires total_tests >= 10000000000000000000",
        ]:
            s = parse_contract(text)
            r_std = check_contract_static(s, engine="stdlib")
            r_z3 = check_contract_static(s, engine="z3")
            assert r_std["ok"] == r_z3["ok"]
            assert r_std["satisfiable"] == r_z3["satisfiable"]
            assert r_std["implies"] == r_z3["implies"]
