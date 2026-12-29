"""Honest multi-trial RelayBench evaluation engine with strict execution provenance.

Every output bundle records:
    tasks_expected, tasks_executed, trials_expected, trials_executed, trials_completed,
    coverage, driver_actual, worker_sandbox, grader_sandbox, topology_actual, provenance,
    accounting_complete, catalog_preflight_checked, all_protected_files_intact,
    total_spend_usd, budget_exhausted, and leaderboard_eligible.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import RELAY_SPEC_VERSION, RELAY_VERIFIER_VERSION
from .handoff import audit_handoff
from .metrics import aggregate_task_trials, compute_relay_metrics, is_clean_pass, is_trial_valid
from .models import classify_specs, resolve_model, verify_leg_identity
from .providers import openai_compat
from .providers.openrouter import (
    DEFAULT_OPENROUTER_CHAT_URL,
    OpenRouterError,
    apply_file_blocks_transactional,
    is_official_openrouter_url,
    parse_file_blocks_strict,
    preflight_openrouter_models,
    run_openrouter_stage as _provider_run_openrouter_stage,
    sanitize_public_error,
)
from .suite_validation import validate_directory_tree
from .suites import discover_suites, materialize_suite, select_suites
from .verify import (
    STATUS_CANDIDATE_FAILURE,
    STATUS_INFRASTRUCTURE_ERROR,
    STATUS_INVALID_RESULT,
    STATUS_PASS,
    _coerce_text,
    _copy_inject_dir,
    _ensure_posix_readable,
    _hash_protected_files,
    _run_solve_script,
    _safe_local_env,
    _safe_read_handoff,
    grade_cumulative_workspace,
)


def _apply_file_blocks(
    response_text: str,
    workspace: Path,
    *,
    protected_globs: Sequence[str] = (),
) -> list[str]:
    """Strict transactional file-block applier retained for backward-compatible callers."""
    blocks = parse_file_blocks_strict(response_text)
    return apply_file_blocks_transactional(blocks, workspace, protected_globs=protected_globs)


def _default_openrouter_stage(
    *,
    model_id: str,
    instruction_text: str,
    workspace: Path,
    api_key: str,
    base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    timeout_sec: float = 120.0,
    protected_globs: Sequence[str] = (),
    catalog_entry: Mapping[str, Any] | None = None,
    remaining_budget_usd: float | None = None,
) -> dict[str, Any]:
    return _provider_run_openrouter_stage(
        model_id=model_id,
        instruction_text=instruction_text,
        workspace=workspace,
        api_key=api_key,
        base_url=base_url,
        timeout_sec=timeout_sec,
        protected_globs=protected_globs,
        catalog_entry=catalog_entry,
        remaining_budget_usd=remaining_budget_usd,
    )


# Exposed module symbol so tests can monkeypatch `_run_openrouter_stage` cleanly.
_run_openrouter_stage = _default_openrouter_stage


def _run_cli_stage(
    *,
    cli_template: str,
    model_id: str,
    instruction_path: Path,
    workspace: Path,
    timeout_sec: float = 300.0,
) -> tuple[bool, str]:
    """Invoke a user-supplied CLI command template in a scrubbed stage environment."""
    rendered = cli_template.format(
        model=model_id,
        workspace=str(workspace),
        instruction=str(instruction_path),
    )
    args = shlex.split(rendered, posix=(os.name != "nt"))
    try:
        proc = subprocess.run(
            args,
            cwd=str(workspace),
            env=_safe_local_env(),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"CLI_TIMEOUT after {timeout_sec}s"
    except OSError as exc:
        return False, sanitize_public_error(f"CLI_OS_ERROR: {exc}")
    out = (_coerce_text(proc.stdout) + "\n" + _coerce_text(proc.stderr)).strip()
    return proc.returncode == 0, sanitize_public_error(out)


def _verify_git_worktree_support(workspace: Path) -> None:
    """Fail explicitly when isolated swarm git-worktree execution is requested but unavailable."""
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError(
            "Swarm worktree isolation requested (`--topology swarm_worktree`), but `git` is not on PATH. "
            "Refusing to fall back silently to a shared workspace."
        )
    proc = subprocess.run([git_bin, "--version"], cwd=str(workspace), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError("`git --version` failed; refusing to silently degrade swarm isolation.")


def _known_millicents(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _leg_duration_fields(elapsed_sec: float) -> dict[str, Any]:
    return {
        "duration_sec": round(elapsed_sec, 3),
        "duration_ms": math.ceil(Fraction(elapsed_sec) * 1000),
    }


def _normalize_openrouter_return(raw: Any) -> dict[str, Any]:
    """Accept either the structured provider dict or a legacy 3-tuple from mocked tests."""
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, tuple) and len(raw) == 3:
        ret_model, cost, preview = raw
        return {
            "returned_model": ret_model,
            "cost_usd": float(cost) if cost is not None else None,
            "cost_source": "mock_override",
            "accounting_complete": False,  # legacy 3-tuple lacks token counts
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "cached_tokens": None,
            "reasoning_tokens": None,
            "preview": sanitize_public_error(str(preview or "")[:200]),
            "attempts": 1,
            "finish_reason": "stop",
            "written_files": [],
        }
    raise OpenRouterError("Unexpected return value from OpenRouter stage runner.", error_code="MALFORMED_RESPONSE")


def run_evaluation(
    *,
    suite_selectors: Sequence[str] = (),
    extra_dir: Path | None = None,
    driver: str = "oracle",
    chain: Sequence[str] = (),
    trials: int = 1,
    sandbox: str = "local",
    topology: str = "sequential",
    cli_template: str | None = None,
    api_base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    base_url: str | None = None,
    api_key: str | None = None,
    max_budget_usd: float | None = None,
    skip_preflight: bool = False,
    stage_timeout_sec: float = 300.0,
) -> dict[str, Any]:
    """Run multi-trial evaluation with strict execution provenance, protected locks, and hard budget caps."""
    if driver not in {"oracle", "nop", "openrouter", "openai-compat", "cli"}:
        raise ValueError(f"Unsupported driver: {driver!r}")
    if driver == "openai-compat":
        if not base_url:
            raise ValueError("--base-url is required for openai-compat.")
        if skip_preflight or max_budget_usd is not None or api_base_url != DEFAULT_OPENROUTER_CHAT_URL:
            raise ValueError("openai-compat requires preflight and does not support --max-budget-usd or --api-base-url.")
    elif base_url is not None:
        raise ValueError("--base-url requires --driver openai-compat.")
    if trials < 1:
        raise ValueError("trials must be >= 1.")
    if (
        isinstance(stage_timeout_sec, bool)
        or not isinstance(stage_timeout_sec, (int, float))
        or not math.isfinite(stage_timeout_sec)
        or float(stage_timeout_sec) <= 0.0
    ):
        raise ValueError(f"stage_timeout_sec must be a finite positive number, got {stage_timeout_sec!r}.")
    eff_stage_timeout = float(stage_timeout_sec)
    if max_budget_usd is not None:
        if (
            isinstance(max_budget_usd, bool)
            or not isinstance(max_budget_usd, (int, float))
            or not math.isfinite(max_budget_usd)
            or max_budget_usd <= 0
        ):
            raise ValueError(f"max_budget_usd must be a finite positive number, got {max_budget_usd!r}.")
    if driver == "openrouter" and not (api_key or os.environ.get("OPENROUTER_API_KEY")):
        raise ValueError("OPENROUTER_API_KEY (or --api-key) is required for `--driver openrouter`.")
    if driver == "cli" and not cli_template:
        raise ValueError("--cli-template is required for `--driver cli`.")
    if topology == "swarm_worktree":
        raise NotImplementedError(
            "Isolated git-worktree swarm fan-out execution is not enabled in the single-process CLI driver yet; "
            "use `--topology sequential` so reported topology matches observed execution."
        )

    canonical_public = discover_suites(extra_dir=None)
    selected = select_suites(suite_selectors, extra_dir=extra_dir)
    tasks_expected = len(canonical_public)
    trials_expected = tasks_expected * max(trials, 3)

    resolved_api_key = api_key or os.environ.get("OPENROUTER_API_KEY") or ""

    suite_model_plans: list[tuple[dict[str, Any], list[str], list[Any]]] = []
    unique_models: list[str] = []
    for meta in selected:
        stage_models = list(chain) if chain else list(meta["default_chain"])
        if not stage_models:
            raise ValueError(f"Suite `{meta['slug']}` has no default_chain and no --chain was supplied.")
        if len(stage_models) < len(meta["stages"]):
            stage_models.extend([stage_models[-1]] * (len(meta["stages"]) - len(stage_models)))
        stage_models = stage_models[: len(meta["stages"])]
        if driver == "openai-compat":
            resolved_specs = [openai_compat.local_spec(m) for m in stage_models]
        else:
            resolved_specs = [resolve_model(m, allow_unregistered_provider_slug=True) for m in stage_models]
        suite_model_plans.append((meta, stage_models, resolved_specs))
        for sp in resolved_specs:
            if sp.model_id not in unique_models:
                unique_models.append(sp.model_id)

    catalog_preflight: dict[str, dict[str, Any]] = {}
    preflight_checked = False
    if driver == "openai-compat":
        assert base_url
        openai_compat.preflight(base_url, unique_models, api_key)
        preflight_checked = True
    elif driver == "openrouter" and not skip_preflight and _run_openrouter_stage is _default_openrouter_stage:
        catalog_preflight = preflight_openrouter_models(
            unique_models,
            api_base_url=api_base_url,
            api_key=resolved_api_key,
        )
        preflight_checked = True

    task_results: list[dict[str, Any]] = []
    all_identities_verified = True
    all_stages_executed_ok = True
    all_protected_files_intact = True
    all_accounting_complete = True
    all_packaged_suites = all(m.get("source_kind") == "packaged" for m in selected)
    total_trials_executed = 0
    total_trials_completed = 0
    cumulative_spend_usd = 0.0
    budget_exhausted = False
    total_prompt_tokens = 0
    total_completion_tokens = 0

    for meta, stage_models, resolved_specs in suite_model_plans:
        trial_records: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix=f"relay_eval_{meta['slug']}_") as tmp_str:
            tmp_root = Path(tmp_str)
            _ensure_posix_readable(tmp_root)
            suite_dir = materialize_suite(meta, tmp_root)
            _ensure_posix_readable(suite_dir)

            for trial_idx in range(trials):
                t0 = time.monotonic()
                ws = tmp_root / f"trial_{trial_idx}"
                shutil.copytree(suite_dir / "environment" / "workspace", ws)
                _ensure_posix_readable(ws)

                if topology == "swarm_worktree":
                    _verify_git_worktree_support(ws)

                baseline_protected = _hash_protected_files(ws, meta["protected_globs"])
                leg_records: list[dict[str, Any]] = []
                trial_cost = 0.0
                trial_protected_ok = True
                trial_ws_tainted = False
                trial_completed = True
                trial_error: str | None = None
                last_grade: dict[str, Any] | None = None

                for st_idx, (st, spec) in enumerate(zip(meta["stages"], resolved_specs)):
                    if trial_ws_tainted:
                        trial_completed = False
                        break
                    if st.get("inject_dir"):
                        _copy_inject_dir(suite_dir / st["inject_dir"], ws)
                        for p_rel, p_hash in _hash_protected_files(ws, meta["protected_globs"]).items():
                            baseline_protected.setdefault(p_rel, p_hash)

                    leg_t0 = time.monotonic()
                    returned_model: str | None = None
                    leg_cost: float | None = 0.0
                    leg_cost_millicents: int | None = 0 if driver in {"oracle", "nop"} else None
                    leg_cost_source = "calibration_zero" if driver in {"oracle", "nop"} else "cli_untracked"
                    leg_accounting_ok = driver in {"oracle", "nop"}
                    prompt_toks: int | None = None
                    comp_toks: int | None = None
                    tot_toks: int | None = None
                    stage_ok = True
                    stage_error: str | None = None
                    stage_error_code: str | None = None

                    if driver == "oracle":
                        ok, out = _run_solve_script(
                            suite_dir / st["solution"], ws, suite_root=suite_dir, sandbox=sandbox
                        )
                        if not ok:
                            stage_ok = False
                            stage_error = sanitize_public_error(out or "oracle_solve_failed")
                            stage_error_code = "SOLVE_ERROR"
                            all_stages_executed_ok = False
                            if "WORKSPACE_SAFETY_VIOLATION" in out:
                                trial_ws_tainted = True
                    elif driver == "nop":
                        pass
                    elif driver in {"openrouter", "openai-compat"}:
                        remaining = (
                            max(0.0, max_budget_usd - cumulative_spend_usd) if max_budget_usd is not None else None
                        )
                        if budget_exhausted or (remaining is not None and remaining <= 0.0):
                            budget_exhausted = True
                            trial_completed = False
                            stage_ok = False
                            stage_error = (
                                f"Budget cap exhausted (spend=${cumulative_spend_usd:.6f}, max_budget_usd=${max_budget_usd:.6f})."
                                if max_budget_usd is not None
                                else "Budget cap exhausted."
                            )
                            stage_error_code = "BUDGET_EXCEEDED"
                            all_stages_executed_ok = False
                            leg_cost = 0.0
                            leg_cost_source = "budget_halted"
                            leg_accounting_ok = False
                        else:
                            inst_txt = (suite_dir / st["instruction"]).read_text(encoding="utf-8")
                            try:
                                if driver == "openai-compat":
                                    assert base_url
                                    raw_res = openai_compat.run_stage(
                                        base_url, spec.model_id, inst_txt, ws, meta["protected_globs"], api_key
                                    )
                                elif _run_openrouter_stage is _default_openrouter_stage:
                                    raw_res = _run_openrouter_stage(
                                        model_id=spec.model_id,
                                        instruction_text=inst_txt,
                                        workspace=ws,
                                        api_key=resolved_api_key,
                                        base_url=api_base_url,
                                        protected_globs=meta["protected_globs"],
                                        catalog_entry=catalog_preflight.get(spec.model_id),
                                        remaining_budget_usd=remaining,
                                    )
                                else:
                                    raw_res = _run_openrouter_stage(
                                        model_id=spec.model_id,
                                        instruction_text=inst_txt,
                                        workspace=ws,
                                        api_key=resolved_api_key,
                                        base_url=api_base_url,
                                    )
                                or_res = _normalize_openrouter_return(raw_res)
                                returned_model = or_res.get("returned_model")
                                leg_cost = or_res.get("cost_usd")
                                leg_cost_millicents = _known_millicents(or_res.get("cost_millicents"))
                                leg_cost_source = str(or_res.get("cost_source") or "unknown")
                                leg_accounting_ok = bool(or_res.get("accounting_complete", False))
                                prompt_toks = or_res.get("prompt_tokens")
                                comp_toks = or_res.get("completion_tokens")
                                tot_toks = or_res.get("total_tokens")
                                if prompt_toks is not None:
                                    total_prompt_tokens += int(prompt_toks)
                                if comp_toks is not None:
                                    total_completion_tokens += int(comp_toks)
                                if leg_cost is not None:
                                    cumulative_spend_usd += float(leg_cost)
                                    if max_budget_usd is not None and cumulative_spend_usd >= max_budget_usd:
                                        budget_exhausted = True
                                elif max_budget_usd is not None:
                                    # Refuse further paid calls under a hard cap when provider omitted cost/usage
                                    budget_exhausted = True
                            except OpenRouterError as exc:
                                stage_ok = False
                                stage_error = sanitize_public_error(str(exc))
                                stage_error_code = exc.error_code
                                all_stages_executed_ok = False
                                if exc.error_code == "BUDGET_EXCEEDED":
                                    budget_exhausted = True
                                    trial_completed = False
                                # Always book real billed spend/tokens from rejected completions!
                                acc = exc.accounting or {}
                                returned_model = exc.returned_model
                                leg_cost = acc.get("cost_usd")
                                leg_cost_millicents = _known_millicents(acc.get("cost_millicents"))
                                leg_cost_source = str(acc.get("cost_source") or "error_zero")
                                leg_accounting_ok = bool(acc.get("accounting_complete", False))
                                prompt_toks = acc.get("prompt_tokens")
                                comp_toks = acc.get("completion_tokens")
                                tot_toks = acc.get("total_tokens")
                                if prompt_toks is not None:
                                    total_prompt_tokens += int(prompt_toks)
                                if comp_toks is not None:
                                    total_completion_tokens += int(comp_toks)
                                if leg_cost is not None:
                                    cumulative_spend_usd += float(leg_cost)
                                    if max_budget_usd is not None and cumulative_spend_usd >= max_budget_usd:
                                        budget_exhausted = True
                                elif max_budget_usd is not None:
                                    # Refuse further paid calls under a hard cap when provider omitted cost/usage
                                    budget_exhausted = True
                    elif driver == "cli":
                        assert cli_template is not None
                        ok, out = _run_cli_stage(
                            cli_template=cli_template,
                            model_id=spec.model_id,
                            instruction_path=suite_dir / st["instruction"],
                            workspace=ws,
                            timeout_sec=eff_stage_timeout,
                        )
                        if not ok:
                            stage_ok = False
                            stage_error = sanitize_public_error(out or "cli_stage_failed")
                            stage_error_code = "CLI_ERROR"
                            all_stages_executed_ok = False
                        returned_model = None

                    if not leg_accounting_ok:
                        all_accounting_complete = False

                    stage_protected_ok = True
                    try:
                        validate_directory_tree(ws, label=f"eval workspace {meta['slug']}", ignore_cache=True)
                    except ValueError as exc:
                        stage_protected_ok = False
                        trial_ws_tainted = True
                        stage_ok = False
                        stage_error = sanitize_public_error(f"workspace_safety_violation: {exc}")
                        stage_error_code = "WORKSPACE_SAFETY_VIOLATION"
                        all_stages_executed_ok = False

                    if not trial_ws_tainted:
                        after_protected = _hash_protected_files(ws, meta["protected_globs"])
                        if after_protected != baseline_protected:
                            stage_protected_ok = False
                            stage_ok = False
                            stage_error = "protected_files_modified"
                            stage_error_code = "PROTECTED_FILE_VIOLATION"
                            all_stages_executed_ok = False

                    if not stage_protected_ok:
                        trial_protected_ok = False
                        all_protected_files_intact = False

                    identity = verify_leg_identity(
                        requested_model=stage_models[st_idx],
                        resolved_model=spec.model_id,
                        returned_model=returned_model,
                        driver=driver,
                    )
                    if not identity.identity_verified:
                        all_identities_verified = False

                    if trial_ws_tainted:
                        grade = {
                            "score": None,
                            "passed_tests": 0,
                            "total_tests": 0,
                            "all_passed": False,
                            "harness_ok": False,
                            "status": STATUS_INVALID_RESULT,
                        }
                        ho_score = 0
                        ho_bytes = 0
                    else:
                        grade = grade_cumulative_workspace(
                            suite_dir,
                            meta,
                            ws,
                            through_stage_index=st_idx,
                            include_full_chain=(st_idx == len(meta["stages"]) - 1),
                            sandbox=sandbox,
                        )
                        # Re-check protected files AFTER grading too (catches local import-time mutations!)
                        if _hash_protected_files(ws, meta["protected_globs"]) != baseline_protected:
                            stage_protected_ok = False
                            trial_protected_ok = False
                            all_protected_files_intact = False
                            stage_ok = False
                            stage_error = "protected_files_modified_during_grading"
                            stage_error_code = "PROTECTED_FILE_VIOLATION"
                            all_stages_executed_ok = False
                        try:
                            ho_text = _safe_read_handoff(ws, meta["handoff_path"])
                            ho_bytes = len(ho_text.encode("utf-8")) if ho_text is not None else 0
                            ho_score = (
                                audit_handoff(ho_text, root=ws, max_bytes=meta["handoff_max_bytes"])["score"]
                                if ho_text is not None
                                else 0
                            )
                        except ValueError:
                            ho_score = 0
                            ho_bytes = 0
                            stage_protected_ok = False
                            trial_protected_ok = False
                            trial_ws_tainted = True
                            all_protected_files_intact = False

                    last_grade = grade
                    grader_ok = bool(grade.get("harness_ok", False))
                    if not grader_ok:
                        all_stages_executed_ok = False

                    numeric_leg_cost = float(leg_cost) if leg_cost is not None else 0.0
                    trial_cost += numeric_leg_cost
                    if stage_error and not trial_error:
                        trial_error = stage_error

                    leg_score = (
                        float(grade["score"])
                        if (stage_ok and stage_protected_ok and grader_ok and grade["score"] is not None)
                        else 0.0
                    )
                    leg_records.append(
                        {
                            "stage_id": st["id"],
                            "role": st.get("role", "worker"),
                            "identity": identity.to_dict(),
                            "stage_ok": stage_ok,
                            "grader_ok": grader_ok,
                            "status": grade.get("status", STATUS_INFRASTRUCTURE_ERROR),
                            "protected_files_intact": stage_protected_ok,
                            "score": leg_score,
                            "passed_tests": grade["passed_tests"] if (stage_ok and stage_protected_ok) else 0,
                            "total_tests": grade["total_tests"],
                            "handoff_doc_score": ho_score,
                            "handoff_bytes": ho_bytes,
                            "cost_usd": round(numeric_leg_cost, 6),
                            **({} if leg_cost_millicents is None else {"cost_millicents": leg_cost_millicents}),
                            "cost_source": leg_cost_source,
                            "accounting_complete": leg_accounting_ok,
                            "prompt_tokens": prompt_toks,
                            "completion_tokens": comp_toks,
                            "total_tokens": tot_toks,
                            **_leg_duration_fields(time.monotonic() - leg_t0),
                            **({"error": stage_error, "error_code": stage_error_code} if stage_error else {}),
                        }
                    )

                trial_graders_ok = (
                    len(leg_records) == len(meta["stages"])
                    and all(bool(lg["grader_ok"]) for lg in leg_records)
                )
                trial_stages_ok = (
                    len(leg_records) == len(meta["stages"])
                    and all(bool(lg["stage_ok"]) for lg in leg_records)
                )
                final_all_passed = bool(last_grade and last_grade.get("all_passed")) if trial_stages_ok else False
                trial_clean_for_score = trial_graders_ok and trial_protected_ok and not trial_ws_tainted
                final_score = leg_records[-1]["score"] if (leg_records and trial_clean_for_score) else 0.0
                trial_status = (
                    STATUS_INFRASTRUCTURE_ERROR
                    if not trial_graders_ok
                    else (
                        STATUS_PASS
                        if (trial_stages_ok and trial_protected_ok and final_all_passed and final_score >= 1.0 - 1e-9)
                        else STATUS_CANDIDATE_FAILURE
                    )
                )
                trial_rec: dict[str, Any] = {
                    "trial_index": trial_idx,
                    "final_score": final_score,
                    "grader_ok": trial_graders_ok,
                    "protected_files_intact": trial_protected_ok,
                    "status": trial_status,
                    "passed": (
                        trial_graders_ok
                        and trial_stages_ok
                        and trial_protected_ok
                        and final_all_passed
                        and final_score >= 1.0 - 1e-9
                    ),
                    "cost_usd": round(trial_cost, 6),
                    "duration_sec": round(time.monotonic() - t0, 3),
                    "legs": leg_records,
                }
                if trial_error:
                    trial_rec["error"] = sanitize_public_error(trial_error)
                trial_records.append(trial_rec)
                total_trials_executed += 1
                if trial_completed and trial_stages_ok and trial_graders_ok:
                    total_trials_completed += 1

        agg = aggregate_task_trials(trial_records, k=trials)
        task_results.append(
            {
                "slug": meta["slug"],
                "name": meta["name"],
                "domain": meta["domain"],
                "topology_declared": meta["topology"],
                "chain_profile": classify_specs(resolved_specs),
                **agg,
            }
        )

    tasks_executed = len(task_results)
    canonical_slugs = {s["slug"] for s in canonical_public}
    executed_slugs = {r["slug"] for r in task_results}
    coverage = (
        "full"
        if (
            all_packaged_suites
            and executed_slugs == canonical_slugs
            and total_trials_executed >= trials_expected
            and total_trials_completed >= trials_expected
            and not budget_exhausted
        )
        else "partial"
    )
    observed_worker_sandbox = "host" if driver == "cli" else ("openrouter_api" if driver == "openrouter" else sandbox)
    if driver == "openai-compat":
        observed_worker_sandbox = "openai_compat_api"
    official_provider_endpoint = is_official_openrouter_url(api_base_url)

    if driver in {"oracle", "nop"}:
        provenance = "calibration"
        leaderboard_eligible = False
    elif (
        driver == "openrouter"
        and official_provider_endpoint
        and preflight_checked
        and all_packaged_suites
        and all_stages_executed_ok
        and all_protected_files_intact
        and all_accounting_complete
        and coverage == "full"
        and all_identities_verified
        and sandbox == "docker"
        and not budget_exhausted
    ):
        provenance = "live_verified"
        leaderboard_eligible = True
    else:
        provenance = "unverified_local"
        leaderboard_eligible = False

    all_trial_scores = [
        float(t["final_score"]) if is_trial_valid(t) else 0.0 for r in task_results for t in r["trials"]
    ]
    all_trial_passed_flags = [is_clean_pass(t) for r in task_results for t in r["trials"]]
    overall = compute_relay_metrics(all_trial_scores, k=trials, trial_passed_flags=all_trial_passed_flags)
    tasks_all_passed = sum(1 for r in task_results if bool(r.get("all_trials_passed")))
    overall["tasks_all_trials_passed"] = tasks_all_passed
    overall["task_level_all_k_rate"] = round(tasks_all_passed / float(tasks_executed), 4) if tasks_executed else 0.0

    run_id = f"rly-{uuid.uuid4().hex[:12]}"
    created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")

    execution_contract = {
        "tasks_expected": tasks_expected,
        "tasks_executed": tasks_executed,
        "trials_expected": trials_expected,
        "trials_executed": total_trials_executed,
        "trials_completed": total_trials_completed,
        "coverage": coverage,
        "driver_actual": driver,
        "worker_sandbox": observed_worker_sandbox,
        "grader_sandbox": sandbox,
        "topology_actual": "sequential",
        "hard_context_reset": True,
        "stage_timeout_sec": eff_stage_timeout,
        "all_packaged_suites": all_packaged_suites,
        "all_stages_executed_ok": all_stages_executed_ok,
        "all_protected_files_intact": all_protected_files_intact,
        "all_identities_verified": all_identities_verified,
        "accounting_complete": all_accounting_complete,
        "catalog_preflight_checked": preflight_checked,
        "max_budget_usd": max_budget_usd,
        "total_spend_usd": round(cumulative_spend_usd, 6),
        "budget_exhausted": budget_exhausted,
        "total_prompt_tokens": total_prompt_tokens,
        "total_completion_tokens": total_completion_tokens,
        "provenance": provenance,
        "leaderboard_eligible": leaderboard_eligible,
    }
    seal_payload = {
        "spec_version": RELAY_SPEC_VERSION,
        "verifier_version": RELAY_VERIFIER_VERSION,
        "run_id": run_id,
        "execution": execution_contract,
        "overall": overall,
    }
    receipt_sha = hashlib.sha256(
        json.dumps(seal_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return {
        "spec_version": RELAY_SPEC_VERSION,
        "verifier_version": RELAY_VERIFIER_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "execution": execution_contract,
        "overall": overall,
        "tasks": task_results,
        "receipt_sha256": receipt_sha,
    }
