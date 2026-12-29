"""Real-git tests for `--topology swarm_worktree` fan-out, merge scoring, and cleanup."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tbench_relay import eval as relay_eval, worktree as relay_worktree
from tbench_relay.cli import main as cli_main
from tbench_relay.eval import _render_cli_args, _split_windows_command_line, run_evaluation
from tbench_relay.metrics import is_clean_pass, is_trial_valid
from tbench_relay.providers.openrouter import OpenRouterError, matches_protected_glob, stage_prompts
from tbench_relay.suite_validation import validate_directory_tree
from tbench_relay.worktree import (
    GIT_METADATA_GLOBS,
    INTEGRATION_BRANCH,
    SwarmGitError,
    SwarmRollbackError,
    SwarmWorker,
    SwarmWorktreeManager,
    commit_stage_state,
    controller_git_dir,
    init_trial_repo,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")

APP = "def price():\n    return 2\n\n\nMARKER = 1\n\n\ndef total():\n    return price() * 10\n"
CHECKS = (
    "import pathlib, unittest\n"
    "import app\n"
    "class T(unittest.TestCase):\n"
    "    def test_total(self):\n"
    "        self.assertEqual(app.total(), 20)\n"
    "    def test_marker(self):\n"
    "        self.assertEqual(app.MARKER, 1)\n"
    "    def test_report(self):\n"
    "        if pathlib.Path('report.py').exists():\n"
    "            import report\n"
    "            self.assertEqual(report.line(), 2)\n"
    "    def test_app_exists(self):\n"
    "        self.assertTrue(pathlib.Path('app.py').exists())\n"
)

Edit = Callable[[SwarmWorker], Any]


def _git_out(workspace: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=workspace, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout


def _repo_out(workspace: Path, *args: str) -> str:
    return _git_out(workspace, f"--git-dir={controller_git_dir(workspace)}", f"--work-tree={workspace}", *args)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    _write(path, text.replace(old, new))


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "trial"
    _write(ws / "src" / "app.py", APP)
    _write(ws / "config" / "spec.json", "{}\n")
    return ws


@pytest.fixture
def suite(tmp_path: Path) -> Path:
    root = tmp_path / "fanout-suite"
    _write(root / "environment" / "workspace" / "app.py", APP)
    _write(root / "environment" / "workspace" / "config" / "spec.json", "{}\n")
    _write(root / "stages" / "01" / "instruction.md", "Keep `total()` equal to 20.\n")
    _write(root / "stages" / "01" / "solve.py", "")
    _write(root / "stages" / "01" / "test_stage_01.py", CHECKS)
    _write(
        root / "task.toml",
        'schema_version = "relay-0.1"\n'
        "[environment]\n"
        'protected_globs = ["config/spec.json"]\n'
        "[relay]\n"
        'default_chain = ["openai/gpt-5.4"]\n'
        "[[relay.stages]]\n"
        'id = "01-fanout"\n'
        "parallel_workers = 2\n"
        'instruction = "stages/01/instruction.md"\n'
        'solution = "stages/01/solve.py"\n'
        'verifier = "stages/01/test_stage_01.py"\n',
    )
    return root


def _eval_with_edits(monkeypatch: pytest.MonkeyPatch, suite: Path, edit: Edit, *, trials: int = 1) -> dict[str, Any]:
    monkeypatch.setattr(relay_eval, "_run_swarm_worker", lambda *, worker, **_: edit(worker))
    return run_evaluation(suite_selectors=[str(suite)], driver="nop", topology="swarm_worktree", trials=trials)


def _only_leg(report: dict[str, Any]) -> dict[str, Any]:
    (task,) = report["tasks"]
    (trial,) = task["trials"]
    (leg,) = trial["legs"]
    return leg


def _assert_clean_repo(ws: Path) -> None:
    assert _repo_out(ws, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert _repo_out(ws, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() == [INTEGRATION_BRANCH]
    assert _repo_out(ws, "symbolic-ref", "--short", "HEAD").strip() == INTEGRATION_BRANCH
    assert not (controller_git_dir(ws) / "MERGE_HEAD").exists()
    assert _repo_out(ws, "status", "--porcelain") == ""
    assert not os.path.lexists(ws / ".git")
    assert not list(ws.parent.glob("relay_swarm_*"))


def _assert_clean_telemetry(swarm: dict[str, Any], workers: int = 2) -> None:
    assert swarm["worktrees_spawned"] == swarm["worktrees_removed"] == workers
    assert swarm["branches_created"] == swarm["branches_deleted"] == workers
    assert swarm["remaining_worker_worktrees"] == 0
    assert swarm["remaining_worker_branches"] == 0
    assert swarm["cleanup_deterministic"] is True


def _use_host_git_config(monkeypatch: pytest.MonkeyPatch, home: Path, text: str) -> None:
    _write(home / ".gitconfig", text)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)


def _fan_out(ws: Path, edit: Edit, *, workers: int = 2, globs: tuple[str, ...] = ()) -> SwarmWorktreeManager:
    manager = SwarmWorktreeManager(
        ws, base_sha=init_trial_repo(ws), worker_count=workers, protected_globs=globs
    )
    with manager:
        manager.run(edit)
        manager.merge()
    return manager


def test_oracle_end_to_end_scores_full_with_clean_merge() -> None:
    report = run_evaluation(
        suite_selectors=["antigravity-moe-swarm"], driver="oracle", topology="swarm_worktree"
    )
    execution = report["execution"]
    assert execution["topology_actual"] == "swarm_worktree"
    assert execution["swarm_fanout_stages"] == 1
    assert execution["merge_conflicts_total"] == 0
    assert execution["semantic_merge_scores"] == [1.0]
    assert execution["cleanup_deterministic"] is True
    assert execution["provenance"] == "calibration"
    assert execution["leaderboard_eligible"] is False

    (trial,) = report["tasks"][0]["trials"]
    assert trial["final_score"] == 1.0
    assert is_trial_valid(trial) and is_clean_pass(trial)
    assert [("swarm" in leg) for leg in trial["legs"]] == [False, True, False]
    swarm = trial["legs"][1]["swarm"]
    assert swarm["text_merge_clean"] is True
    assert swarm["merge_conflicts"] == 0
    assert swarm["conflicted_files"] == []
    assert swarm["semantic_merge_score"] == 1.0
    assert swarm["worker_concurrency"] == 2
    assert [w["merge_status"] for w in swarm["workers"]] == ["merged", "merged"]
    assert all(w["changed_files"] == ["HANDOFF.md", "moe_router.py"] for w in swarm["workers"])
    _assert_clean_telemetry(swarm)


def test_swarm_oracle_grades_every_leg_like_sequential() -> None:
    legs = {}
    for topology in ("sequential", "swarm_worktree"):
        report = run_evaluation(suite_selectors=["antigravity-moe-swarm"], driver="oracle", topology=topology)
        legs[topology] = [
            {k: v for k, v in leg.items() if k not in {"swarm", "duration_sec", "duration_ms"}}
            for leg in report["tasks"][0]["trials"][0]["legs"]
        ]
        assert ("merge_conflicts_total" in report["execution"]) is (topology == "swarm_worktree")
    assert legs["swarm_worktree"] == legs["sequential"]


def test_nop_end_to_end_scores_zero_and_cleans_up() -> None:
    report = run_evaluation(suite_selectors=["antigravity-moe-swarm"], driver="nop", topology="swarm_worktree")
    (trial,) = report["tasks"][0]["trials"]
    assert trial["final_score"] == 0.0
    assert trial["cleanup_deterministic"] is True
    swarm = trial["legs"][1]["swarm"]
    assert [w["merge_status"] for w in swarm["workers"]] == ["no_changes", "no_changes"]
    assert swarm["merged_sha"] == swarm["base_sha"]
    _assert_clean_telemetry(swarm)


def test_workers_overlap_in_time_and_their_separate_edits_all_merge(workspace: Path) -> None:
    barrier = threading.Barrier(3, timeout=60)
    original = (workspace / "src" / "app.py").read_bytes()
    seen: dict[int, list[str]] = {}

    def edit(worker: SwarmWorker) -> None:
        assert workspace.resolve() not in worker.path.parents
        assert (worker.path / "src" / "app.py").read_bytes() == original
        _write(worker.path / f"mod_{worker.index}.py", f"VALUE = {worker.index}\n")
        barrier.wait()
        seen[worker.index] = sorted(p.name for p in worker.path.glob("mod_*.py"))
        barrier.wait()

    manager = _fan_out(workspace, edit, workers=3)
    assert seen == {i: [f"mod_{i}.py"] for i in (1, 2, 3)}
    assert manager.text_merge_clean is True
    for index in (1, 2, 3):
        assert (workspace / f"mod_{index}.py").read_text(encoding="utf-8") == f"VALUE = {index}\n"
    subjects = _repo_out(workspace, "log", "--first-parent", "--format=%s", INTEGRATION_BRANCH).splitlines()
    assert ["worker-03" in subjects[0], "worker-02" in subjects[1], "worker-01" in subjects[2]] == [True] * 3
    _assert_clean_telemetry(manager.telemetry(), workers=3)
    _assert_clean_repo(workspace)


def test_non_overlapping_edits_in_eval_score_full(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 1:
            _replace(worker.path / "app.py", "return 2", "return 1 + 1")
        else:
            _replace(worker.path / "app.py", "price() * 10", "10 * price()")

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["score"] == 1.0 and leg["stage_ok"] is True
    assert leg["swarm"]["text_merge_clean"] is True
    assert leg["swarm"]["semantic_merge_score"] == 1.0
    assert is_clean_pass(report["tasks"][0]["trials"][0])
    _assert_clean_telemetry(leg["swarm"])


def test_text_conflict_is_recorded_aborted_and_later_branches_still_merge(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index < 3:
            _replace(worker.path / "src" / "app.py", "return 2", f"return {worker.index}00")
        else:
            _write(worker.path / "extra.py", "x = 1\n")

    manager = _fan_out(workspace, edit, workers=3)
    assert manager.text_merge_clean is False
    assert manager.merge_conflicts == 1
    assert manager.conflicted_files == ["src/app.py"]
    assert [run.merge_status for run in manager.runs] == ["merged", "conflict", "merged"]
    assert "return 100" in (workspace / "src" / "app.py").read_text(encoding="utf-8")
    assert "<<<<<<<" not in (workspace / "src" / "app.py").read_text(encoding="utf-8")
    assert (workspace / "extra.py").is_file()
    _assert_clean_telemetry(manager.telemetry(), workers=3)
    _assert_clean_repo(workspace)


def test_attributes_and_host_config_cannot_hide_a_conflict(
    monkeypatch: pytest.MonkeyPatch, workspace: Path, tmp_path: Path
) -> None:
    _use_host_git_config(monkeypatch, tmp_path / "home", "[merge]\n\tdefault = union\n")

    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / ".gitattributes", "* merge=union\n")
        _replace(worker.path / "src" / "app.py", "return 2", f"return {worker.index}00")

    assert _fan_out(workspace, edit).conflicted_files == ["src/app.py"]


def test_text_conflict_fails_the_stage_with_merge_conflict(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        _replace(worker.path / "app.py", "return 2", f"return {worker.index}00")

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["error_code"] == "MERGE_CONFLICT"
    assert "app.py" in leg["error"]
    assert leg["score"] == 0.0 and leg["stage_ok"] is False
    assert leg["swarm"]["text_merge_clean"] is False
    assert leg["swarm"]["merge_conflicts"] == 1
    assert leg["swarm"]["conflicted_files"] == ["app.py"]
    assert leg["swarm"]["semantic_merge_score"] == 0.0
    assert report["execution"]["merge_conflicts_total"] == 1
    assert report["execution"]["all_stages_executed_ok"] is False
    assert is_clean_pass(report["tasks"][0]["trials"][0]) is False
    _assert_clean_telemetry(leg["swarm"])


def _rename_price(worker: SwarmWorker) -> None:
    _replace(worker.path / "app.py", "price()", "unit_price()")


def _call_price_from_new_module(worker: SwarmWorker) -> None:
    _write(worker.path / "report.py", "import app\n\n\ndef line():\n    return app.price()\n")


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        ({1: _rename_price}, 1.0),
        ({2: _call_price_from_new_module}, 1.0),
        ({1: _rename_price, 2: _call_price_from_new_module}, 0.75),
    ],
)
def test_semantic_collision_only_appears_after_a_clean_text_merge(
    monkeypatch: pytest.MonkeyPatch, suite: Path, edits: dict[int, Edit], expected: float
) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index in edits:
            edits[worker.index](worker)

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["stage_ok"] is True
    assert leg["swarm"]["text_merge_clean"] is True
    assert leg["swarm"]["merge_conflicts"] == 0
    assert leg["swarm"]["semantic_merge_score"] == leg["score"] == expected
    assert is_trial_valid(report["tasks"][0]["trials"][0]) is True
    assert is_clean_pass(report["tasks"][0]["trials"][0]) is (expected == 1.0)
    _assert_clean_telemetry(leg["swarm"])


def _raise(worker: SwarmWorker) -> None:
    raise RuntimeError("boom")


def _tamper_protected(worker: SwarmWorker) -> None:
    _write(worker.path / "config" / "spec.json", '{"loosened": true}\n')


def _add_symlink(worker: SwarmWorker) -> None:
    (worker.path / "link").symlink_to(worker.path / "app.py")


def _add_nested_repo(worker: SwarmWorker) -> None:
    _write(worker.path / "vendor" / ".git" / "config", "[core]\n")


@pytest.mark.parametrize(
    ("bad_edit", "code", "protected_ok"),
    [
        (_raise, "WORKER_EXCEPTION", True),
        (_tamper_protected, "PROTECTED_FILE_VIOLATION", False),
        pytest.param(
            _add_symlink,
            "WORKSPACE_SAFETY_VIOLATION",
            False,
            marks=pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows"),
        ),
        (_add_nested_repo, "WORKTREE_COMMIT_ERROR", True),
    ],
)
def test_bad_worker_is_excluded_and_cleaned_up(
    monkeypatch: pytest.MonkeyPatch, suite: Path, bad_edit: Edit, code: str, protected_ok: bool
) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 2:
            bad_edit(worker)
        else:
            _write(worker.path / "good.py", "ok = True\n")

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["error_code"] == code
    assert leg["protected_files_intact"] is protected_ok
    assert report["execution"]["all_protected_files_intact"] is protected_ok
    assert leg["score"] == 0.0
    swarm = leg["swarm"]
    assert [w["merge_status"] for w in swarm["workers"]] == ["merged", "excluded"]
    assert swarm["text_merge_clean"] is False
    assert swarm["semantic_merge_score"] == 0.0
    assert is_clean_pass(report["tasks"][0]["trials"][0]) is False
    _assert_clean_telemetry(swarm)


def test_failed_worker_leaves_no_worktree_or_branch(workspace: Path) -> None:
    manager = _fan_out(workspace, _raise)
    assert {run.error_code for run in manager.runs} == {"WORKER_EXCEPTION"}
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_exception_inside_the_manager_still_cleans_up(workspace: Path) -> None:
    manager = SwarmWorktreeManager(workspace, base_sha=init_trial_repo(workspace), worker_count=2)
    with pytest.raises(KeyboardInterrupt), manager:
        raise KeyboardInterrupt
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_failure_while_spawning_removes_the_worktrees_already_made(workspace: Path) -> None:
    base = init_trial_repo(workspace)
    _repo_out(workspace, "branch", "relay-stage-01-worker-02")
    with pytest.raises(SwarmGitError), SwarmWorktreeManager(workspace, base_sha=base, worker_count=2):
        pytest.fail("the second branch name was already taken")
    _assert_clean_repo(workspace)


def test_worker_git_activity_is_normalized_and_cleaned_up(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 1:
            _write(worker.path / "a.py", "a = 1\n")
            _git_out(worker.path, "checkout", "-q", "-b", "side-branch")
            _git_out(worker.path, "add", "-A")
            _git_out(
                worker.path,
                "-c", "user.name=w", "-c", "user.email=w@local", "-c", "commit.gpgsign=false",
                "-c", f"core.hooksPath={worker.path / 'no-hooks'}",
                "commit", "-qm", "own commit",
            )
            _write(worker.path / "b.py", "b = 1\n")
        else:
            _write(worker.path / "c.py", "c = 1\n")

    manager = _fan_out(workspace, edit)
    assert manager.text_merge_clean is True
    assert manager.runs[0].changed_files == ["a.py", "b.py"]
    assert manager.runs[1].changed_files == ["c.py"]
    assert all((workspace / name).is_file() for name in ("a.py", "b.py", "c.py"))
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_write_into_the_integration_checkout_is_detected_and_undone(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 2:
            _write(workspace / "src" / "app.py", "hijacked = True\n")
            _write(workspace / "stray.py", "x = 1\n")

    manager = _fan_out(workspace, edit)
    assert manager.isolation_error is not None
    assert manager.text_merge_clean is False
    assert (workspace / "src" / "app.py").read_text(encoding="utf-8") == APP
    assert not (workspace / "stray.py").exists()
    _assert_clean_repo(workspace)


def test_repeated_trials_reuse_branch_names_without_collisions(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    report = _eval_with_edits(monkeypatch, suite, edit, trials=2)
    swarms = [trial["legs"][0]["swarm"] for trial in report["tasks"][0]["trials"]]
    assert report["execution"]["swarm_fanout_stages"] == 2
    assert report["execution"]["semantic_merge_scores"] == [1.0, 1.0]
    for swarm in swarms:
        _assert_clean_telemetry(swarm)
        for worker in swarm["workers"]:
            worker.pop("duration_sec")
    assert swarms[0] == swarms[1]


def test_ignored_files_survive_and_caches_do_not_conflict(workspace: Path) -> None:
    _write(workspace / ".gitignore", "*.db\n")

    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / f"state_{worker.index}.db", "rows\n")
        _write(worker.path / "src" / "__pycache__" / "app.pyc", f"cache {worker.index}\n")

    manager = _fan_out(workspace, edit)
    assert manager.text_merge_clean is True
    assert [run.changed_files for run in manager.runs] == [["state_1.db"], ["state_2.db"]]
    assert (workspace / "state_1.db").is_file() and (workspace / "state_2.db").is_file()


def test_commit_stage_state_is_byte_exact_and_ignores_host_git_config(
    monkeypatch: pytest.MonkeyPatch, workspace: Path, tmp_path: Path
) -> None:
    hooks = tmp_path / "hooks"
    _write(hooks / "pre-commit", "#!/bin/sh\nexit 1\n")
    _write(hooks / "commit-msg", "#!/bin/sh\nexit 1\n")
    for hook in hooks.iterdir():
        hook.chmod(0o755)
    _use_host_git_config(
        monkeypatch,
        tmp_path / "home",
        f"[core]\n\tautocrlf = true\n\thooksPath = {hooks.as_posix()}\n[commit]\n\tgpgsign = true\n",
    )
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    crlf = b"one\r\ntwo\r\nthree\n"
    (workspace / "crlf.txt").write_bytes(crlf)
    base = init_trial_repo(workspace)
    assert commit_stage_state(workspace, "no change") == base

    checkouts = []
    with SwarmWorktreeManager(workspace, base_sha=base, worker_count=2) as manager:
        manager.run(lambda worker: checkouts.append((worker.path / "crlf.txt").read_bytes()))
    assert checkouts == [crlf, crlf]
    _write(workspace / "new.txt", "new\n")
    assert commit_stage_state(workspace, "stage output") != base


def test_live_fanout_sums_workers_splits_budget_and_scopes_prompts(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    prompts: list[str] = []

    def run_api(cost_for_second: float | None) -> dict[str, Any]:
        prompts.clear()

        def fake_stage(*, model_id: str, instruction_text: str, workspace: Path, **_: Any) -> dict[str, Any]:
            prompts.append(instruction_text)
            second = "[Swarm Worker 2/2 on branch relay-stage-01-worker-02]" in instruction_text
            cost = cost_for_second if second else 0.01
            return {
                "returned_model": model_id,
                "cost_usd": cost,
                "cost_source": "provider_reported" if cost is not None else "unknown",
                "accounting_complete": cost is not None,
                "prompt_tokens": 100,
                "completion_tokens": 10,
                "total_tokens": 110,
            }

        monkeypatch.setattr(relay_eval, "_run_openrouter_stage", fake_stage)
        return run_evaluation(
            suite_selectors=[str(suite)],
            driver="openrouter",
            topology="swarm_worktree",
            api_key="test-key",
            max_budget_usd=1.0,
        )

    report = run_api(0.02)
    leg = _only_leg(report)
    assert leg["cost_usd"] == 0.03 and leg["total_tokens"] == 220
    assert leg["accounting_complete"] is True and leg["identity"]["identity_verified"] is True
    assert report["execution"]["total_spend_usd"] == 0.03
    assert report["execution"]["total_prompt_tokens"] == 200
    assert report["execution"]["budget_exhausted"] is False
    assert sorted("Swarm Worker 1/2" in p for p in prompts) == [False, True]

    partial = run_api(None)
    leg = _only_leg(partial)
    assert leg["cost_usd"] == 0.01 and leg["cost_source"] == "mixed"
    assert leg["accounting_complete"] is False
    assert partial["execution"]["accounting_complete"] is False
    assert partial["execution"]["budget_exhausted"] is True


def test_worker_budget_share_and_driver_error(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    shares: list[float] = []

    def fake_worker(*, worker: SwarmWorker, remaining_budget_usd: float, **_: Any) -> None:
        shares.append(remaining_budget_usd)
        raise OpenRouterError("no", error_code="PROVIDER_ERROR")

    monkeypatch.setattr(relay_eval, "_run_swarm_worker", fake_worker)
    monkeypatch.setattr(relay_eval, "_run_openrouter_stage", lambda **_: None)
    report = run_evaluation(
        suite_selectors=[str(suite)],
        driver="openrouter",
        topology="swarm_worktree",
        api_key="test-key",
        max_budget_usd=1.0,
    )
    assert shares == [0.5]
    leg = _only_leg(report)
    assert leg["accounting_complete"] is False and leg["cost_source"] == "mixed"
    assert [w.get("error_code") for w in leg["swarm"]["workers"]] == ["WORKER_EXCEPTION", "BUDGET_EXCEEDED"]
    assert leg["swarm"]["worker_concurrency"] == 1
    assert report["execution"]["budget_exhausted"] is True


def test_cli_driver_runs_each_worker_in_its_own_worktree(suite: Path, tmp_path: Path) -> None:
    script = tmp_path / "agent.py"
    _write(
        script,
        "import pathlib, re, sys\n"
        "text = pathlib.Path(sys.argv[2]).read_text(encoding='utf-8')\n"
        "index = re.search(r'Swarm Worker (\\d)/2', text).group(1)\n"
        "assert 'Keep `total()`' in text\n"
        "pathlib.Path(sys.argv[1], f'by_{index}.py').write_text('x = 1\\n', encoding='utf-8')\n",
    )
    template = f"{sys.executable} {script} {{workspace}} {{instruction}}"
    report = run_evaluation(
        suite_selectors=[str(suite)], driver="cli", topology="swarm_worktree", cli_template=template
    )
    leg = _only_leg(report)
    assert leg["stage_ok"] is True, leg
    assert [w["changed_files"] for w in leg["swarm"]["workers"]] == [["by_1.py"], ["by_2.py"]]
    assert leg["swarm"]["semantic_merge_score"] == 1.0


def test_invalid_worker_count_and_topology_are_rejected(suite: Path) -> None:
    _replace(suite / "task.toml", "parallel_workers = 2", "parallel_workers = 1000")
    with pytest.raises(ValueError, match="parallel_workers"):
        run_evaluation(suite_selectors=[str(suite)], driver="nop", topology="swarm_worktree")
    with pytest.raises(ValueError, match="topology"):
        run_evaluation(suite_selectors=[str(suite)], driver="nop", topology="mesh")


def test_validate_directory_tree_skips_only_the_root_git_entry(workspace: Path) -> None:
    before = validate_directory_tree(workspace)
    init_trial_repo(workspace)
    assert validate_directory_tree(workspace) == before
    _git_out(workspace, "init", "--quiet")
    assert validate_directory_tree(workspace, ignore_git=True) == before
    assert validate_directory_tree(workspace)["files"] > before["files"]
    with pytest.raises(ValueError, match="max file count"):
        validate_directory_tree(workspace, ignore_git=True, max_files=1)
    _write(workspace / "src" / ".git" / "config", "x\n")
    assert validate_directory_tree(workspace, ignore_git=True)["files"] == before["files"] + 1


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_validate_directory_tree_rejects_links_through_git(workspace: Path, tmp_path: Path) -> None:
    _git_out(workspace, "init", "--quiet")
    os.symlink(tmp_path, workspace / ".git" / "escape")
    with pytest.raises(ValueError, match="disallowed"):
        validate_directory_tree(workspace, ignore_git=True)
    shutil.rmtree(workspace / ".git")
    os.symlink(tmp_path, workspace / ".git")
    with pytest.raises(ValueError, match="symlink"):
        validate_directory_tree(workspace, ignore_git=True)


def test_prompts_and_model_writes_stay_out_of_git_metadata(workspace: Path) -> None:
    _git_out(workspace, "init", "--quiet")
    _, prompt = stage_prompts(workspace, "Do it.")
    assert "--- src/app.py ---" in prompt
    assert "--- .git/" not in prompt
    for path in (".git", ".git/config", ".GIT/hooks/pre-commit", "sub/.git/config", "git~1/config"):
        assert any(matches_protected_glob(path, pat) for pat in GIT_METADATA_GLOBS), path
    for path in (".gitignore", ".github/workflows/ci.yml", "src/git.py", ".gitattributes"):
        assert not any(matches_protected_glob(path, pat) for pat in GIT_METADATA_GLOBS), path


def test_cli_reports_swarm_summary(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    args = ["eval", "--suite", "antigravity-moe-swarm", "--driver", "oracle", "--topology", "swarm_worktree"]
    assert cli_main([*args, "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["execution"]["topology_actual"] == "swarm_worktree"
    assert cli_main(args) == 0
    assert "Topology=swarm_worktree  Fan-out Stages=1  Merge Conflicts=0" in capsys.readouterr().out


def _intercept_repo_git(monkeypatch: pytest.MonkeyPatch, intercept: Callable[..., Any]) -> None:
    real = relay_worktree._repo_git

    def patched(workspace: Path, *args: str, ok_codes: Any = (0,)) -> subprocess.CompletedProcess[str]:
        result = intercept(args)
        if isinstance(result, BaseException):
            raise result
        if result is not None:
            return subprocess.CompletedProcess(list(args), result, "", "")
        return real(workspace, *args, ok_codes=ok_codes)

    monkeypatch.setattr(relay_worktree, "_repo_git", patched)


def _record_graded_trees(monkeypatch: pytest.MonkeyPatch, *, fake_pass: bool = False) -> list[dict[str, Any]]:
    graded: list[dict[str, Any]] = []
    real = relay_eval.grade_cumulative_workspace

    def grade(suite_dir: Path, meta: dict[str, Any], workspace: Path, **kwargs: Any) -> dict[str, Any]:
        graded.append(
            {
                "workspace": workspace,
                "sandbox": kwargs["sandbox"],
                "git_entries": sorted(
                    p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.name.casefold() == ".git"
                ),
                "git_dir_inside": workspace.resolve() in controller_git_dir(workspace).parents,
                "git_dir_exists": (controller_git_dir(workspace) / "HEAD").is_file(),
                "merge_in_progress": (controller_git_dir(workspace) / "MERGE_HEAD").exists(),
                "app": (workspace / "app.py").read_text(encoding="utf-8"),
                "protected": relay_eval._hash_protected_files(workspace, meta["protected_globs"]),
            }
        )
        if fake_pass:
            return {
                "score": 1.0,
                "total_tests": 1,
                "passed_tests": 1,
                "all_passed": True,
                "harness_ok": True,
                "status": "PASS",
                "details": [],
            }
        return real(suite_dir, meta, workspace, **kwargs)

    monkeypatch.setattr(relay_eval, "grade_cumulative_workspace", grade)
    return graded


def _conflicting_edit(worker: SwarmWorker) -> None:
    path = worker.path / ("app.py" if (worker.path / "app.py").exists() else "src/app.py")
    _replace(path, "return 2", f"return {worker.index}00")


def _fail_conflict_inspection(args: tuple[str, ...]) -> BaseException | None:
    if args[:3] == ("diff", "--name-only", "--diff-filter=U"):
        return SwarmGitError("conflict inspection failed")
    return None


def test_merge_is_rolled_back_when_conflict_inspection_fails(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    _intercept_repo_git(monkeypatch, _fail_conflict_inspection)
    manager = SwarmWorktreeManager(workspace, base_sha=init_trial_repo(workspace), worker_count=2)
    with pytest.raises(SwarmGitError, match="conflict inspection failed"), manager:
        manager.run(_conflicting_edit)
        manager.merge()
    assert manager.rollback_error is None
    assert [run.merge_status for run in manager.runs] == ["merged", "not_merged"]
    text = (workspace / "src" / "app.py").read_text(encoding="utf-8")
    assert "return 100" in text and "<<<<<<<" not in text
    assert _repo_out(workspace, "rev-parse", "HEAD").strip() == manager.merged_sha
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_failed_merge_is_rolled_back_before_the_leg_is_graded(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    _intercept_repo_git(monkeypatch, _fail_conflict_inspection)
    graded = _record_graded_trees(monkeypatch)
    report = _eval_with_edits(monkeypatch, suite, _conflicting_edit)
    leg = _only_leg(report)
    assert leg["error_code"] == "SWARM_GIT_ERROR"
    assert leg["score"] == 0.0 and leg["stage_ok"] is False
    (tree,) = graded
    assert tree["merge_in_progress"] is False
    assert "return 100" in tree["app"] and "<<<<<<<" not in tree["app"]
    assert leg["grader_ok"] is True
    _assert_clean_telemetry(leg["swarm"])


def test_unrecoverable_merge_fails_the_trial_without_grading(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    def break_rollback(args: tuple[str, ...]) -> BaseException | int | None:
        if args[:2] == ("merge", "--abort"):
            return 1
        if args[0] in {"reset", "clean"}:
            return SwarmGitError("reset refused")
        return None

    _intercept_repo_git(monkeypatch, break_rollback)
    graded = _record_graded_trees(monkeypatch)
    report = _eval_with_edits(monkeypatch, suite, _conflicting_edit)
    leg = _only_leg(report)
    assert graded == []
    assert leg["error_code"] == "MERGE_ROLLBACK_FAILED"
    assert leg["status"] == "INFRASTRUCTURE_ERROR"
    assert leg["grader_ok"] is False and leg["stage_ok"] is False and leg["score"] == 0.0
    assert leg["swarm"]["semantic_merge_score"] == 0.0
    trial = report["tasks"][0]["trials"][0]
    assert trial["status"] == "INFRASTRUCTURE_ERROR" and trial["passed"] is False
    assert trial["final_score"] == 0.0
    assert is_trial_valid(trial) is False
    assert report["execution"]["all_stages_executed_ok"] is False


def test_unrecoverable_merge_raises_a_rollback_error(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> None:
    def break_rollback(args: tuple[str, ...]) -> BaseException | int | None:
        if args[:2] == ("merge", "--abort"):
            return 1
        if args[0] in {"reset", "clean"}:
            return SwarmGitError("reset refused")
        return None

    base = init_trial_repo(workspace)
    _intercept_repo_git(monkeypatch, break_rollback)
    manager = SwarmWorktreeManager(workspace, base_sha=base, worker_count=2)
    with pytest.raises(SwarmRollbackError), manager:
        manager.run(_conflicting_edit)
        manager.merge()
    assert manager.rollback_error is not None
    assert "<<<<<<<" in (workspace / "src" / "app.py").read_text(encoding="utf-8")


def _lock_worktrees(monkeypatch: pytest.MonkeyPatch, *, failures_per_path: int | None) -> threading.Event:
    armed = threading.Event()
    attempts: dict[Path, int] = {}
    real_remove = relay_worktree._remove_path

    def remove_path(path: Path) -> None:
        if armed.is_set() and "relay_swarm_" in path.as_posix():
            attempts[path] = attempts.get(path, 0) + 1
            if failures_per_path is None or attempts[path] <= failures_per_path:
                return
        real_remove(path)

    def refuse_worktree_remove(args: tuple[str, ...]) -> int | None:
        return 1 if armed.is_set() and args[:2] == ("worktree", "remove") else None

    monkeypatch.setattr(relay_worktree, "_remove_path", remove_path)
    monkeypatch.setattr(relay_worktree, "_REMOVE_BACKOFF_SEC", 0.0)
    _intercept_repo_git(monkeypatch, refuse_worktree_remove)
    return armed


def test_unremovable_worktrees_fail_the_leg(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    armed = _lock_worktrees(monkeypatch, failures_per_path=None)

    def edit(worker: SwarmWorker) -> None:
        armed.set()
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    graded = _record_graded_trees(monkeypatch)
    report = _eval_with_edits(monkeypatch, suite, edit)
    armed.clear()
    leg = _only_leg(report)
    swarm = leg["swarm"]
    assert swarm["text_merge_clean"] is True
    assert swarm["cleanup_deterministic"] is False
    assert swarm["worktrees_removed"] == 0
    assert swarm["remaining_worker_worktrees"] == 2 and swarm["remaining_worker_branches"] == 2
    assert leg["error_code"] == "WORKTREE_CLEANUP_FAILED"
    assert leg["stage_ok"] is False and leg["score"] == 0.0
    assert leg["status"] == "INFRASTRUCTURE_ERROR"
    assert graded == []
    trial = report["tasks"][0]["trials"][0]
    assert trial["passed"] is False and trial["final_score"] == 0.0
    assert trial["status"] == "INFRASTRUCTURE_ERROR"
    assert trial["cleanup_deterministic"] is False
    assert is_trial_valid(trial) is False and is_clean_pass(trial) is False
    assert report["execution"]["cleanup_deterministic"] is False
    assert report["execution"]["all_stages_executed_ok"] is False


def test_transient_removal_failures_are_retried_until_clean(
    monkeypatch: pytest.MonkeyPatch, workspace: Path
) -> None:
    armed = _lock_worktrees(monkeypatch, failures_per_path=2)

    def edit(worker: SwarmWorker) -> None:
        armed.set()
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    manager = _fan_out(workspace, edit)
    assert manager.text_merge_clean is True
    assert manager.cleanup_error is None
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_protect_everything_glob_accepts_unchanged_workers(workspace: Path) -> None:
    manager = _fan_out(workspace, lambda worker: None, globs=("*",))
    assert [run.protected_files_intact for run in manager.runs] == [True, True]
    assert [run.merge_status for run in manager.runs] == ["no_changes", "no_changes"]
    assert [run.error_code for run in manager.runs] == [None, None]
    assert manager.text_merge_clean is True


def test_protect_everything_glob_still_catches_a_changed_file(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 2:
            _write(worker.path / "src" / "app.py", "tampered = True\n")

    manager = _fan_out(workspace, edit, globs=("*",))
    assert [run.error_code for run in manager.runs] == [None, "PROTECTED_FILE_VIOLATION"]
    assert [run.protected_files_intact for run in manager.runs] == [True, False]


def test_protect_everything_glob_in_eval_scores_unchanged_workers(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    _replace(suite / "task.toml", 'protected_globs = ["config/spec.json"]', 'protected_globs = ["*"]')
    report = _eval_with_edits(monkeypatch, suite, lambda worker: None)
    leg = _only_leg(report)
    assert "error_code" not in leg
    assert leg["protected_files_intact"] is True and leg["stage_ok"] is True
    assert leg["score"] == 1.0
    assert all(w["protected_files_intact"] for w in leg["swarm"]["workers"])
    assert report["execution"]["all_protected_files_intact"] is True


def test_verifier_sees_a_workspace_without_git_metadata(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    _write(
        suite / "stages" / "01" / "test_stage_01.py",
        CHECKS
        + "    def test_plain_workspace(self):\n"
        + "        self.assertEqual([p.name for p in pathlib.Path('.').rglob('*') if p.name.lower() == '.git'], [])\n"
        + "        self.assertFalse(pathlib.Path('.git').exists())\n",
    )

    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["passed_tests"] == leg["total_tests"] == 5
    assert leg["score"] == 1.0 and leg["swarm"]["semantic_merge_score"] == 1.0


@pytest.mark.parametrize("sandbox", ["local", "docker"])
def test_graded_tree_is_the_hashed_tree_and_holds_no_git_metadata(
    monkeypatch: pytest.MonkeyPatch, suite: Path, sandbox: str
) -> None:
    graded = _record_graded_trees(monkeypatch, fake_pass=True)

    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    monkeypatch.setattr(relay_eval, "_run_swarm_worker", lambda *, worker, **_: edit(worker))
    report = run_evaluation(
        suite_selectors=[str(suite)], driver="nop", topology="swarm_worktree", sandbox=sandbox
    )
    (tree,) = graded
    assert tree["sandbox"] == sandbox
    assert tree["git_entries"] == []
    assert tree["git_dir_inside"] is False
    assert tree["merge_in_progress"] is False
    assert sorted(tree["protected"]) == ["config/spec.json"]
    assert tree["git_dir_exists"] is True
    leg = _only_leg(report)
    assert leg["score"] == 1.0 and leg["protected_files_intact"] is True


def test_git_metadata_left_in_the_integration_workspace_is_rejected(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    _replace(suite / "task.toml", "parallel_workers = 2\n", "")
    script = suite / "stages" / "01" / "solve.py"
    _write(
        script,
        "import pathlib, sys\n"
        "root = pathlib.Path(sys.argv[1], '.git')\n"
        "root.mkdir()\n"
        "(root / 'HEAD').write_text('ref: refs/heads/main\\n', encoding='utf-8')\n",
    )
    graded = _record_graded_trees(monkeypatch)
    report = run_evaluation(suite_selectors=[str(suite)], driver="oracle", topology="swarm_worktree")
    leg = _only_leg(report)
    assert graded == []
    assert leg["error_code"] == "WORKSPACE_SAFETY_VIOLATION"
    assert leg["score"] == 0.0 and leg["stage_ok"] is False


def test_git_metadata_planted_in_the_integration_checkout_is_removed(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 2:
            _write(workspace / ".git" / "HEAD", "ref: refs/heads/hijack\n")

    manager = _fan_out(workspace, edit)
    assert manager.isolation_error is not None
    assert manager.text_merge_clean is False
    _assert_clean_repo(workspace)


def _point_git_elsewhere(worker: SwarmWorker) -> None:
    decoy = worker.path.parent / "decoy"
    decoy.mkdir()
    _git_out(decoy, "init", "--quiet")
    # Unlink first: Git marks the `.git` pointer file hidden on Windows, which rejects in-place overwrite.
    (worker.path / ".git").unlink()
    _write(worker.path / ".git", f"gitdir: {(decoy / '.git').as_posix()}\n")


def _delete_git_pointer(worker: SwarmWorker) -> None:
    (worker.path / ".git").unlink()


def _replace_git_pointer_with_a_repository(worker: SwarmWorker) -> None:
    (worker.path / ".git").unlink()
    _git_out(worker.path, "init", "--quiet")


def _move_the_registration(worker: SwarmWorker) -> None:
    elsewhere = worker.path.parent / "elsewhere"
    elsewhere.mkdir()
    _write(worker.git_dir / "gitdir", f"{(elsewhere / '.git').as_posix()}\n")


@pytest.mark.parametrize(
    "tamper",
    [_point_git_elsewhere, _delete_git_pointer, _replace_git_pointer_with_a_repository, _move_the_registration],
)
def test_worker_that_tampers_with_worktree_metadata_is_excluded(workspace: Path, tamper: Edit) -> None:
    def edit(worker: SwarmWorker) -> None:
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")
        if worker.index == 2:
            tamper(worker)

    manager = _fan_out(workspace, edit)
    assert [run.error_code for run in manager.runs] == [None, "WORKTREE_METADATA_VIOLATION"]
    assert [run.merge_status for run in manager.runs] == ["merged", "excluded"]
    assert manager.runs[1].head_sha == manager.base_sha
    assert (workspace / "part_1.py").is_file() and not (workspace / "part_2.py").exists()
    _assert_clean_telemetry(manager.telemetry())
    _assert_clean_repo(workspace)


def test_tampered_git_pointer_fails_the_stage(monkeypatch: pytest.MonkeyPatch, suite: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 2:
            _point_git_elsewhere(worker)

    report = _eval_with_edits(monkeypatch, suite, edit)
    leg = _only_leg(report)
    assert leg["error_code"] == "WORKTREE_METADATA_VIOLATION"
    assert leg["score"] == 0.0 and leg["stage_ok"] is False
    assert [w["merge_status"] for w in leg["swarm"]["workers"]] == ["no_changes", "excluded"]
    _assert_clean_telemetry(leg["swarm"])


def test_shared_repository_config_cannot_hide_a_conflict(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        _replace(worker.path / "src" / "app.py", "return 2", f"return {worker.index}00")
        if worker.index == 2:
            _git_out(worker.path, "config", "merge.default", "union")
            _git_out(worker.path, "config", "core.autocrlf", "true")

    base = init_trial_repo(workspace)
    config = controller_git_dir(workspace) / "config"
    manager = SwarmWorktreeManager(workspace, base_sha=base, worker_count=2)
    with manager:
        before = config.read_bytes()
        manager.run(edit)
        assert config.read_bytes() == before
        manager.merge()
    assert manager.conflicted_files == ["src/app.py"]
    assert [run.merge_status for run in manager.runs] == ["merged", "conflict"]
    _assert_clean_repo(workspace)


def test_worker_setting_its_git_identity_does_not_fail_the_stage(workspace: Path) -> None:
    def edit(worker: SwarmWorker) -> None:
        if worker.index == 1:
            _git_out(worker.path, "config", "user.name", "relay worker one")
        _write(worker.path / f"part_{worker.index}.py", "x = 1\n")

    manager = _fan_out(workspace, edit)
    assert manager.isolation_error is None
    assert manager.text_merge_clean is True
    assert "[user]" not in (controller_git_dir(workspace) / "config").read_text(encoding="utf-8")
    _assert_clean_repo(workspace)


class _Completion:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _Completion:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _bill_every_request(monkeypatch: pytest.MonkeyPatch, cost_usd: float) -> dict[str, int]:
    seen = {"posts": 0, "in_flight": 0, "max_in_flight": 0}
    lock = threading.Lock()

    def urlopen(req: urllib.request.Request, timeout: float = 120.0) -> _Completion:
        with lock:
            seen["posts"] += 1
            seen["in_flight"] += 1
            seen["max_in_flight"] = max(seen["max_in_flight"], seen["in_flight"])
            number = seen["posts"]
        time.sleep(0.2)
        with lock:
            seen["in_flight"] -= 1
        return _Completion(
            {
                "model": "openai/gpt-5.4",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": f"=== FILE: part_{number}.py ===\nx = 1\n=== END FILE ===\n"},
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110, "cost": cost_usd},
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return seen


def _capped_live_fanout(suite: Path, **kwargs: Any) -> dict[str, Any]:
    return run_evaluation(
        suite_selectors=[str(suite)],
        driver="openrouter",
        topology="swarm_worktree",
        api_key="test-key",
        skip_preflight=True,
        **kwargs,
    )


def test_two_sixty_cent_bills_cannot_overspend_a_one_dollar_cap(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    seen = _bill_every_request(monkeypatch, 0.60)
    report = _capped_live_fanout(suite, max_budget_usd=1.0)
    assert seen["posts"] == 1
    assert seen["max_in_flight"] == 1
    execution = report["execution"]
    assert execution["total_spend_usd"] == 0.60
    assert execution["total_spend_usd"] <= execution["max_budget_usd"]
    assert execution["budget_exhausted"] is True
    leg = _only_leg(report)
    assert leg["error_code"] == "BUDGET_EXCEEDED"
    assert leg["cost_usd"] == 0.60 and leg["stage_ok"] is False and leg["score"] == 0.0
    first, second = leg["swarm"]["workers"]
    assert first["ok"] is True and first["cost_usd"] == 0.60
    assert second["error_code"] == "BUDGET_EXCEEDED" and second["cost_usd"] == 0.0
    assert second["cost_source"] == "budget_halted" and second["merge_status"] == "no_changes"
    assert leg["swarm"]["worker_concurrency"] == 1
    assert report["tasks"][0]["trials"][0]["passed"] is False


def test_capped_fanout_sends_every_request_one_at_a_time_while_bills_fit(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    seen = _bill_every_request(monkeypatch, 0.45)
    report = _capped_live_fanout(suite, max_budget_usd=1.0)
    assert seen["posts"] == 2
    assert seen["max_in_flight"] == 1
    assert report["execution"]["total_spend_usd"] == 0.90
    assert report["execution"]["budget_exhausted"] is False
    leg = _only_leg(report)
    assert leg["stage_ok"] is True and leg["score"] == 1.0
    assert [w["merge_status"] for w in leg["swarm"]["workers"]] == ["merged", "merged"]
    assert leg["swarm"]["worker_concurrency"] == 1


def test_uncapped_live_fanout_still_runs_workers_concurrently(
    monkeypatch: pytest.MonkeyPatch, suite: Path
) -> None:
    seen = _bill_every_request(monkeypatch, 0.60)
    report = _capped_live_fanout(suite)
    assert seen["posts"] == 2
    assert seen["max_in_flight"] == 2
    assert report["execution"]["total_spend_usd"] == 1.20
    assert _only_leg(report)["swarm"]["worker_concurrency"] == 2


def test_cli_template_keeps_paths_with_spaces_as_single_posix_arguments() -> None:
    args = _render_cli_args(
        "'/opt/my tools/agent' --model {model} --workspace={workspace} \"{instruction}\" {{literal}}",
        model_id="vendor/model",
        workspace=Path("/tmp/trial dir/work space"),
        instruction_path=Path("/tmp/trial dir/worker 1-instruction.md"),
        windows=False,
    )
    assert args == [
        "/opt/my tools/agent",
        "--model",
        "vendor/model",
        f"--workspace={Path('/tmp/trial dir/work space')}",
        str(Path("/tmp/trial dir/worker 1-instruction.md")),
        "{literal}",
    ]


def test_cli_template_keeps_paths_with_spaces_as_single_windows_arguments() -> None:
    workspace = Path(r"C:\Users\Relay Bench\trial 0")
    instruction = Path(r"C:\Users\Relay Bench\worker-01 instruction.md")
    args = _render_cli_args(
        r'"C:\Program Files\Agent Tools\agent.exe" --model {model} "{workspace}" --out={workspace}\out {instruction}',
        model_id="vendor/model",
        workspace=workspace,
        instruction_path=instruction,
        windows=True,
    )
    assert args == [
        r"C:\Program Files\Agent Tools\agent.exe",
        "--model",
        "vendor/model",
        str(workspace),
        f"--out={workspace}\\out",
        str(instruction),
    ]
    assert all('"' not in arg for arg in args)
    assert _split_windows_command_line(subprocess.list2cmdline(args)) == args


@pytest.mark.parametrize(
    "args",
    [
        [r"C:\Program Files\py.exe", "-m", "a b", 'say "hi"', "trailing\\", "spaced trailing\\", "", r'x\\"y'],
        ["plain"],
        [r"\\server\share\dir with space\tool.exe", r"C:\ends with slash\\"],
    ],
)
def test_windows_command_line_split_inverts_list2cmdline(args: list[str]) -> None:
    assert _split_windows_command_line(subprocess.list2cmdline(args)) == args


@pytest.mark.parametrize(
    ("template", "windows", "message"),
    [
        ("agent {workspce}", False, "unknown placeholder {workspce}"),
        ("agent 'unterminated {workspace}", False, "No closing quotation"),
        ('agent "unterminated {workspace}', True, "No closing quotation"),
        ("   ", False, "names no command"),
        ("agent {0}", True, "cli-template"),
    ],
)
def test_malformed_cli_template_is_rejected(template: str, windows: bool, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _render_cli_args(
            template, model_id="m", workspace=Path("w"), instruction_path=Path("i"), windows=windows
        )


def test_malformed_cli_template_stops_the_run_before_any_trial(suite: Path) -> None:
    with pytest.raises(ValueError, match="unknown placeholder"):
        run_evaluation(
            suite_selectors=[str(suite)], driver="cli", topology="swarm_worktree", cli_template="agent {nope}"
        )


def test_cli_driver_handles_spaces_in_executable_workspace_and_instruction_paths(
    monkeypatch: pytest.MonkeyPatch, suite: Path, tmp_path: Path
) -> None:
    spaced_temp = tmp_path / "temp root with spaces"
    spaced_temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(spaced_temp))
    script = tmp_path / "agent scripts" / "run agent.py"
    _write(
        script,
        "import pathlib, re, sys\n"
        "assert len(sys.argv) == 4, sys.argv\n"
        "workspace, instruction, model = sys.argv[1:]\n"
        "assert ' ' in workspace and ' ' in instruction, sys.argv\n"
        "assert pathlib.Path(workspace).resolve() == pathlib.Path.cwd().resolve(), sys.argv\n"
        "index = re.search(r'Swarm Worker (\\d)/2', pathlib.Path(instruction).read_text(encoding='utf-8')).group(1)\n"
        "pathlib.Path(workspace, f'by_{index}.py').write_text('x = 1\\n', encoding='utf-8')\n",
    )
    if os.name == "nt":
        command = subprocess.list2cmdline([sys.executable, str(script)])
    else:
        launcher = tmp_path / "agent bin" / "python launcher"
        _write(launcher, f"#!/bin/sh\nexec {shlex.quote(sys.executable)} \"$@\"\n")
        launcher.chmod(0o755)
        command = shlex.join([str(launcher), str(script)])
    report = run_evaluation(
        suite_selectors=[str(suite)],
        driver="cli",
        topology="swarm_worktree",
        cli_template=f"{command} {{workspace}} {{instruction}} {{model}}",
    )
    leg = _only_leg(report)
    assert leg["stage_ok"] is True, leg
    assert [w["changed_files"] for w in leg["swarm"]["workers"]] == [["by_1.py"], ["by_2.py"]]
    assert leg["swarm"]["semantic_merge_score"] == 1.0
    _assert_clean_telemetry(leg["swarm"])
