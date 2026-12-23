"""Strict evidence extraction from RelayBench evaluation runs and Redbox pin reports."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .model import ContractError, ContractSpec


def _load_json_with_hash(path: Path, label: str) -> tuple[dict[str, Any], str]:
    if not path.is_file():
        raise ContractError(f"{label} file not found: {path}")
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractError(f"Invalid JSON in {label} file `{path}`: {exc}") from exc
    if not isinstance(data, dict):
        raise ContractError(f"{label} JSON root must be an object: {path}")
    return data, digest


def _require_bool(obj: dict[str, Any], key: str, ctx: str) -> bool:
    if key not in obj or type(obj[key]) is not bool:
        raise ContractError(f"Missing or non-boolean field `{key}` in {ctx}.")
    return bool(obj[key])


def _require_int(obj: dict[str, Any], key: str, ctx: str, *, lo: int = 0, hi: int | None = None) -> int:
    if key not in obj or type(obj[key]) is not int:
        raise ContractError(f"Missing or non-integer field `{key}` in {ctx}.")
    val = int(obj[key])
    if val < lo or (hi is not None and val > hi):
        raise ContractError(f"Field `{key}` out of valid range in {ctx}: {val}.")
    return val


def extract_run_facts(
    run_report: dict[str, Any],
    *,
    suite: str,
    trial: int,
    stage: str,
) -> dict[str, bool | int]:
    tasks = run_report.get("tasks")
    if not isinstance(tasks, list):
        raise ContractError("RelayBench run report is missing `tasks` list.")

    matched_tasks = [t for t in tasks if isinstance(t, dict) and t.get("slug") == suite]
    if len(matched_tasks) != 1:
        raise ContractError(
            f"Expected exactly 1 task matching suite `{suite}`, found {len(matched_tasks)}."
        )
    task = matched_tasks[0]

    trials = task.get("trials")
    if not isinstance(trials, list):
        raise ContractError(f"Task `{suite}` is missing `trials` list.")
    matched_trials = [
        tr for tr in trials if isinstance(tr, dict) and type(tr.get("trial_index")) is int and tr["trial_index"] == trial
    ]
    if len(matched_trials) != 1:
        raise ContractError(
            f"Expected exactly 1 trial matching trial_index={trial} in suite `{suite}`, found {len(matched_trials)}."
        )
    trial_obj = matched_trials[0]

    legs = trial_obj.get("legs")
    if not isinstance(legs, list):
        raise ContractError(f"Trial {trial} in suite `{suite}` is missing `legs` list.")
    matched_legs = [lg for lg in legs if isinstance(lg, dict) and lg.get("stage_id") == stage]
    if len(matched_legs) != 1:
        raise ContractError(
            f"Expected exactly 1 leg matching stage `{stage}` in suite `{suite}` trial {trial}, found {len(matched_legs)}."
        )
    leg = matched_legs[0]
    ctx = f"leg `{suite}[trial={trial}, stage={stage}]`"

    status = leg.get("status")
    if not isinstance(status, str) or not status:
        raise ContractError(f"Missing or invalid string field `status` in {ctx}.")
    stage_ok = _require_bool(leg, "stage_ok", ctx)
    grader_ok = _require_bool(leg, "grader_ok", ctx)
    protected_files_intact = _require_bool(leg, "protected_files_intact", ctx)
    passed_tests = _require_int(leg, "passed_tests", ctx, lo=0)
    total_tests = _require_int(leg, "total_tests", ctx, lo=0)
    handoff_doc_score = _require_int(leg, "handoff_doc_score", ctx, lo=0, hi=100)

    if passed_tests > total_tests:
        raise ContractError(
            f"Inconsistent test counts in {ctx}: passed_tests ({passed_tests}) > total_tests ({total_tests})."
        )

    # Conservative pass derivation: never award pass from score == 1.0 alone or zero tests
    tests_passed = (
        status == "PASS"
        and stage_ok is True
        and grader_ok is True
        and protected_files_intact is True
        and total_tests > 0
        and passed_tests == total_tests
    )

    return {
        "tests_passed": tests_passed,
        "stage_ok": stage_ok,
        "grader_ok": grader_ok,
        "protected_files_intact": protected_files_intact,
        "passed_tests": passed_tests,
        "total_tests": total_tests,
        "handoff_doc_score": handoff_doc_score,
    }


def extract_pins_facts(pins_report: dict[str, Any]) -> dict[str, bool | int]:
    ctx = "Redbox pins report"
    status = pins_report.get("status")
    if not isinstance(status, str):
        raise ContractError(f"Missing or non-string `status` in {ctx}.")
    matched = _require_int(pins_report, "matched", ctx, lo=0)

    list_fields = ("changed", "added", "removed", "findings")
    for field in list_fields:
        if field not in pins_report or not isinstance(pins_report[field], list):
            raise ContractError(f"Missing or non-list field `{field}` in {ctx}.")

    # Require positive matched count (> 0) so an unmatched server filter cannot silently pass
    verified = (
        status == "PASS"
        and matched > 0
        and all(len(pins_report[field]) == 0 for field in list_fields)
    )
    return {
        "pins_verified": verified,
        "matched_pins": matched,
    }


def load_evidence_bundle(
    spec: ContractSpec,
    *,
    run_path: Path,
    suite: str,
    trial: int,
    stage: str,
    pins_path: Path | None = None,
) -> tuple[dict[str, bool | int], dict[str, str]]:
    run_data, run_sha = _load_json_with_hash(run_path, "RelayBench run")
    facts = extract_run_facts(run_data, suite=suite, trial=trial, stage=stage)
    digests = {"run_sha256": run_sha}

    if pins_path is not None:
        pins_data, pins_sha = _load_json_with_hash(pins_path, "Redbox pins")
        facts.update(extract_pins_facts(pins_data))
        digests["pins_sha256"] = pins_sha
    elif spec.uses_pins_facts():
        raise ContractError(
            "Contract references Redbox pin facts (`pins_verified` / `matched_pins`), so `--pins <pins.json>` is required."
        )
    else:
        facts["pins_verified"] = False
        facts["matched_pins"] = 0

    return facts, digests
