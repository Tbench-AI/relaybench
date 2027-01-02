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
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import RELAY_SPEC_VERSION, RELAY_VERIFIER_VERSION
from .checkpoint import (
    is_quota_error,
    load_checkpoint,
    parse_stage_models,
    restore_workspace_tar,
    save_checkpoint_atomic,
    save_workspace_tar,
)
from .drivers import CLI_HARNESSES, CliHarnessResult, run_cli_harness
from .handoff import audit_handoff
from .metrics import aggregate_task_trials, compute_relay_metrics, is_clean_pass, is_recovery_pass, is_trial_valid
from .models import ModelSpec, classify_specs, opaque_model_spec, resolve_model, verify_leg_identity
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
    _apply_ephemeral_cleanup,
    _coerce_text,
    _copy_inject_dir,
    _ensure_posix_readable,
    _hash_multi_repo_protected_files,
    _hash_protected_files,
    _run_solve_script,
    _safe_local_env,
    _safe_read_handoff,
    grade_cumulative_workspace,
)
from .worktree import (
    GIT_METADATA_GLOBS,
    MAX_PARALLEL_WORKERS,
    SwarmGitError,
    SwarmWorker,
    SwarmWorktreeManager,
    commit_stage_state,
    init_trial_repo,
    reject_git_metadata,
    verify_git_worktree_support,
)

_LIVE_API_DRIVERS = frozenset({"openrouter", "openai-compat"})
_CALIBRATION_DRIVERS = frozenset({"oracle", "nop"})

DEFAULT_TIMEOUT_PROFILES: dict[str, dict[str, Any]] = {
    "standard": {
        "chain_timeout_sec": 18000.0,
        "stage_timeout_sec": 3600.0,
        "handoff_grace_sec": 0.0,
        "allow_stage_recovery": False,
    },
    "long_horizon": {
        "chain_timeout_sec": 57600.0,
        "stage_timeout_min_sec": 3600.0,
        "stage_timeout_max_sec": 14400.0,
        "handoff_grace_sec": 300.0,
        "allow_stage_recovery": True,
    },
}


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


def _split_windows_command_line(command: str) -> list[str]:
    """Split a command line by the Microsoft C runtime rules that `subprocess.list2cmdline` writes.

    A double quote toggles quoting and is dropped. Backslashes are literal unless they precede a double
    quote, where `2n` of them give `n` backslashes and `2n + 1` give `n` backslashes and a literal quote.
    """
    args: list[str] = []
    current: list[str] = []
    in_quotes = False
    started = False
    backslashes = 0
    for char in command:
        if char == "\\":
            backslashes += 1
            continue
        if char == '"':
            current.append("\\" * (backslashes // 2))
            if backslashes % 2:
                current.append('"')
            else:
                in_quotes = not in_quotes
            backslashes = 0
            started = True
            continue
        if backslashes:
            current.append("\\" * backslashes)
            backslashes = 0
            started = True
        if char in " \t" and not in_quotes:
            if started:
                args.append("".join(current))
                current = []
                started = False
            continue
        current.append(char)
        started = True
    if in_quotes:
        raise ValueError("No closing quotation")
    if backslashes:
        current.append("\\" * backslashes)
        started = True
    if started:
        args.append("".join(current))
    return args


def _render_cli_args(
    cli_template: str,
    *,
    model_id: str,
    workspace: Path,
    instruction_path: Path,
    windows: bool | None = None,
) -> list[str]:
    """Split the template into arguments first, then fill `{model}`, `{workspace}` and `{instruction}`.

    Each placeholder is replaced inside the argument that holds it, so a path with spaces or backslashes
    stays one argument. Quote a template path that has spaces. `windows` selects Windows quoting rules
    and defaults to the host platform.
    """
    use_windows = os.name == "nt" if windows is None else windows
    values = {"model": model_id, "workspace": str(workspace), "instruction": str(instruction_path)}
    try:
        tokens = _split_windows_command_line(cli_template) if use_windows else shlex.split(cli_template)
        args = [token.format(**values) for token in tokens]
    except KeyError as exc:
        raise ValueError(f"Invalid --cli-template: unknown placeholder {{{exc.args[0]}}}.") from exc
    except (ValueError, IndexError, AttributeError) as exc:
        raise ValueError(f"Invalid --cli-template: {exc}") from exc
    if not args or not args[0]:
        raise ValueError("Invalid --cli-template: it names no command.")
    return args


def _run_cli_stage(
    *,
    cli_template: str,
    model_id: str,
    instruction_path: Path,
    workspace: Path,
    timeout_sec: float = 300.0,
) -> tuple[bool, str]:
    """Invoke a user-supplied CLI command template in a scrubbed stage environment."""
    args = _render_cli_args(
        cli_template, model_id=model_id, workspace=workspace, instruction_path=instruction_path
    )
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


@dataclass(frozen=True)
class _DriverContext:
    """Run-wide driver settings shared by sequential stages and swarm workers."""

    driver: str
    sandbox: str
    topology: str
    stage_timeout_sec: float
    cli_template: str | None
    base_url: str | None
    api_base_url: str
    api_key: str | None
    openrouter_api_key: str
    catalog: Mapping[str, dict[str, Any]]
    harness_spec: Any = None
    out_dir: Path | None = None
    run_id: str = ""
    handoff_grace_sec: float = 0.0
    handoff_path: str = "HANDOFF.md"


@dataclass
class _StageOutcome:
    """Execution and billing result of one stage, or of one worker inside a fan-out stage."""

    ok: bool = True
    error: str | None = None
    error_code: str | None = None
    returned_model: str | None = None
    cost_usd: float | None = 0.0
    cost_millicents: int | None = None
    cost_source: str = "calibration_zero"
    cost_complete: bool = True
    accounting_complete: bool = True
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    workspace_tainted: bool = False
    protected_files_intact: bool = True
    budget_halted: bool = False
    infrastructure_error: bool = False
    harness_record: dict[str, Any] | None = None
    handoff_yielded: bool = False
    grace_used: bool = False

    def fail(self, code: str, message: str) -> None:
        self.ok = False
        self.error = message
        self.error_code = code

    def book(self, accounting: Mapping[str, Any], *, default_source: str) -> None:
        self.cost_usd = accounting.get("cost_usd")
        self.cost_millicents = _known_millicents(accounting.get("cost_millicents"))
        self.cost_complete = self.cost_usd is not None
        self.cost_source = str(accounting.get("cost_source") or default_source)
        self.accounting_complete = bool(accounting.get("accounting_complete", False))
        self.prompt_tokens = accounting.get("prompt_tokens")
        self.completion_tokens = accounting.get("completion_tokens")
        self.total_tokens = accounting.get("total_tokens")


def _new_outcome(driver: str) -> _StageOutcome:
    if driver in _CALIBRATION_DRIVERS:
        return _StageOutcome(cost_millicents=0)
    return _StageOutcome(cost_source="cli_untracked", accounting_complete=False)


def _unbilled_outcome(driver: str) -> _StageOutcome:
    """Outcome for a worker that returned no record: a paid driver's bill is then unknown, not zero."""
    outcome = _new_outcome(driver)
    if driver in _LIVE_API_DRIVERS:
        outcome.book({}, default_source="unknown")
    return outcome


def _run_driver_stage(
    ctx: _DriverContext,
    *,
    stage: Mapping[str, Any],
    spec: ModelSpec,
    suite_dir: Path,
    workspace: Path,
    instruction_path: Path,
    protected_globs: Sequence[str],
    remaining_budget_usd: float | None,
    worker_checkout: bool = False,
    artifact_prefix: Path | None = None,
    stage_timeout_override: float | None = None,
    handoff_grace_override: float | None = None,
    handoff_path_override: str | None = None,
) -> _StageOutcome:
    """Run the configured driver once against `workspace`.

    `worker_checkout` marks a fan-out worker's worktree, whose root `.git` pointer file belongs to the relay.
    """
    eff_timeout = ctx.stage_timeout_sec if stage_timeout_override is None else float(stage_timeout_override)
    eff_grace = ctx.handoff_grace_sec if handoff_grace_override is None else float(handoff_grace_override)
    eff_handoff_path = ctx.handoff_path if handoff_path_override is None else handoff_path_override
    outcome = _new_outcome(ctx.driver)
    if ctx.driver == "oracle":
        ok, out = _run_solve_script(
            suite_dir / stage["solution"],
            workspace,
            suite_root=suite_dir,
            sandbox=ctx.sandbox,
            ignore_git=worker_checkout,
        )
        if not ok:
            outcome.fail("SOLVE_ERROR", sanitize_public_error(out or "oracle_solve_failed"))
            outcome.workspace_tainted = "WORKSPACE_SAFETY_VIOLATION" in out
    elif ctx.driver in _LIVE_API_DRIVERS:
        inst_txt = instruction_path.read_text(encoding="utf-8")
        try:
            if ctx.driver == "openai-compat":
                assert ctx.base_url
                raw_res = openai_compat.run_stage(
                    ctx.base_url, spec.model_id, inst_txt, workspace, protected_globs, ctx.api_key
                )
            elif _run_openrouter_stage is _default_openrouter_stage:
                raw_res = _run_openrouter_stage(
                    model_id=spec.model_id,
                    instruction_text=inst_txt,
                    workspace=workspace,
                    api_key=ctx.openrouter_api_key,
                    base_url=ctx.api_base_url,
                    timeout_sec=eff_timeout,
                    protected_globs=protected_globs,
                    catalog_entry=ctx.catalog.get(spec.model_id),
                    remaining_budget_usd=remaining_budget_usd,
                )
            else:
                raw_res = _run_openrouter_stage(
                    model_id=spec.model_id,
                    instruction_text=inst_txt,
                    workspace=workspace,
                    api_key=ctx.openrouter_api_key,
                    base_url=ctx.api_base_url,
                )
            or_res = _normalize_openrouter_return(raw_res)
            outcome.returned_model = or_res.get("returned_model")
            outcome.book(or_res, default_source="unknown")
        except OpenRouterError as exc:
            outcome.fail(exc.error_code, sanitize_public_error(str(exc)))
            outcome.budget_halted = exc.error_code == "BUDGET_EXCEEDED"
            outcome.returned_model = exc.returned_model
            # Always book real billed spend/tokens from rejected completions!
            outcome.book(exc.accounting or {}, default_source="error_zero")
    elif ctx.driver == "cli":
        assert ctx.cli_template is not None
        ok, out = _run_cli_stage(
            cli_template=ctx.cli_template,
            model_id=spec.model_id,
            instruction_path=instruction_path,
            workspace=workspace,
            timeout_sec=eff_timeout,
        )
        if not ok:
            outcome.fail("CLI_ERROR", sanitize_public_error(out or "cli_stage_failed"))
    elif ctx.harness_spec is not None:
        result = run_cli_harness(
            ctx.harness_spec,
            model_id=spec.model_id,
            instruction_path=instruction_path,
            instruction_text=instruction_path.read_text(encoding="utf-8"),
            workspace=workspace,
            timeout_sec=eff_timeout,
            handoff_grace_sec=eff_grace,
            handoff_path=eff_handoff_path,
        )
        if artifact_prefix is not None:
            outcome.harness_record = _harness_record(result, ctx.out_dir, artifact_prefix)
        outcome.returned_model = result.metadata.returned_model
        outcome.cost_usd = result.metadata.cost_usd
        outcome.cost_complete = outcome.cost_usd is not None
        outcome.prompt_tokens = result.metadata.input_tokens
        outcome.completion_tokens = result.metadata.output_tokens
        outcome.total_tokens = result.metadata.total_tokens
        outcome.cost_source = "harness_reported" if outcome.cost_usd is not None else "cli_untracked"
        outcome.accounting_complete = result.ok and None not in (
            outcome.cost_usd, outcome.prompt_tokens, outcome.completion_tokens,
        )
        outcome.handoff_yielded = bool(getattr(result, "handoff_yielded", False))
        outcome.grace_used = bool(getattr(result, "grace_used", False))
        if not result.ok:
            outcome.fail(result.error_code or "CLI_ERROR", result.error or "cli_stage_failed")
    return outcome


def _default_swarm_worker(
    *,
    worker: SwarmWorker,
    ctx: _DriverContext,
    stage: Mapping[str, Any],
    spec: ModelSpec,
    suite_dir: Path,
    instruction_path: Path,
    protected_globs: Sequence[str],
    remaining_budget_usd: float | None,
) -> _StageOutcome | None:
    return _run_driver_stage(
        ctx,
        stage=stage,
        spec=spec,
        suite_dir=suite_dir,
        workspace=worker.path,
        instruction_path=instruction_path,
        protected_globs=protected_globs,
        remaining_budget_usd=remaining_budget_usd,
        worker_checkout=True,
    )


_run_swarm_worker = _default_swarm_worker


class _FanoutBudgetGate:
    """Hold a capped paid fan-out to one request at a time, each under an equal share of the budget.

    The provider has no per-request spend ceiling, so the relay bounds a request itself and checks the
    bill before it sends the next one. Dispatch stops as soon as a bill is above its share or unknown.
    """

    def __init__(self, ceiling_usd: float) -> None:
        self.ceiling_usd = ceiling_usd
        self.halt_reason: str | None = None

    def refusal(self) -> _StageOutcome | None:
        """Return the outcome for a worker that must not be dispatched, or None when it may run."""
        if self.halt_reason is None:
            return None
        outcome = _StageOutcome(cost_source="budget_halted", accounting_complete=False, budget_halted=True)
        outcome.fail("BUDGET_EXCEEDED", self.halt_reason)
        return outcome

    def settle(self, outcome: _StageOutcome | None) -> None:
        if outcome is None or outcome.cost_usd is None:
            self.halt_reason = (
                "An earlier worker's bill is unknown, so the budget cap can no longer be enforced. "
                "Refusing to send another paid request."
            )
        elif float(outcome.cost_usd) > self.ceiling_usd + 1e-9:
            self.halt_reason = (
                f"An earlier worker was billed ${float(outcome.cost_usd):.6f}, above its "
                f"${self.ceiling_usd:.6f} share of the budget cap. Refusing to send another paid request."
            )


def _fanout_worker_count(stage: Mapping[str, Any]) -> int:
    """Return how many parallel workers a stage declares, or 1 for an ordinary stage."""
    raw = stage.get("parallel_workers")
    if raw is not None and (isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= MAX_PARALLEL_WORKERS):
        raise ValueError(
            f"Stage `{stage.get('id')}` parallel_workers must be an integer in [1, {MAX_PARALLEL_WORKERS}], got {raw!r}."
        )
    declared = raw or 1
    return max(2, declared) if stage.get("kind") == "swarm-fanout" else declared


def _worker_instruction(stage_instruction: str, worker: SwarmWorker) -> str:
    handoff_rule = (
        "You own `HANDOFF.md`: update it for the whole stage."
        if worker.index == 1
        else "Worker 1 owns `HANDOFF.md`: leave it unchanged."
    )
    return (
        f"{stage_instruction.rstrip()}\n\n"
        f"[Swarm Worker {worker.index}/{worker.count} on branch {worker.branch}]\n"
        f"{worker.count} workers run this stage at the same time in separate git worktrees that start from the "
        "same commit. You cannot see the other workers' edits.\n"
        f"Do only your share: number the stage requirements from 1 and take each requirement k where "
        f"(k - 1) % {worker.count} == {worker.index - 1}. {handoff_rule}\n"
        "Branches are merged with `git merge` in worker order. Edits by two workers to the same lines, or "
        "different insertions at the same place in a file, are a merge conflict and fail the stage.\n"
    )


def _sum_known(values: Sequence[int | None]) -> int | None:
    known = [int(v) for v in values if v is not None]
    return sum(known) if known else None


def _aggregate_worker_outcomes(outcomes: Sequence[_StageOutcome]) -> _StageOutcome:
    """Sum worker billing into one leg; the leg is complete only when every worker is."""
    costs = [float(o.cost_usd) for o in outcomes if o.cost_usd is not None]
    millicents = [o.cost_millicents for o in outcomes]
    sources = {o.cost_source for o in outcomes}
    return _StageOutcome(
        cost_usd=round(sum(costs), 6) if costs else None,
        cost_millicents=sum(millicents) if all(m is not None for m in millicents) else None,
        cost_source=sources.pop() if len(sources) == 1 else "mixed",
        cost_complete=all(o.cost_complete for o in outcomes),
        accounting_complete=all(o.accounting_complete for o in outcomes),
        prompt_tokens=_sum_known([o.prompt_tokens for o in outcomes]),
        completion_tokens=_sum_known([o.completion_tokens for o in outcomes]),
        total_tokens=_sum_known([o.total_tokens for o in outcomes]),
        budget_halted=any(o.budget_halted for o in outcomes),
    )


def _run_swarm_stage(
    ctx: _DriverContext,
    *,
    stage: Mapping[str, Any],
    stage_index: int,
    requested_model: str,
    spec: ModelSpec,
    suite_dir: Path,
    workspace: Path,
    base_sha: str,
    worker_count: int,
    protected_globs: Sequence[str],
    baseline_protected: Mapping[str, str],
    remaining_budget_usd: float | None,
) -> tuple[_StageOutcome, dict[str, Any]]:
    """Fan a stage out to isolated worktrees, merge the branches in order, and remove every worktree."""
    stage_instruction = (suite_dir / stage["instruction"]).read_text(encoding="utf-8")
    worker_globs = [*protected_globs, *GIT_METADATA_GLOBS]
    worker_budget = remaining_budget_usd / worker_count if remaining_budget_usd is not None else None
    budget_gate = (
        _FanoutBudgetGate(worker_budget)
        if worker_budget is not None and ctx.driver in _LIVE_API_DRIVERS
        else None
    )

    def run_worker(worker: SwarmWorker) -> _StageOutcome:
        if budget_gate is not None:
            refused = budget_gate.refusal()
            if refused is not None:
                return refused
        outcome: _StageOutcome | None = None
        try:
            instruction_path = worker.path.parent / f"{worker.path.name}-instruction.md"
            instruction_path.write_text(_worker_instruction(stage_instruction, worker), encoding="utf-8")
            outcome = _run_swarm_worker(
                worker=worker,
                ctx=ctx,
                stage=stage,
                spec=spec,
                suite_dir=suite_dir,
                instruction_path=instruction_path,
                protected_globs=worker_globs,
                remaining_budget_usd=worker_budget,
            ) or _unbilled_outcome(ctx.driver)
            return outcome
        finally:
            if budget_gate is not None:
                budget_gate.settle(outcome)

    manager = SwarmWorktreeManager(
        workspace,
        base_sha=base_sha,
        worker_count=worker_count,
        stage_index=stage_index,
        protected_globs=protected_globs,
        baseline_protected=baseline_protected,
    )
    git_error: str | None = None
    try:
        with manager:
            manager.run(run_worker, max_concurrency=1 if budget_gate is not None else None)
            manager.merge()
    except (OSError, SwarmGitError) as exc:
        git_error = sanitize_public_error(f"swarm_git_error: {exc}")

    telemetry = manager.telemetry()
    outcomes: list[_StageOutcome] = []
    for run, record in zip(manager.runs, telemetry["workers"]):
        outcome = run.value
        if outcome is None:
            outcome = _unbilled_outcome(ctx.driver)
        if run.error_code is not None:
            outcome.fail(run.error_code, run.error or run.error_code)
        outcomes.append(outcome)
        identity = verify_leg_identity(
            requested_model=requested_model,
            resolved_model=spec.model_id,
            returned_model=outcome.returned_model,
            driver=ctx.driver,
        )
        record.update(
            {
                "ok": outcome.ok,
                "identity": identity.to_dict(),
                "cost_usd": outcome.cost_usd,
                "cost_source": outcome.cost_source,
                "accounting_complete": outcome.accounting_complete,
                "prompt_tokens": outcome.prompt_tokens,
                "completion_tokens": outcome.completion_tokens,
                "total_tokens": outcome.total_tokens,
                **({"error": outcome.error, "error_code": outcome.error_code} if outcome.error else {}),
            }
        )

    leg = _aggregate_worker_outcomes(outcomes) if outcomes else _new_outcome(ctx.driver)
    unverified = [
        o.returned_model
        for o, record in zip(outcomes, telemetry["workers"])
        if not record["identity"]["identity_verified"]
    ]
    leg.returned_model = unverified[0] if unverified else (outcomes[0].returned_model if outcomes else None)
    leg.protected_files_intact = all(run.protected_files_intact for run in manager.runs)

    failed = next((pair for pair in zip(manager.runs, outcomes) if not pair[1].ok), None)
    if manager.rollback_error is not None:
        leg.fail(
            "MERGE_ROLLBACK_FAILED",
            sanitize_public_error(f"merge_rollback_failed: {manager.rollback_error}"),
        )
        leg.infrastructure_error = True
    elif not manager.cleanup_deterministic:
        leg.fail(
            "WORKTREE_CLEANUP_FAILED",
            sanitize_public_error(
                f"worktree_cleanup_failed: {manager.cleanup_error or 'worker checkouts were not removed'}"
            ),
        )
        leg.infrastructure_error = True
    elif git_error is not None:
        leg.fail("SWARM_GIT_ERROR", git_error)
    elif manager.isolation_error is not None:
        leg.fail("WORKTREE_ISOLATION_VIOLATION", manager.isolation_error)
    elif failed is not None:
        run, outcome = failed
        leg.fail(
            outcome.error_code or "WORKER_ERROR",
            sanitize_public_error(f"worker {run.worker.index}/{run.worker.count}: {outcome.error}"),
        )
    elif manager.merge_conflicts:
        leg.fail(
            "MERGE_CONFLICT",
            sanitize_public_error(f"MERGE_CONFLICT in {', '.join(manager.conflicted_files)}"),
        )
    return leg, telemetry


@dataclass
class _SwarmSummary:
    """Fan-out totals for one trial or for the whole run."""

    fanout_stages: int = 0
    merge_conflicts: int = 0
    semantic_merge_scores: list[float | None] = field(default_factory=list)
    cleanup_deterministic: bool = True

    def add_stage(self, telemetry: Mapping[str, Any]) -> None:
        self.fanout_stages += 1
        self.merge_conflicts += telemetry["merge_conflicts"]
        self.semantic_merge_scores.append(telemetry["semantic_merge_score"])
        self.cleanup_deterministic = self.cleanup_deterministic and telemetry["cleanup_deterministic"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "swarm_fanout_stages": self.fanout_stages,
            "merge_conflicts_total": self.merge_conflicts,
            "semantic_merge_scores": list(self.semantic_merge_scores),
            "cleanup_deterministic": self.cleanup_deterministic,
        }


EVALUATION_DRIVERS = ("oracle", "nop", "openrouter", "openai-compat", "cli", *CLI_HARNESSES)


def _harness_record(
    result: CliHarnessResult,
    out_dir: Path | None,
    artifact_prefix: Path,
) -> dict[str, Any]:
    record = {
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "ok": result.ok,
        "stdout_excerpt": result.stdout_excerpt,
        "stderr_excerpt": result.stderr_excerpt,
        "workspace_diff": asdict(result.workspace_diff) if result.workspace_diff else None,
        "input_tokens": result.metadata.input_tokens,
        "output_tokens": result.metadata.output_tokens,
        "total_tokens": result.metadata.total_tokens,
        "cost_usd": result.metadata.cost_usd,
    }
    if result.error_code is not None:
        record.update(error_code=result.error_code, error=result.error)
    if out_dir is not None:
        log_path = artifact_prefix.with_suffix(".log")
        (out_dir / log_path).parent.mkdir(parents=True, exist_ok=True)
        (out_dir / log_path).write_text(
            f"exit_code={result.exit_code} timed_out={result.timed_out} ok={result.ok}\n"
            f"{result.error or ''}\n"
            f"stdout:\n{result.stdout_excerpt}\nstderr:\n{result.stderr_excerpt}\n",
            encoding="utf-8",
        )
        artifacts = {"log": log_path.as_posix()}
        if result.workspace_diff is not None:
            diff_path = artifact_prefix.with_suffix(".diff")
            (out_dir / diff_path).write_text(
                result.workspace_diff.unified_diff, encoding="utf-8", errors="backslashreplace", newline="",
            )
            artifacts["workspace_diff"] = diff_path.as_posix()
        record["artifacts"] = artifacts
    return record


def run_evaluation(
    *,
    suite_selectors: Sequence[str] = (),
    extra_dir: Path | None = None,
    driver: str = "oracle",
    chain: Sequence[str] = (),
    stage_models: str | None = None,
    trials: int = 1,
    sandbox: str = "local",
    topology: str = "sequential",
    cli_template: str | None = None,
    api_base_url: str = DEFAULT_OPENROUTER_CHAT_URL,
    base_url: str | None = None,
    api_key: str | None = None,
    max_budget_usd: float | None = None,
    skip_preflight: bool = False,
    stage_timeout_sec: float | None = None,
    chain_timeout_sec: float | None = None,
    handoff_grace_sec: float | None = None,
    allow_stage_recovery: bool | None = None,
    profile: str | None = None,
    checkpoint_dir: Path | None = None,
    resume: bool = False,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Run multi-trial evaluation with strict execution provenance, protected locks, and hard budget caps."""
    if driver not in EVALUATION_DRIVERS:
        raise ValueError(f"Unsupported driver: {driver!r}")
    harness_spec = CLI_HARNESSES.get(driver)
    if harness_spec is not None and max_budget_usd is not None:
        raise ValueError("--max-budget-usd requires a driver with a hard spending cap.")
    if driver == "openai-compat":
        if not base_url:
            raise ValueError("--base-url is required for openai-compat.")
        if skip_preflight or max_budget_usd is not None or api_base_url != DEFAULT_OPENROUTER_CHAT_URL:
            raise ValueError("openai-compat requires preflight and does not support --max-budget-usd or --api-base-url.")
    elif base_url is not None:
        raise ValueError("--base-url requires --driver openai-compat.")
    if trials < 1:
        raise ValueError("trials must be >= 1.")
    if profile is not None:
        if not isinstance(profile, str) or not profile.strip():
            raise ValueError(f"profile must be a non-empty string, got {profile!r}.")
        profile = profile.strip()
    if stage_timeout_sec is not None and (
        isinstance(stage_timeout_sec, bool)
        or not isinstance(stage_timeout_sec, (int, float))
        or not math.isfinite(stage_timeout_sec)
        or float(stage_timeout_sec) <= 0.0
    ):
        raise ValueError(f"stage_timeout_sec must be a finite positive number, got {stage_timeout_sec!r}.")
    if chain_timeout_sec is not None and (
        isinstance(chain_timeout_sec, bool)
        or not isinstance(chain_timeout_sec, (int, float))
        or not math.isfinite(chain_timeout_sec)
        or float(chain_timeout_sec) <= 0.0
    ):
        raise ValueError(f"chain_timeout_sec must be a finite positive number, got {chain_timeout_sec!r}.")
    if handoff_grace_sec is not None and (
        isinstance(handoff_grace_sec, bool)
        or not isinstance(handoff_grace_sec, (int, float))
        or not math.isfinite(handoff_grace_sec)
        or float(handoff_grace_sec) < 0.0
    ):
        raise ValueError(f"handoff_grace_sec must be a finite non-negative number, got {handoff_grace_sec!r}.")
    if allow_stage_recovery is not None and not isinstance(allow_stage_recovery, bool):
        raise ValueError(f"allow_stage_recovery must be a boolean, got {allow_stage_recovery!r}.")
    default_profile_cfg = DEFAULT_TIMEOUT_PROFILES.get(profile) if profile is not None else None
    eff_stage_timeout = (
        float(stage_timeout_sec)
        if stage_timeout_sec is not None
        else (
            float(default_profile_cfg.get("stage_timeout_max_sec") or default_profile_cfg.get("stage_timeout_sec") or 300.0)
            if default_profile_cfg is not None
            else 300.0
        )
    )
    eff_handoff_grace = (
        float(handoff_grace_sec)
        if handoff_grace_sec is not None
        else (float(default_profile_cfg.get("handoff_grace_sec") or 0.0) if default_profile_cfg is not None else 0.0)
    )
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
    if driver == "cli":
        if not cli_template:
            raise ValueError("--cli-template is required for `--driver cli`.")
        _render_cli_args(
            cli_template, model_id="model", workspace=Path("workspace"), instruction_path=Path("instruction.md")
        )
    if resume and checkpoint_dir is None:
        raise ValueError("--resume requires --checkpoint-dir.")
    if topology not in {"sequential", "swarm_worktree", "multi_repo"}:
        raise ValueError(f"Unsupported topology: {topology!r}")
    swarm_mode = topology == "swarm_worktree"
    multi_repo_mode = topology == "multi_repo"
    if swarm_mode:
        verify_git_worktree_support()

    canonical_public = discover_suites(extra_dir=None)
    selected = select_suites(suite_selectors, extra_dir=extra_dir)
    if multi_repo_mode:
        for meta in selected:
            if not (meta.get("repos") or meta.get("topology") == "multi_repo"):
                raise ValueError(
                    f"Suite `{meta['slug']}` does not declare multi_repo repositories for `--topology multi_repo`."
                )
    if profile is not None:
        for meta in selected:
            suite_profiles = meta.get("profiles") or {}
            if profile not in suite_profiles and profile not in DEFAULT_TIMEOUT_PROFILES:
                known = sorted(set(DEFAULT_TIMEOUT_PROFILES) | set(suite_profiles))
                raise ValueError(f"Unknown timeout profile {profile!r} for suite `{meta['slug']}`. Available: {known}")
    if swarm_mode:
        for meta in selected:
            for st in meta["stages"]:
                _fanout_worker_count(st)
    tasks_expected = len(canonical_public)
    trials_expected = tasks_expected * max(trials, 3)

    resolved_api_key = api_key or os.environ.get("OPENROUTER_API_KEY") or ""

    suite_model_plans: list[tuple[dict[str, Any], list[str], list[Any]]] = []
    unique_models: list[str] = []
    for meta in selected:
        base_chain = list(chain) if chain else list(meta["default_chain"])
        if not base_chain:
            raise ValueError(f"Suite `{meta['slug']}` has no default_chain and no --chain was supplied.")
        resolved_stage_models = parse_stage_models(stage_models, base_chain, len(meta["stages"]))
        if driver == "openai-compat" or harness_spec is not None:
            resolved_specs = [opaque_model_spec(m) for m in resolved_stage_models]
        else:
            resolved_specs = [resolve_model(m, allow_unregistered_provider_slug=True) for m in resolved_stage_models]
        suite_model_plans.append((meta, resolved_stage_models, resolved_specs))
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

    run_id = f"rly-{uuid.uuid4().hex[:12]}"
    driver_ctx = _DriverContext(
        driver=driver,
        sandbox=sandbox,
        topology=topology,
        stage_timeout_sec=eff_stage_timeout,
        cli_template=cli_template,
        base_url=base_url,
        api_base_url=api_base_url,
        api_key=api_key,
        openrouter_api_key=resolved_api_key,
        catalog=catalog_preflight,
        harness_spec=harness_spec,
        out_dir=out_dir,
        run_id=run_id,
        handoff_grace_sec=eff_handoff_grace,
    )
    run_swarm = _SwarmSummary()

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
    any_paused_quota = False
    any_resumed_from_checkpoint = False
    total_prompt_tokens = 0
    total_completion_tokens = 0

    for task_index, (meta, resolved_stage_models, resolved_specs) in enumerate(suite_model_plans, start=1):
        suite_profiles = meta.get("profiles") or {}
        profile_cfg = (
            dict(suite_profiles.get(profile) or DEFAULT_TIMEOUT_PROFILES.get(profile) or {})
            if profile is not None
            else {}
        )
        trial_chain_timeout = (
            float(chain_timeout_sec)
            if chain_timeout_sec is not None
            else (float(profile_cfg["chain_timeout_sec"]) if profile_cfg.get("chain_timeout_sec") is not None else None)
        )
        trial_handoff_grace = (
            float(handoff_grace_sec)
            if handoff_grace_sec is not None
            else float(profile_cfg.get("handoff_grace_sec") or 0.0)
        )
        trial_allow_recovery = (
            bool(allow_stage_recovery)
            if allow_stage_recovery is not None
            else bool(profile_cfg.get("allow_stage_recovery", False))
        )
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

                if swarm_mode:
                    init_trial_repo(ws)
                trial_swarm = _SwarmSummary()

                baseline_protected = _hash_protected_files(ws, meta["protected_globs"])
                meta_repos = list(meta.get("repos") or ())
                baseline_repo_protected = _hash_multi_repo_protected_files(ws, meta_repos) if meta_repos else {}
                leg_records: list[dict[str, Any]] = []
                trial_cost = 0.0
                trial_protected_ok = True
                trial_ws_tainted = False
                trial_infra_error = False
                trial_paused_quota = False
                trial_completed = True
                trial_error: str | None = None
                last_grade: dict[str, Any] | None = None
                prior_elapsed_sec = 0.0

                trial_ckpt_dir = (
                    (Path(checkpoint_dir) / meta["slug"] / f"trial_{trial_idx}")
                    if checkpoint_dir is not None
                    else None
                )
                trial_ckpt_file = (trial_ckpt_dir / "checkpoint.json") if trial_ckpt_dir is not None else None
                completed_stage_indices: set[int] = set()
                saved_legs_by_idx: dict[int, dict[str, Any]] = {}
                restored_before_stage = False

                if resume and trial_ckpt_file is not None and trial_ckpt_file.is_file():
                    ckpt_data = load_checkpoint(trial_ckpt_file)
                    any_resumed_from_checkpoint = True
                    completed_stage_indices = {int(i) for i in ckpt_data.get("completed_stages") or ()}
                    for slg in ckpt_data.get("legs") or ():
                        if isinstance(slg, Mapping) and "stage_index" in slg:
                            saved_legs_by_idx[int(slg["stage_index"])] = dict(slg)
                    prior_elapsed_sec = float(ckpt_data.get("elapsed_sec") or 0.0)
                    trial_cost = float(ckpt_data.get("trial_cost") or 0.0)
                    cumulative_spend_usd += trial_cost
                    if isinstance(ckpt_data.get("baseline_protected"), Mapping):
                        baseline_protected.update(
                            {str(k): str(v) for k, v in ckpt_data["baseline_protected"].items()}
                        )
                    if isinstance(ckpt_data.get("baseline_repo_protected"), Mapping):
                        for rk, rv in ckpt_data["baseline_repo_protected"].items():
                            if isinstance(rv, Mapping):
                                baseline_repo_protected.setdefault(str(rk), {}).update(
                                    {str(k): str(v) for k, v in rv.items()}
                                )
                    if isinstance(ckpt_data.get("last_grade"), Mapping):
                        last_grade = dict(ckpt_data["last_grade"])

                for st_idx, (st, spec) in enumerate(zip(meta["stages"], resolved_specs)):
                    if trial_ws_tainted or trial_infra_error or trial_paused_quota:
                        trial_completed = False
                        break
                    if st_idx in completed_stage_indices and st_idx in saved_legs_by_idx:
                        saved_leg = dict(saved_legs_by_idx[st_idx])
                        saved_leg.pop("stage_index", None)
                        leg_records.append(saved_leg)
                        continue
                    if (
                        resume
                        and not restored_before_stage
                        and trial_ckpt_dir is not None
                        and st_idx > 0
                        and (st_idx - 1) in completed_stage_indices
                    ):
                        prev_tar = trial_ckpt_dir / f"stage_{st_idx - 1}_handoff.tar"
                        restore_workspace_tar(ws, prev_tar)
                        _ensure_posix_readable(ws)
                        restored_before_stage = True
                    ephemeral_deleted = _apply_ephemeral_cleanup(ws, st.get("ephemeral_cleanup"))
                    if st.get("inject_dir"):
                        _copy_inject_dir(suite_dir / st["inject_dir"], ws)
                        for p_rel, p_hash in _hash_protected_files(ws, meta["protected_globs"]).items():
                            baseline_protected.setdefault(p_rel, p_hash)
                        if meta_repos:
                            for rk, rv in _hash_multi_repo_protected_files(ws, meta_repos).items():
                                dst_map = baseline_repo_protected.setdefault(rk, {})
                                for p_rel, p_hash in rv.items():
                                    dst_map.setdefault(p_rel, p_hash)

                    leg_t0 = time.monotonic()
                    elapsed_trial = prior_elapsed_sec + (leg_t0 - t0)
                    if stage_timeout_sec is not None:
                        base_stage_cap = float(stage_timeout_sec)
                    elif profile_cfg.get("stage_timeout_max_sec") is not None:
                        base_stage_cap = float(profile_cfg["stage_timeout_max_sec"])
                    elif profile_cfg.get("stage_timeout_sec") is not None:
                        base_stage_cap = float(profile_cfg["stage_timeout_sec"])
                    elif profile is not None and st.get("timeout_sec") is not None:
                        base_stage_cap = float(st["timeout_sec"])
                    else:
                        base_stage_cap = 300.0

                    chain_remaining: float | None = None
                    if trial_chain_timeout is not None:
                        chain_remaining = max(0.0, trial_chain_timeout - elapsed_trial)
                        effective_leg_timeout = min(base_stage_cap, chain_remaining) if chain_remaining > 0.0 else 0.0
                        effective_grace = (
                            min(trial_handoff_grace, max(0.0, effective_leg_timeout - 1.0))
                            if effective_leg_timeout > 1.0
                            else 0.0
                        )
                    else:
                        effective_leg_timeout = base_stage_cap
                        effective_grace = trial_handoff_grace

                    remaining = max(0.0, max_budget_usd - cumulative_spend_usd) if max_budget_usd is not None else None
                    fanout_workers = _fanout_worker_count(st) if swarm_mode else 1
                    swarm_record: dict[str, Any] | None = None
                    stage_base_sha: str | None = None
                    stage_git_error: str | None = None
                    if swarm_mode:
                        try:
                            stage_base_sha = commit_stage_state(ws, f"relay: before stage {st['id']}")
                        except (OSError, SwarmGitError) as exc:
                            stage_git_error = sanitize_public_error(f"swarm_git_error: {exc}")

                    if chain_remaining is not None and chain_remaining <= 0.0:
                        outcome = _new_outcome(driver)
                        outcome.fail(
                            "CHAIN_TIMEOUT",
                            f"Chain timeout budget exhausted ({trial_chain_timeout:g}s).",
                        )
                    elif stage_git_error is not None:
                        outcome = _new_outcome(driver)
                        outcome.fail("SWARM_GIT_ERROR", stage_git_error)
                    elif driver in _LIVE_API_DRIVERS and (
                        budget_exhausted or (remaining is not None and remaining <= 0.0)
                    ):
                        outcome = _StageOutcome(
                            cost_source="budget_halted", accounting_complete=False, budget_halted=True
                        )
                        outcome.fail(
                            "BUDGET_EXCEEDED",
                            f"Budget cap exhausted (spend=${cumulative_spend_usd:.6f}, max_budget_usd=${max_budget_usd:.6f})."
                            if max_budget_usd is not None
                            else "Budget cap exhausted.",
                        )
                    elif fanout_workers >= 2:
                        assert stage_base_sha is not None
                        outcome, swarm_record = _run_swarm_stage(
                            driver_ctx,
                            stage=st,
                            stage_index=st_idx,
                            requested_model=resolved_stage_models[st_idx],
                            spec=spec,
                            suite_dir=suite_dir,
                            workspace=ws,
                            base_sha=stage_base_sha,
                            worker_count=fanout_workers,
                            protected_globs=meta["protected_globs"],
                            baseline_protected=baseline_protected,
                            remaining_budget_usd=remaining,
                        )
                    else:
                        outcome = _run_driver_stage(
                            driver_ctx,
                            stage=st,
                            spec=spec,
                            suite_dir=suite_dir,
                            workspace=ws,
                            instruction_path=suite_dir / st["instruction"],
                            protected_globs=(
                                [*meta["protected_globs"], *GIT_METADATA_GLOBS]
                                if swarm_mode
                                else meta["protected_globs"]
                            ),
                            remaining_budget_usd=remaining,
                            artifact_prefix=Path(
                                "artifacts", run_id, f"task-{task_index}",
                                f"trial-{trial_idx + 1}", f"stage-{st_idx + 1}",
                            ),
                            stage_timeout_override=effective_leg_timeout,
                            handoff_grace_override=effective_grace,
                            handoff_path_override=meta["handoff_path"],
                        )

                    stage_ok = outcome.ok
                    stage_error = outcome.error
                    stage_error_code = outcome.error_code
                    if (
                        not stage_ok
                        and trial_ckpt_dir is not None
                        and trial_ckpt_file is not None
                        and is_quota_error(stage_error_code, stage_error)
                    ):
                        trial_paused_quota = True
                        any_paused_quota = True
                        trial_completed = False
                        all_stages_executed_ok = False
                        if not trial_error:
                            trial_error = stage_error
                        total_prompt_tokens += int(outcome.prompt_tokens or 0)
                        total_completion_tokens += int(outcome.completion_tokens or 0)
                        cumulative_spend_usd += float(outcome.cost_usd or 0.0)
                        trial_cost += float(outcome.cost_usd or 0.0)
                        if not outcome.workspace_tainted:
                            save_workspace_tar(ws, trial_ckpt_dir / f"stage_{st_idx}_paused.tar")
                        save_checkpoint_atomic(
                            trial_ckpt_file,
                            {
                                "slug": meta["slug"],
                                "trial_index": trial_idx,
                                "status": "PAUSED_QUOTA",
                                "paused_stage": st_idx,
                                "paused_stage_id": st["id"],
                                "paused_reason": sanitize_public_error(stage_error or "quota_exhausted"),
                                "completed_stages": sorted(completed_stage_indices),
                                "legs": [
                                    {"stage_index": i, **lg}
                                    for i, lg in enumerate(leg_records)
                                ],
                                "elapsed_sec": round(prior_elapsed_sec + (time.monotonic() - t0), 3),
                                "trial_cost": round(trial_cost, 6),
                                "baseline_protected": baseline_protected,
                                "baseline_repo_protected": baseline_repo_protected,
                                "last_grade": last_grade,
                            },
                        )
                        break
                    if not stage_ok:
                        all_stages_executed_ok = False
                    if outcome.workspace_tainted:
                        trial_ws_tainted = True
                    if outcome.infrastructure_error:
                        trial_infra_error = True
                    if outcome.budget_halted:
                        budget_exhausted = True
                        trial_completed = False
                    total_prompt_tokens += int(outcome.prompt_tokens or 0)
                    total_completion_tokens += int(outcome.completion_tokens or 0)
                    cumulative_spend_usd += float(outcome.cost_usd or 0.0)
                    if max_budget_usd is not None and (
                        cumulative_spend_usd >= max_budget_usd or not outcome.cost_complete
                    ):
                        # Refuse further paid calls under a hard cap when provider omitted cost/usage
                        budget_exhausted = True
                    if not outcome.accounting_complete:
                        all_accounting_complete = False

                    stage_protected_ok = outcome.protected_files_intact
                    try:
                        validate_directory_tree(ws, label=f"eval workspace {meta['slug']}", ignore_cache=True)
                        if swarm_mode:
                            reject_git_metadata(ws)
                    except (ValueError, SwarmGitError) as exc:
                        stage_protected_ok = False
                        trial_ws_tainted = True
                        stage_ok = False
                        stage_error = sanitize_public_error(f"workspace_safety_violation: {exc}")
                        stage_error_code = "WORKSPACE_SAFETY_VIOLATION"
                        all_stages_executed_ok = False

                    if not trial_ws_tainted:
                        after_protected = _hash_protected_files(ws, meta["protected_globs"])
                        after_repo_protected = (
                            _hash_multi_repo_protected_files(ws, meta_repos) if meta_repos else {}
                        )
                        if after_protected != baseline_protected or after_repo_protected != baseline_repo_protected:
                            stage_protected_ok = False
                            stage_ok = False
                            stage_error = "protected_files_modified"
                            stage_error_code = "PROTECTED_FILE_VIOLATION"
                            all_stages_executed_ok = False

                    if not stage_protected_ok:
                        trial_protected_ok = False
                        all_protected_files_intact = False

                    identity = verify_leg_identity(
                        requested_model=resolved_stage_models[st_idx],
                        resolved_model=spec.model_id,
                        returned_model=outcome.returned_model,
                        driver=driver,
                        exact_model_id=(harness_spec is not None),
                    )
                    if not identity.identity_verified:
                        all_identities_verified = False

                    if trial_ws_tainted or trial_infra_error:
                        grade = {
                            "score": None,
                            "passed_tests": 0,
                            "total_tests": 0,
                            "all_passed": False,
                            "harness_ok": False,
                            "status": STATUS_INVALID_RESULT if trial_ws_tainted else STATUS_INFRASTRUCTURE_ERROR,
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
                        after_grade_repo_protected = (
                            _hash_multi_repo_protected_files(ws, meta_repos) if meta_repos else {}
                        )
                        if (
                            _hash_protected_files(ws, meta["protected_globs"]) != baseline_protected
                            or after_grade_repo_protected != baseline_repo_protected
                        ):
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

                    if swarm_record is not None:
                        if swarm_record["text_merge_clean"] and stage_protected_ok and not trial_ws_tainted:
                            swarm_record["semantic_merge_score"] = grade["score"] if grader_ok else None
                        trial_swarm.add_stage(swarm_record)
                        run_swarm.add_stage(swarm_record)

                    numeric_leg_cost = float(outcome.cost_usd) if outcome.cost_usd is not None else 0.0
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
                            **({"ephemeral_deleted": ephemeral_deleted} if ephemeral_deleted else {}),
                            "stage_timeout_sec": round(effective_leg_timeout, 3),
                            **({} if chain_remaining is None else {"chain_remaining_sec": round(chain_remaining, 3)}),
                            **({"handoff_yielded": True} if outcome.handoff_yielded else {}),
                            **({"grace_used": True} if outcome.grace_used else {}),
                            **(
                                {"stumped_handoff": True}
                                if (not stage_ok and not trial_ws_tainted and not trial_infra_error and st_idx < len(meta["stages"]) - 1)
                                else {}
                            ),
                            "cost_usd": None if harness_spec is not None and outcome.cost_usd is None else round(numeric_leg_cost, 6),
                            **({} if outcome.cost_millicents is None else {"cost_millicents": outcome.cost_millicents}),
                            "cost_source": outcome.cost_source,
                            "accounting_complete": outcome.accounting_complete,
                            "prompt_tokens": outcome.prompt_tokens,
                            "completion_tokens": outcome.completion_tokens,
                            "total_tokens": outcome.total_tokens,
                            **_leg_duration_fields(time.monotonic() - leg_t0),
                            **({"swarm": swarm_record} if swarm_record is not None else {}),
                            **({"harness": outcome.harness_record} if outcome.harness_record is not None else {}),
                            **({"error": stage_error, "error_code": stage_error_code} if stage_error else {}),
                        }
                    )

                    if trial_ckpt_dir is not None and trial_ckpt_file is not None and not trial_ws_tainted:
                        save_workspace_tar(ws, trial_ckpt_dir / f"stage_{st_idx}_handoff.tar")
                        completed_stage_indices.add(st_idx)
                        save_checkpoint_atomic(
                            trial_ckpt_file,
                            {
                                "slug": meta["slug"],
                                "trial_index": trial_idx,
                                "status": "COMPLETED" if st_idx == len(meta["stages"]) - 1 else "IN_PROGRESS",
                                "paused_stage": None,
                                "paused_reason": None,
                                "completed_stages": sorted(completed_stage_indices),
                                "legs": [
                                    {"stage_index": i, **lg}
                                    for i, lg in enumerate(leg_records)
                                ],
                                "elapsed_sec": round(prior_elapsed_sec + (time.monotonic() - t0), 3),
                                "trial_cost": round(trial_cost, 6),
                                "baseline_protected": baseline_protected,
                                "baseline_repo_protected": baseline_repo_protected,
                                "last_grade": last_grade,
                            },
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
                strict_all_legs_pass = (
                    trial_graders_ok
                    and trial_stages_ok
                    and trial_protected_ok
                    and final_all_passed
                    and final_score >= 1.0 - 1e-9
                )
                raw_final_grade_score = (
                    float(last_grade["score"])
                    if (trial_clean_for_score and last_grade and last_grade.get("score") is not None)
                    else 0.0
                )
                chain_recovery_pass = bool(
                    trial_clean_for_score
                    and last_grade
                    and last_grade.get("all_passed")
                    and raw_final_grade_score >= 1.0 - 1e-9
                )
                recovered_from_stump = bool(chain_recovery_pass and not strict_all_legs_pass)
                trial_status = (
                    "PAUSED_QUOTA"
                    if trial_paused_quota
                    else (
                        STATUS_INFRASTRUCTURE_ERROR
                        if not trial_graders_ok
                        else (
                            STATUS_PASS
                            if strict_all_legs_pass
                            else (
                                "RECOVERED_PASS"
                                if (trial_allow_recovery and recovered_from_stump)
                                else STATUS_CANDIDATE_FAILURE
                            )
                        )
                    )
                )
                trial_rec: dict[str, Any] = {
                    "trial_index": trial_idx,
                    "final_score": 0.0 if trial_paused_quota else final_score,
                    "recovery_final_score": 0.0 if trial_paused_quota else raw_final_grade_score,
                    "grader_ok": False if trial_paused_quota else trial_graders_ok,
                    "protected_files_intact": trial_protected_ok,
                    "status": trial_status,
                    "passed": False if trial_paused_quota else strict_all_legs_pass,
                    "strict_all_legs_pass": False if trial_paused_quota else strict_all_legs_pass,
                    "chain_recovery_pass": False if trial_paused_quota else chain_recovery_pass,
                    "recovered_from_stump": False if trial_paused_quota else recovered_from_stump,
                    "cost_usd": round(trial_cost, 6),
                    "duration_sec": round(prior_elapsed_sec + (time.monotonic() - t0), 3),
                    "legs": leg_records,
                    **(trial_swarm.to_dict() if swarm_mode else {}),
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
    observed_worker_sandbox = {
        "cli": "host", "openrouter": "openrouter_api", "openai-compat": "openai_compat_api",
    }.get(driver, "host" if harness_spec is not None else sandbox)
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
    all_trials_flat = [t for r in task_results for t in r["trials"]]
    rec_passes = sum(1 for t in all_trials_flat if is_recovery_pass(t))
    overall["chain_recovery_passes"] = rec_passes
    overall["chain_recovery_pass_rate"] = round(rec_passes / float(len(all_trials_flat)), 4) if all_trials_flat else 0.0
    overall["recovered_from_stump_count"] = sum(1 for t in all_trials_flat if bool(t.get("recovered_from_stump")))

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
        "topology_actual": topology,
        "hard_context_reset": True,
        "profile": profile,
        "chain_timeout_sec": chain_timeout_sec if chain_timeout_sec is not None else (
            float(default_profile_cfg["chain_timeout_sec"]) if default_profile_cfg and default_profile_cfg.get("chain_timeout_sec") is not None else None
        ),
        "stage_timeout_sec": eff_stage_timeout,
        "handoff_grace_sec": eff_handoff_grace,
        "allow_stage_recovery": (
            bool(allow_stage_recovery)
            if allow_stage_recovery is not None
            else (bool(default_profile_cfg.get("allow_stage_recovery", False)) if default_profile_cfg else False)
        ),
        "all_packaged_suites": all_packaged_suites,
        "all_stages_executed_ok": all_stages_executed_ok,
        "all_protected_files_intact": all_protected_files_intact,
        "all_identities_verified": all_identities_verified,
        "accounting_complete": all_accounting_complete,
        "catalog_preflight_checked": preflight_checked,
        "max_budget_usd": max_budget_usd,
        "total_spend_usd": round(cumulative_spend_usd, 6),
        "budget_exhausted": budget_exhausted,
        "status": "PAUSED_QUOTA" if any_paused_quota else "COMPLETED",
        "paused_quota": any_paused_quota,
        "resumed_from_checkpoint": any_resumed_from_checkpoint,
        "total_prompt_tokens": total_prompt_tokens,
        "total_completion_tokens": total_completion_tokens,
        "provenance": provenance,
        "leaderboard_eligible": leaderboard_eligible,
        **(run_swarm.to_dict() if swarm_mode else {}),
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

    report = {
        "spec_version": RELAY_SPEC_VERSION,
        "verifier_version": RELAY_VERIFIER_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "execution": execution_contract,
        "overall": overall,
        "tasks": task_results,
        "receipt_sha256": receipt_sha,
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        temp_report = out_dir / f".{run_id}.json.tmp"
        try:
            temp_report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            temp_report.replace(out_dir / "run_report.json")
        finally:
            temp_report.unlink(missing_ok=True)
    return report
