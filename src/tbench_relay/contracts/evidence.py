"""Strict evidence extraction from RelayBench evaluation runs and Redbox pin reports."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection
from fractions import Fraction
from pathlib import Path
from typing import Any

from .model import PREV_STAGE_FACTS, ContractError, ContractSpec

_MILLICENTS_PER_USD = 100_000
_MS_PER_SEC = 1000
_BPS_PER_UNIT = 10_000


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


def _require_number(obj: dict[str, Any], key: str, ctx: str, *, hi: int | None = None) -> Fraction:
    val = obj.get(key)
    if type(val) not in (int, float) or (type(val) is float and not math.isfinite(val)):
        raise ContractError(f"Missing or non-numeric field `{key}` in {ctx}.")
    exact = Fraction(str(val))
    if exact < 0 or (hi is not None and exact > hi):
        raise ContractError(f"Field `{key}` out of valid range in {ctx}: {val}.")
    return exact


def _score_bps(leg: dict[str, Any], ctx: str) -> int:
    return math.floor(_require_number(leg, "score", ctx, hi=1) * _BPS_PER_UNIT)


def _require_test_counts(leg: dict[str, Any], ctx: str) -> tuple[int, int]:
    passed_tests = _require_int(leg, "passed_tests", ctx, lo=0)
    total_tests = _require_int(leg, "total_tests", ctx, lo=0)
    if passed_tests > total_tests:
        raise ContractError(
            f"Inconsistent test counts in {ctx}: passed_tests ({passed_tests}) > total_tests ({total_tests})."
        )
    return passed_tests, total_tests


def _require_complete_accounting(leg: dict[str, Any], ctx: str, fact: str, kind: str) -> None:
    if not _require_bool(leg, "accounting_complete", ctx):
        raise ContractError(f"Cannot check `{fact}` in {ctx}: {kind} accounting is incomplete.")


def _ceil_measurement(
    leg: dict[str, Any],
    ctx: str,
    *,
    exact_key: str,
    exact_per_unit: int,
    rounded_key: str,
    units_per_rounded: int,
) -> int:
    if exact_key in leg:
        return math.ceil(Fraction(_require_int(leg, exact_key, ctx, lo=0), exact_per_unit))
    scaled = _require_number(leg, rounded_key, ctx) * units_per_rounded
    if scaled.denominator == 1:
        raise ContractError(
            f"Cannot round `{rounded_key}` up safely in {ctx}: the reported value sits exactly on a unit "
            f"boundary, so rounding at the source may hide an overage, and `{exact_key}` is missing."
        )
    return math.ceil(scaled)


def _cost_millicents(leg: dict[str, Any], ctx: str) -> int:
    _require_complete_accounting(leg, ctx, "cost_millicents", "cost")
    return _ceil_measurement(
        leg,
        ctx,
        exact_key="cost_millicents",
        exact_per_unit=1,
        rounded_key="cost_usd",
        units_per_rounded=_MILLICENTS_PER_USD,
    )


def _elapsed_sec(leg: dict[str, Any], ctx: str) -> int:
    return _ceil_measurement(
        leg,
        ctx,
        exact_key="duration_ms",
        exact_per_unit=_MS_PER_SEC,
        rounded_key="duration_sec",
        units_per_rounded=1,
    )


def _total_tokens(leg: dict[str, Any], ctx: str) -> int:
    _require_complete_accounting(leg, ctx, "total_tokens", "token")
    return _require_int(leg, "total_tokens", ctx, lo=0)


def _stage_index(legs: list[Any], position: int, ctx: str) -> int:
    if any(isinstance(leg, dict) and "stage_index" in leg for leg in legs):
        return _require_int(legs[position], "stage_index", ctx, lo=0)
    return position


def _extract_optional_facts(
    run_report: dict[str, Any],
    legs: list[Any],
    position: int,
    ctx: str,
    referenced: Collection[str],
) -> dict[str, bool | int]:
    leg = legs[position]
    facts: dict[str, bool | int] = {}
    if "elapsed_sec" in referenced:
        facts["elapsed_sec"] = _elapsed_sec(leg, ctx)
    if "max_elapsed_sec" in referenced:
        execution = run_report.get("execution")
        if not isinstance(execution, dict):
            raise ContractError("RelayBench run report is missing `execution` object.")
        facts["max_elapsed_sec"] = math.floor(_require_number(execution, "stage_timeout_sec", "run `execution`"))
    if "handoff_bytes" in referenced:
        facts["handoff_bytes"] = _require_int(leg, "handoff_bytes", ctx, lo=0)
    if "cost_millicents" in referenced:
        facts["cost_millicents"] = _cost_millicents(leg, ctx)
    if "total_tokens" in referenced:
        facts["total_tokens"] = _total_tokens(leg, ctx)
    if "score_bps" in referenced:
        facts["score_bps"] = _score_bps(leg, ctx)
    if "stage_index" in referenced:
        facts["stage_index"] = _stage_index(legs, position, ctx)

    wanted_prev = PREV_STAGE_FACTS & set(referenced)
    if not wanted_prev:
        return facts
    names = ", ".join(f"`{name}`" for name in sorted(wanted_prev))
    if position == 0:
        raise ContractError(f"Contract references {names}, but {ctx} has no previous stage.")
    prev_leg = legs[position - 1]
    if not isinstance(prev_leg, dict):
        raise ContractError(f"Contract references {names}, but the stage before {ctx} is not an object.")
    prev_ctx = f"previous stage of {ctx}"
    if "prev_stage_index" in wanted_prev:
        facts["prev_stage_index"] = _stage_index(legs, position - 1, prev_ctx)
    if wanted_prev & {"prev_passed_tests", "prev_total_tests"}:
        facts["prev_passed_tests"], facts["prev_total_tests"] = _require_test_counts(prev_leg, prev_ctx)
    if "prev_handoff_doc_score" in wanted_prev:
        facts["prev_handoff_doc_score"] = _require_int(prev_leg, "handoff_doc_score", prev_ctx, lo=0, hi=100)
    if "prev_score_bps" in wanted_prev:
        facts["prev_score_bps"] = _score_bps(prev_leg, prev_ctx)
    return facts


def extract_run_facts(
    run_report: dict[str, Any],
    *,
    suite: str,
    trial: int,
    stage: str,
    referenced: Collection[str] = (),
) -> dict[str, bool | int]:
    """Extract contract facts for one leg; budget, ordering and previous-stage facts only when `referenced`."""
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
    matched_legs = [i for i, lg in enumerate(legs) if isinstance(lg, dict) and lg.get("stage_id") == stage]
    if len(matched_legs) != 1:
        raise ContractError(
            f"Expected exactly 1 leg matching stage `{stage}` in suite `{suite}` trial {trial}, found {len(matched_legs)}."
        )
    position = matched_legs[0]
    leg = legs[position]
    ctx = f"leg `{suite}[trial={trial}, stage={stage}]`"

    status = leg.get("status")
    if not isinstance(status, str) or not status:
        raise ContractError(f"Missing or invalid string field `status` in {ctx}.")
    stage_ok = _require_bool(leg, "stage_ok", ctx)
    grader_ok = _require_bool(leg, "grader_ok", ctx)
    protected_files_intact = _require_bool(leg, "protected_files_intact", ctx)
    passed_tests, total_tests = _require_test_counts(leg, ctx)
    handoff_doc_score = _require_int(leg, "handoff_doc_score", ctx, lo=0, hi=100)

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
        **_extract_optional_facts(run_report, legs, position, ctx, referenced),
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
    facts = extract_run_facts(run_data, suite=suite, trial=trial, stage=stage, referenced=spec.referenced_facts())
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
