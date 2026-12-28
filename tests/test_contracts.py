"""Tests for RelayBench executable handoff contracts (`relaybench contract`)."""

from __future__ import annotations

import importlib.util
import json
import random
from itertools import product
from pathlib import Path
from typing import Any

import pytest

from tbench_relay.cli import main
from tbench_relay.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ContractError,
    ContractSpec,
    IntAtom,
    RelAtom,
    check_contract_static,
    extract_pins_facts,
    extract_run_facts,
    parse_contract,
    verify_contract_runtime,
)
from tbench_relay.eval import _leg_duration_fields, run_evaluation

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_CONTRACT = REPO_ROOT / "examples" / "worker-reviewer.relay"
BUDGET_CONTRACT = REPO_ROOT / "examples" / "budget-regression.relay"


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


def _contract(ensures: str, requires: str) -> ContractSpec:
    return parse_contract(f"handoff H from A ensures {ensures} to B requires {requires}")


@pytest.mark.parametrize(
    ("clause", "expected", "rendered"),
    [
        ("stage_index > prev_stage_index", RelAtom("stage_index", ">", "prev_stage_index", 0, 1), None),
        ("stage_index >= prev_stage_index + 1", RelAtom("stage_index", ">=", "prev_stage_index", 1, 1), None),
        ("score_bps >= prev_score_bps - 250", RelAtom("score_bps", ">=", "prev_score_bps", -250, 1), None),
        (
            "score_bps >= prev_score_bps -250",
            RelAtom("score_bps", ">=", "prev_score_bps", -250, 1),
            "score_bps >= prev_score_bps - 250",
        ),
        (
            "elapsed_sec - max_elapsed_sec <= -5",
            RelAtom("elapsed_sec", "<=", "max_elapsed_sec", -5, 1),
            "elapsed_sec <= max_elapsed_sec - 5",
        ),
        ("cost_millicents <= 2500", IntAtom("cost_millicents", "<=", 2500, 1), None),
    ],
)
def test_parse_relational_atoms(clause: str, expected: IntAtom | RelAtom, rendered: str | None) -> None:
    spec = _contract(clause, clause)
    assert spec.ensures == (expected,)
    assert expected.format_expr() == (rendered or clause)
    assert parse_contract(f"handoff H from A ensures {expected.format_expr()} to B requires {clause}").ensures == (
        expected,
    )
    assert spec.referenced_facts() == set(expected.facts)


@pytest.mark.parametrize(
    ("clause", "message"),
    [
        ("stage_index > tests_passed", "boolean fact `tests_passed` cannot be used"),
        ("stage_index > magic_index", "unknown fact `magic_index`"),
        ("stage_index > prev_stage_index +", "end of file|expected non-negative integer offset"),
        ("stage_index > prev_stage_index - -1", "expected non-negative integer offset"),
        ("stage_index - prev_stage_index", "requires comparison operator"),
        ("stage_index - tests_passed >= 1", "boolean fact `tests_passed` cannot be used"),
        ("stage_index - 1 >= 0", "expected integer fact name"),
        ("stage_index - prev_stage_index >= passed_tests", "expected integer literal"),
        ("stage_index >= and", "expected integer literal or integer fact"),
        ("tests_passed - stage_index >= 0", "keyword `to`"),
    ],
)
def test_parse_rejects_malformed_relational_atoms(clause: str, message: str) -> None:
    with pytest.raises(ContractError, match=message):
        _contract(clause, "tests_passed")


PARITY_CASES: list[tuple[str, str, bool, bool]] = [
    ("elapsed_sec <= 300", "elapsed_sec <= 600", True, True),
    ("elapsed_sec <= 600", "elapsed_sec <= 300", True, False),
    ("elapsed_sec <= max_elapsed_sec and max_elapsed_sec <= 900", "elapsed_sec <= 900", True, True),
    ("elapsed_sec <= max_elapsed_sec", "elapsed_sec <= 900", True, False),
    ("handoff_bytes <= 8192 and total_tokens < 50000", "handoff_bytes <= 16384 and total_tokens <= 49999", True, True),
    ("cost_millicents <= 100 and cost_millicents > 100", "stage_ok", False, False),
    ("stage_index > prev_stage_index", "stage_index >= prev_stage_index + 1", True, True),
    ("stage_index > prev_stage_index", "stage_index >= 1", True, True),
    ("stage_index >= prev_stage_index", "stage_index > prev_stage_index", True, False),
    ("stage_index > prev_stage_index and prev_stage_index > stage_index", "stage_ok", False, False),
    ("stage_index > prev_stage_index", "stage_index == prev_stage_index + 1", True, False),
    ("stage_index == prev_stage_index + 1", "stage_index - prev_stage_index == 1", True, True),
    ("stage_index > stage_index", "stage_ok", False, False),
    ("stage_ok", "stage_index >= stage_index", True, True),
    ("passed_tests >= prev_passed_tests", "total_tests >= prev_passed_tests", True, True),
    ("passed_tests >= prev_passed_tests", "passed_tests >= prev_total_tests", True, False),
    ("tests_passed and total_tests >= prev_total_tests", "passed_tests >= prev_passed_tests", True, True),
    ("total_tests >= prev_total_tests", "passed_tests >= prev_passed_tests", True, False),
    ("score_bps >= prev_score_bps", "score_bps >= prev_score_bps - 250", True, True),
    ("score_bps >= prev_score_bps - 250", "score_bps >= prev_score_bps", True, False),
    ("score_bps > prev_score_bps and prev_score_bps >= 10000", "stage_ok", False, False),
    ("score_bps >= prev_score_bps + 10000", "score_bps == 10000 and prev_score_bps == 0", True, True),
    (
        "handoff_doc_score >= prev_handoff_doc_score and prev_handoff_doc_score >= 80",
        "handoff_doc_score >= 80",
        True,
        True,
    ),
    ("elapsed_sec > total_tokens and total_tokens >= handoff_bytes", "elapsed_sec > handoff_bytes", True, True),
    ("elapsed_sec > total_tokens and total_tokens >= handoff_bytes", "elapsed_sec > handoff_bytes + 1", True, False),
    (
        "elapsed_sec > total_tokens and total_tokens > handoff_bytes and handoff_bytes >= elapsed_sec - 1",
        "stage_ok",
        False,
        False,
    ),
    ("matched_pins <= stage_index and stage_index < 1", "matched_pins == 0", True, True),
    ("pins_verified and matched_pins <= stage_index and stage_index < 1", "stage_ok", False, False),
]


def _assert_genuine_result(spec: ContractSpec, result: dict[str, Any]) -> None:
    requirements = {atom.format_expr(): atom for atom in spec.requires}
    for failure in result["failures"]:
        if failure["code"] != "RC1002":
            continue
        witness = failure["counterexample"]
        assert set(witness) == spec.referenced_facts()
        assert all(atom.evaluate(witness) for atom in spec.ensures)
        assert requirements[failure["requirement"]].evaluate(witness) is False


@pytest.mark.parametrize(("ensures", "requires", "satisfiable", "implies"), PARITY_CASES)
def test_static_relational_verdicts(ensures: str, requires: str, satisfiable: bool, implies: bool) -> None:
    spec = _contract(ensures, requires)
    res = check_contract_static(spec)
    assert (res["satisfiable"], res["implies"], res["ok"]) == (satisfiable, implies, implies)
    assert res["error_code"] == (None if implies else "RC1002" if satisfiable else "RC1001")
    _assert_genuine_result(spec, res)


def test_static_relational_counterexample_is_minimal() -> None:
    res = check_contract_static(_contract("score_bps >= prev_score_bps - 250", "score_bps >= prev_score_bps"))
    assert res["failures"][0]["fact"] == "score_bps"
    assert res["failures"][0]["counterexample"] == {"score_bps": 0, "prev_score_bps": 1}


def _random_atom(rng: random.Random, facts: tuple[str, ...]) -> IntAtom | RelAtom:
    op = rng.choice(("==", ">=", "<=", ">", "<"))
    if rng.random() < 0.35:
        return IntAtom(rng.choice(facts), op, rng.randint(0, 3), 1)
    lhs, rhs = rng.sample(facts, 2)
    return RelAtom(lhs, op, rhs, rng.randint(-2, 2), 1)


def _random_specs(seed: int, count: int, facts: tuple[str, ...]) -> list[ContractSpec]:
    rng = random.Random(seed)
    return [
        ContractSpec(
            name="Random",
            sender="A",
            receiver="B",
            ensures=tuple(_random_atom(rng, facts) for _ in range(rng.randint(1, 5))),
            requires=(_random_atom(rng, facts),),
        )
        for _ in range(count)
    ]


def test_static_solver_matches_exhaustive_enumeration() -> None:
    facts = ("elapsed_sec", "total_tokens", "handoff_bytes")
    assignments = [dict(zip(facts, values, strict=True)) for values in product(range(11), repeat=3)]
    seen: set[str | None] = set()
    for spec in _random_specs(12, 250, facts):
        models = [a for a in assignments if all(atom.evaluate(a) for atom in spec.ensures)]
        implied = bool(models) and all(spec.requires[0].evaluate(a) for a in models)
        res = check_contract_static(spec)
        clauses = [atom.format_expr() for atom in spec.ensures + spec.requires]
        assert (res["satisfiable"], res["implies"]) == (bool(models), implied), clauses
        _assert_genuine_result(spec, res)
        seen.add(res["error_code"])
    assert seen == {None, "RC1001", "RC1002"}


def test_z3_matches_stdlib_on_relational_contracts() -> None:
    pytest.importorskip("z3")
    facts = ("stage_index", "passed_tests", "total_tests", "prev_passed_tests", "prev_total_tests", "score_bps")
    specs = [_contract(ensures, requires) for ensures, requires, _, _ in PARITY_CASES]
    specs += _random_specs(34, 300, facts)
    for spec in specs:
        std = check_contract_static(spec, engine="stdlib")
        smt = check_contract_static(spec, engine="z3")
        clauses = [atom.format_expr() for atom in spec.ensures + spec.requires]
        for key in ("ok", "satisfiable", "implies", "error_code", "message"):
            assert std[key] == smt[key], clauses
        assert [f.get("requirement") for f in std["failures"]] == [f.get("requirement") for f in smt["failures"]]
        _assert_genuine_result(spec, std)
        _assert_genuine_result(spec, smt)


def _two_stage_run() -> dict[str, Any]:
    run = _sample_run(passed_tests=5, total_tests=5, handoff_doc_score=92)
    legs = run["tasks"][0]["trials"][0]["legs"]
    legs[0].update(
        duration_sec=299.001,
        handoff_bytes=4096,
        cost_usd=0.012341,
        accounting_complete=True,
        total_tokens=41_000,
    )
    previous = {
        "stage_id": "01-ledger-core",
        "passed_tests": 3,
        "total_tests": 4,
        "handoff_doc_score": 90,
        "score": 0.57,
    }
    legs.insert(0, previous)
    run["execution"] = {"stage_timeout_sec": 3600.0}
    return run


def _extract(run: dict[str, Any], *referenced: str, stage: str = "02-fx-settlement") -> dict[str, bool | int]:
    return extract_run_facts(run, suite="ledger-settlement-relay", trial=0, stage=stage, referenced=referenced)


def test_extract_budget_ordering_and_previous_stage_facts() -> None:
    expected = {
        "elapsed_sec": 300,
        "max_elapsed_sec": 3600,
        "handoff_bytes": 4096,
        "cost_millicents": 1235,
        "total_tokens": 41_000,
        "score_bps": 10_000,
        "stage_index": 1,
        "prev_stage_index": 0,
        "prev_passed_tests": 3,
        "prev_total_tests": 4,
        "prev_handoff_doc_score": 90,
        "prev_score_bps": 5700,
    }
    facts = _extract(_two_stage_run(), *expected)
    assert {name: facts[name] for name in expected} == expected
    assert set(expected).isdisjoint(_extract(_two_stage_run()))


@pytest.mark.parametrize(
    ("field", "value", "fact", "message"),
    [
        ("duration_sec", True, "elapsed_sec", "non-numeric field `duration_sec`"),
        ("duration_sec", float("nan"), "elapsed_sec", "non-numeric field `duration_sec`"),
        ("duration_sec", -1.0, "elapsed_sec", "out of valid range"),
        ("total_tokens", None, "total_tokens", "non-integer field `total_tokens`"),
        ("handoff_bytes", 12.0, "handoff_bytes", "non-integer field `handoff_bytes`"),
        ("cost_usd", None, "cost_millicents", "non-numeric field `cost_usd`"),
        ("accounting_complete", False, "cost_millicents", "cost accounting is incomplete"),
        ("accounting_complete", False, "total_tokens", "token accounting is incomplete"),
        ("accounting_complete", None, "total_tokens", "non-boolean field `accounting_complete`"),
        ("duration_sec", 300.0, "elapsed_sec", "unit boundary"),
        ("duration_sec", 0, "elapsed_sec", "unit boundary"),
        ("cost_usd", 0.01, "cost_millicents", "unit boundary"),
        ("cost_usd", 0.0, "cost_millicents", "unit boundary"),
        ("duration_ms", 299_001.5, "elapsed_sec", "non-integer field `duration_ms`"),
        ("duration_ms", -1, "elapsed_sec", "out of valid range"),
        ("cost_millicents", True, "cost_millicents", "non-integer field `cost_millicents`"),
        ("score", 1.5, "score_bps", "out of valid range"),
    ],
)
def test_extract_rejects_invalid_budget_evidence_only_when_referenced(
    field: str, value: Any, fact: str, message: str
) -> None:
    run = _two_stage_run()
    run["tasks"][0]["trials"][0]["legs"][1][field] = value
    with pytest.raises(ContractError, match=message):
        _extract(run, fact)
    assert _extract(run)["tests_passed"] is True


def _verify_leg(tmp_path: Path, run: dict[str, Any], clause: str) -> dict[str, Any]:
    run_path = tmp_path / "run.json"
    run_path.write_text(json.dumps(run), encoding="utf-8")
    return verify_contract_runtime(
        _contract(clause, clause),
        run_path=run_path,
        suite="ledger-settlement-relay",
        trial=0,
        stage="02-fx-settlement",
    )


def test_partial_token_total_cannot_pass_a_token_cap(tmp_path: Path) -> None:
    run = _two_stage_run()
    leg = run["tasks"][0]["trials"][0]["legs"][1]
    leg.update(total_tokens=200, accounting_complete=False)
    with pytest.raises(ContractError, match="token accounting is incomplete"):
        _verify_leg(tmp_path, run, "total_tokens <= 500")
    del leg["accounting_complete"]
    with pytest.raises(ContractError, match="`accounting_complete`"):
        _verify_leg(tmp_path, run, "total_tokens <= 500")
    leg["accounting_complete"] = True
    assert _verify_leg(tmp_path, run, "total_tokens <= 500")["status"] == "PASS"


def test_elapsed_rounding_cannot_pass_an_exceeded_time_cap(tmp_path: Path) -> None:
    run = _two_stage_run()
    run["execution"]["stage_timeout_sec"] = 300.0
    leg = run["tasks"][0]["trials"][0]["legs"][1]
    clause = "elapsed_sec <= max_elapsed_sec"

    leg.update(_leg_duration_fields(300.0004))
    assert (leg["duration_sec"], leg["duration_ms"]) == (300.0, 300_001)
    over = _verify_leg(tmp_path, run, clause)
    assert over["status"] == "FAIL"
    assert over["runtime"]["facts"] == {"elapsed_sec": 301, "max_elapsed_sec": 300}

    leg.update(_leg_duration_fields(300.0))
    assert (leg["duration_sec"], leg["duration_ms"]) == (300.0, 300_000)
    assert _verify_leg(tmp_path, run, clause)["status"] == "PASS"

    del leg["duration_ms"]
    with pytest.raises(ContractError, match="unit boundary"):
        _verify_leg(tmp_path, run, clause)


@pytest.mark.parametrize(
    ("elapsed", "duration_ms", "elapsed_sec"),
    [(0.0, 0, 0), (0.0000001, 1, 1), (299.9996, 300_000, 300), (300.00000000000006, 300_001, 301)],
)
def test_leg_duration_is_rounded_up_from_the_exact_measurement(
    elapsed: float, duration_ms: int, elapsed_sec: int
) -> None:
    run = _two_stage_run()
    leg = run["tasks"][0]["trials"][0]["legs"][1]
    leg.update(_leg_duration_fields(elapsed))
    assert leg["duration_ms"] == duration_ms
    assert _extract(run, "elapsed_sec")["elapsed_sec"] == elapsed_sec


def test_exact_cost_and_duration_fields_take_precedence_over_rounded_ones() -> None:
    run = _two_stage_run()
    run["tasks"][0]["trials"][0]["legs"][1].update(
        duration_sec=300.0, duration_ms=300_001, cost_usd=0.01, cost_millicents=1001
    )
    facts = _extract(run, "elapsed_sec", "cost_millicents")
    assert (facts["elapsed_sec"], facts["cost_millicents"]) == (301, 1001)


def test_extract_previous_stage_requires_valid_predecessor() -> None:
    first = _sample_run()
    with pytest.raises(ContractError, match="no previous stage"):
        _extract(first, "prev_passed_tests")
    assert _extract(first, "stage_index")["stage_index"] == 0

    inconsistent = _two_stage_run()
    inconsistent["tasks"][0]["trials"][0]["legs"][0]["passed_tests"] = 9
    with pytest.raises(ContractError, match="Inconsistent test counts in previous stage"):
        _extract(inconsistent, "prev_passed_tests")

    with pytest.raises(ContractError, match="missing `execution`"):
        _extract(first, "max_elapsed_sec")


def test_explicit_stage_indexes_override_leg_position() -> None:
    run = _two_stage_run()
    legs = run["tasks"][0]["trials"][0]["legs"]
    legs[0]["stage_index"], legs[1]["stage_index"] = 4, 2
    facts = _extract(run, "stage_index", "prev_stage_index")
    assert (facts["stage_index"], facts["prev_stage_index"]) == (2, 4)
    del legs[1]["stage_index"]
    with pytest.raises(ContractError, match="stage_index"):
        _extract(run, "stage_index")


def test_budget_example_verifies_and_reports_regressions(tmp_path: Path) -> None:
    spec = parse_contract(BUDGET_CONTRACT.read_text(encoding="utf-8"))
    run_path = tmp_path / "run.json"
    selection = {"suite": "ledger-settlement-relay", "trial": 0, "stage": "02-fx-settlement"}
    run = _two_stage_run()
    run_path.write_text(json.dumps(run), encoding="utf-8")
    assert verify_contract_runtime(spec, run_path=run_path, **selection)["status"] == "PASS"

    leg = run["tasks"][0]["trials"][0]["legs"][1]
    leg.update(passed_tests=2, score=0.4, status="CANDIDATE_FAILURE")
    run_path.write_text(json.dumps(run), encoding="utf-8")
    failed = verify_contract_runtime(spec, run_path=run_path, **selection)
    assert failed["static"]["ok"] is True
    assert failed["status"] == "FAIL"
    by_clause = {f["clause"]: f for f in failed["runtime"]["producer_failures"]}
    assert set(by_clause) == {"passed_tests >= prev_passed_tests", "score_bps >= prev_score_bps"}
    regression = by_clause["passed_tests >= prev_passed_tests"]
    assert regression["observed"] == 2
    assert regression["observed_facts"] == {"passed_tests": 2, "prev_passed_tests": 3}
    assert "passed_tests=2, prev_passed_tests=3" in regression["message"]


def test_eval_report_supplies_budget_and_ordering_facts() -> None:
    report = run_evaluation(suite_selectors=["ledger-settlement-relay"], driver="oracle", trials=1)
    facts = _extract(
        report,
        "elapsed_sec",
        "max_elapsed_sec",
        "handoff_bytes",
        "cost_millicents",
        "score_bps",
        "stage_index",
        "prev_stage_index",
        "prev_passed_tests",
        "prev_score_bps",
    )
    assert facts["elapsed_sec"] <= facts["max_elapsed_sec"]
    for leg in report["tasks"][0]["trials"][0]["legs"]:
        assert type(leg["duration_ms"]) is int
        assert leg["duration_ms"] - round(leg["duration_sec"] * 1000) in (0, 1)
        assert leg["cost_millicents"] == 0
    assert facts["handoff_bytes"] > 0
    assert facts["cost_millicents"] == 0
    assert (facts["prev_stage_index"], facts["stage_index"]) == (0, 1)
    assert facts["score_bps"] == facts["prev_score_bps"] == 10_000
    assert facts["passed_tests"] >= facts["prev_passed_tests"]
