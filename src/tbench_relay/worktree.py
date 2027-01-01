"""Isolated `git worktree` fan-out and ordered fan-in for `--topology swarm_worktree`.

Every fan-out worker runs in its own checkout, on its own branch, from one shared base commit.
Branches merge back into the integration branch in worker order. Text conflicts are recorded and
rolled back, and every worker checkout and branch is removed before the stage is graded.

The trial repository lives next to the workspace, never inside it, so the graded tree holds no git
metadata. Only worker checkouts carry a `.git` pointer file, and it must still name its registered
git directory when the worker finishes.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any

from .providers.openrouter import sanitize_public_error
from .suite_validation import validate_directory_tree
from .verify import _hash_protected_files

INTEGRATION_BRANCH = "relay-main"
MAX_PARALLEL_WORKERS = 32

GIT_METADATA_GLOBS: tuple[str, ...] = tuple(
    f"{prefix}{name}{suffix}"
    for name in (".[gG][iI][tT]", "[gG][iI][tT]~1")
    for prefix in ("", "*/")
    for suffix in ("", "/*")
)

_GIT_TIMEOUT_SEC = 120.0
_REMOVE_ATTEMPTS = 5
_REMOVE_BACKOFF_SEC = 0.05
_FIXED_COMMIT_DATE = "2000-01-01T00:00:00+00:00"
_CACHE_NAMES = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache")
_CONTENT_PATHSPEC: tuple[str, ...] = (
    ".",
    *(f":(exclude,glob)**/{name}/**" for name in _CACHE_NAMES),
    ":(exclude,glob)**/*.pyc",
)
_IN_PROGRESS_FILES = ("index.lock", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")
_NEUTRAL_ATTRIBUTES = "* -text -filter -ident -working-tree-encoding !eol !merge !diff\n"


class SwarmGitError(RuntimeError):
    """Raised when a git operation needed for worktree isolation fails."""


class SwarmRollbackError(SwarmGitError):
    """Raised when the integration checkout cannot be returned to its last good commit."""


def controller_git_dir(workspace: Path) -> Path:
    """Return the trial repository's git directory, a sibling of `workspace` that is never graded."""
    ws = workspace.resolve()
    return ws.parent / f"{ws.name}.relay-git"


def _git_executable() -> str:
    git_bin = shutil.which("git")
    if not git_bin:
        raise RuntimeError(
            "Swarm worktree isolation requested (`--topology swarm_worktree`), but `git` is not on PATH. "
            "Refusing to fall back silently to a shared workspace."
        )
    return git_bin


def _git_env(git_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(git_dir / "relay-absent-global-config"),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_DATE": _FIXED_COMMIT_DATE,
            "GIT_COMMITTER_DATE": _FIXED_COMMIT_DATE,
            "LC_ALL": "C",
        }
    )
    return env


def _git(
    args: Sequence[str],
    *,
    git_dir: Path,
    work_tree: Path,
    bind_repo: bool = True,
    ok_codes: Sequence[int] | None = (0,),
) -> subprocess.CompletedProcess[str]:
    config = {
        "user.name": "relaybench",
        "user.email": "relaybench@local",
        "commit.gpgsign": "false",
        "core.autocrlf": "false",
        "core.longpaths": "true",
        "core.quotePath": "false",
        "core.fsmonitor": "false",
        "core.hooksPath": str(git_dir / "relay-absent-hooks"),
        "gc.auto": "0",
        "maintenance.auto": "false",
    }
    cmd = [_git_executable()]
    for key, value in config.items():
        cmd.extend(["-c", f"{key}={value}"])
    if bind_repo:
        cmd.extend([f"--git-dir={git_dir}", f"--work-tree={work_tree}"])
    cmd.extend(args)
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_tree),
            env=_git_env(git_dir),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_GIT_TIMEOUT_SEC,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SwarmGitError(f"`git {args[0]}` timed out after {_GIT_TIMEOUT_SEC}s.") from exc
    except OSError as exc:
        raise SwarmGitError(f"`git {args[0]}` could not be started: {exc.strerror}.") from exc
    if ok_codes is not None and proc.returncode not in ok_codes:
        detail = (proc.stderr or proc.stdout).strip().replace(str(work_tree), "<workspace>")
        raise SwarmGitError(
            sanitize_public_error(f"`git {args[0]}` failed (exit {proc.returncode}): {detail}")
        )
    return proc


def _repo_git(
    workspace: Path, *args: str, ok_codes: Sequence[int] | None = (0,)
) -> subprocess.CompletedProcess[str]:
    return _git(args, git_dir=controller_git_dir(workspace), work_tree=workspace, ok_codes=ok_codes)


def _split_nul(text: str) -> list[str]:
    return [part for part in text.split("\0") if part]


def reject_git_metadata(root: Path, *, worker_pointer: bool = False) -> None:
    """Raise `SwarmGitError` if `root` holds git metadata other than a worker's own `.git` pointer file."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if worker_pointer and Path(dirpath) == root and ".git" in filenames:
            filenames.remove(".git")
        for name in (*dirnames, *filenames):
            if name.casefold() == ".git":
                rel = (Path(dirpath) / name).relative_to(root).as_posix()
                raise SwarmGitError(f"Embedded git metadata cannot be merged: {rel}")


def _neutralize_attributes(workspace: Path) -> None:
    info_dir = controller_git_dir(workspace) / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "attributes").write_text(_NEUTRAL_ATTRIBUTES, encoding="utf-8", newline="\n")


def _snapshot(
    *,
    git_dir: Path,
    work_tree: Path,
    branch: str,
    parent: str | None,
    message: str,
    worker_pointer: bool = False,
) -> str:
    """Commit the exact files in `work_tree` onto `branch`, whatever git state a worker left behind."""
    reject_git_metadata(work_tree, worker_pointer=worker_pointer)
    for name in _IN_PROGRESS_FILES:
        (git_dir / name).unlink(missing_ok=True)

    def run(*args: str) -> str:
        return _git(args, git_dir=git_dir, work_tree=work_tree).stdout.strip()

    ref = f"refs/heads/{branch}"
    run("symbolic-ref", "HEAD", ref)
    run("add", "-A", "-f", "--", *_CONTENT_PATHSPEC)
    tree = run("write-tree")
    if parent is not None and run("rev-parse", f"{parent}^{{tree}}") == tree:
        commit = parent
    else:
        commit = run("commit-tree", tree, *(("-p", parent) if parent else ()), "-m", message)
    run("update-ref", ref, commit)
    return commit


def init_trial_repo(workspace: Path) -> str:
    """Create the trial repo beside `workspace`, commit its contents on `INTEGRATION_BRANCH`, return the SHA."""
    ws = workspace.resolve()
    git_dir = controller_git_dir(ws)
    if os.path.lexists(git_dir):
        raise SwarmGitError("A trial repository already exists for this workspace.")
    _git(["init", "--quiet", "--template="], git_dir=git_dir, work_tree=ws)
    _neutralize_attributes(ws)
    return _snapshot(
        git_dir=git_dir, work_tree=ws, branch=INTEGRATION_BRANCH, parent=None, message="relay: baseline"
    )


def commit_stage_state(workspace: Path, message: str) -> str:
    """Commit every current workspace change on the integration branch and return its SHA."""
    ws = workspace.resolve()
    _neutralize_attributes(ws)
    parent = _repo_git(ws, "rev-parse", "--verify", f"refs/heads/{INTEGRATION_BRANCH}").stdout.strip()
    return _snapshot(
        git_dir=controller_git_dir(ws), work_tree=ws, branch=INTEGRATION_BRANCH, parent=parent, message=message
    )


def _registered_worktrees(workspace: Path) -> list[Path]:
    listing = _repo_git(workspace, "worktree", "list", "--porcelain").stdout
    paths = [Path(line[len("worktree ") :]) for line in listing.splitlines() if line.startswith("worktree ")]
    return paths[1:]


def _local_branches(workspace: Path) -> set[str]:
    listing = _repo_git(workspace, "for-each-ref", "--format=%(refname)", "refs/heads").stdout
    return {line[len("refs/heads/") :] for line in listing.splitlines() if line}


def _remove_path(path: Path) -> None:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        return


def _remove_tree(path: Path, *, unregister: Callable[[], object] | None = None) -> bool:
    """Remove `path`, retrying while the OS still holds it; `unregister` runs before every attempt."""
    for attempt in range(_REMOVE_ATTEMPTS):
        if unregister is not None:
            unregister()
        _remove_path(path)
        if not os.path.lexists(path):
            return True
        for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
            for name in (".", *dirnames, *filenames):
                entry = Path(dirpath) / name
                if not entry.is_symlink():
                    try:
                        os.chmod(entry, 0o700)
                    except OSError:
                        continue
        time.sleep(_REMOVE_BACKOFF_SEC * (attempt + 1))
    return not os.path.lexists(path)


@dataclass(frozen=True)
class SwarmWorker:
    """One fan-out worker's isolated checkout."""

    index: int
    count: int
    branch: str
    path: Path
    git_dir: Path
    git_pointer: bytes = b""
    git_backlink: bytes = b""


@dataclass
class WorkerRun:
    """What one worker returned, and what happened to its branch."""

    worker: SwarmWorker
    value: Any = None
    error: str | None = None
    error_code: str | None = None
    protected_files_intact: bool = True
    head_sha: str | None = None
    changed_files: list[str] = field(default_factory=list)
    merge_status: str = "not_merged"
    conflicted_files: list[str] = field(default_factory=list)
    duration_sec: float = 0.0

    def exclude(self, code: str, detail: object) -> None:
        self.merge_status = "excluded"
        if self.error_code is None:
            self.error_code = code
            self.error = sanitize_public_error(str(detail))


class SwarmWorktreeManager:
    """Own the worktrees and branches of one fan-out stage, and always remove them on exit."""

    def __init__(
        self,
        workspace: Path,
        *,
        base_sha: str,
        worker_count: int,
        stage_index: int = 0,
        protected_globs: Sequence[str] = (),
        baseline_protected: Mapping[str, str] | None = None,
    ) -> None:
        if not 2 <= worker_count <= MAX_PARALLEL_WORKERS:
            raise ValueError(f"worker_count must be in [2, {MAX_PARALLEL_WORKERS}], got {worker_count!r}.")
        self.workspace = workspace.resolve()
        self.base_sha = base_sha
        self.worker_count = worker_count
        self.stage_index = stage_index
        self.protected_globs = tuple(protected_globs)
        self.baseline_protected = (
            dict(baseline_protected)
            if baseline_protected is not None
            else _hash_protected_files(self.workspace, self.protected_globs)
        )
        self.workers: list[SwarmWorker] = []
        self.runs: list[WorkerRun] = []
        self.merged_sha = base_sha
        self.isolation_error: str | None = None
        self.rollback_error: str | None = None
        self.cleanup_error: str | None = None
        self.worker_concurrency = worker_count
        self.worktrees_removed = 0
        self.branches_created = 0
        self.branches_deleted = 0
        self.remaining_worker_worktrees = 0
        self.remaining_worker_branches = 0
        self.cleanup_deterministic = False
        self._merge_finished = False
        self._spawn_root: Path | None = None
        self._shared_config: bytes | None = None

    def __enter__(self) -> SwarmWorktreeManager:
        try:
            self._spawn()
        except BaseException:
            self._cleanup()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._cleanup()

    def _spawn(self) -> None:
        self._spawn_root = Path(
            tempfile.mkdtemp(prefix="relay_swarm_", dir=str(self.workspace.parent))
        ).resolve()
        for index in range(1, self.worker_count + 1):
            branch = f"relay-stage-{self.stage_index + 1:02d}-worker-{index:02d}"
            path = self._spawn_root / f"worker-{index:02d}"
            _repo_git(self.workspace, "worktree", "add", "--quiet", "-b", branch, str(path), self.base_sha)
            self.branches_created += 1
            git_dir = Path(
                _git(
                    ["rev-parse", "--absolute-git-dir"], git_dir=path / ".git", work_tree=path, bind_repo=False
                ).stdout.strip()
            )
            self.workers.append(
                SwarmWorker(
                    index,
                    self.worker_count,
                    branch,
                    path,
                    git_dir,
                    git_pointer=(path / ".git").read_bytes(),
                    git_backlink=(git_dir / "gitdir").read_bytes(),
                )
            )
        self._shared_config = (controller_git_dir(self.workspace) / "config").read_bytes()

    def run(
        self, worker_fn: Callable[[SwarmWorker], Any], *, max_concurrency: int | None = None
    ) -> list[WorkerRun]:
        """Run `worker_fn` once per worker, then commit each safe worktree on its branch.

        Workers run at the same time unless `max_concurrency` lowers the limit. With a limit of 1 they
        run one after another in worker order.
        """
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError(f"max_concurrency must be >= 1, got {max_concurrency!r}.")
        self.worker_concurrency = min(self.worker_count, max_concurrency or self.worker_count)

        def run_one(worker: SwarmWorker) -> WorkerRun:
            started = time.monotonic()
            run = WorkerRun(worker=worker, head_sha=self.base_sha)
            try:
                run.value = worker_fn(worker)
            except Exception as exc:
                run.exclude("WORKER_EXCEPTION", f"{type(exc).__name__}: {exc}")
            run.duration_sec = round(time.monotonic() - started, 3)
            return run

        with ThreadPoolExecutor(max_workers=self.worker_concurrency, thread_name_prefix="relay-swarm") as pool:
            self.runs = list(pool.map(run_one, self.workers))
        self._restore_shared_config()
        self._restore_integration_if_touched()
        _neutralize_attributes(self.workspace)
        for run in self.runs:
            self._seal(run)
        return self.runs

    def _restore_shared_config(self) -> None:
        """Put back the repository config every worktree shares, so no worker setting reaches the merge."""
        config = controller_git_dir(self.workspace) / "config"
        try:
            if config.is_file() and not config.is_symlink() and config.read_bytes() == self._shared_config:
                return
        except OSError:
            pass
        _remove_path(config)
        config.write_bytes(self._shared_config or b"")

    def _integration_drift(self, expected_sha: str) -> str | None:
        """Describe how the integration checkout differs from a clean checkout of `expected_sha`."""
        git_dir = controller_git_dir(self.workspace)
        ref = f"refs/heads/{INTEGRATION_BRANCH}"
        try:
            leftover = [name for name in _IN_PROGRESS_FILES if os.path.lexists(git_dir / name)]
            if leftover:
                return f"unfinished git operation ({', '.join(leftover)})"
            if os.path.lexists(self.workspace / ".git"):
                return "git metadata inside the integration checkout"
            head = _repo_git(self.workspace, "symbolic-ref", "-q", "HEAD", ok_codes=None).stdout.strip()
            tip = _repo_git(self.workspace, "rev-parse", "--verify", "-q", ref, ok_codes=None).stdout.strip()
            if head != ref or tip != expected_sha:
                return "integration branch is not at the expected commit"
            dirty = _repo_git(
                self.workspace,
                "status",
                "--porcelain",
                "-z",
                "--untracked-files=all",
                "--ignored",
                "--",
                *_CONTENT_PATHSPEC,
            ).stdout
            if dirty:
                return "integration checkout differs from its commit"
        except (OSError, SwarmGitError) as exc:
            return f"integration checkout could not be inspected: {exc}"
        return None

    def _reset_integration(self, sha: str) -> None:
        """Force the integration checkout back to `sha`, and refuse to continue if it does not get there."""
        git_dir = controller_git_dir(self.workspace)
        ref = f"refs/heads/{INTEGRATION_BRANCH}"
        try:
            for name in _IN_PROGRESS_FILES:
                (git_dir / name).unlink(missing_ok=True)
            _remove_path(self.workspace / ".git")
            _repo_git(self.workspace, "update-ref", ref, sha)
            _repo_git(self.workspace, "symbolic-ref", "HEAD", ref)
            _repo_git(self.workspace, "reset", "--quiet", "--hard", sha)
            _repo_git(self.workspace, "clean", "-ffdxq")
        except (OSError, SwarmGitError):
            pass
        drift = self._integration_drift(sha)
        if drift is not None:
            self.rollback_error = sanitize_public_error(drift)
            raise SwarmRollbackError(f"The integration checkout could not be restored: {self.rollback_error}")

    def _restore_integration_if_touched(self) -> None:
        if self._integration_drift(self.base_sha) is None:
            return
        self.isolation_error = "A worker modified the integration checkout outside its own worktree."
        self._reset_integration(self.base_sha)

    @staticmethod
    def _metadata_drift(worker: SwarmWorker) -> str | None:
        pointer = worker.path / ".git"
        try:
            if not stat.S_ISREG(os.lstat(pointer).st_mode) or pointer.read_bytes() != worker.git_pointer:
                return "the `.git` pointer no longer names the registered git directory"
            if (worker.git_dir / "gitdir").read_bytes() != worker.git_backlink:
                return "the registered worktree path was changed"
        except OSError:
            return "the `.git` pointer or its registration is missing"
        return None

    def _seal(self, run: WorkerRun) -> None:
        worker = run.worker
        try:
            validate_directory_tree(
                worker.path, label=f"worker {worker.index} worktree", ignore_cache=True, ignore_git=True
            )
        except (OSError, ValueError) as exc:
            run.protected_files_intact = False
            run.exclude("WORKSPACE_SAFETY_VIOLATION", f"workspace_safety_violation: {exc}")
            return
        metadata_drift = self._metadata_drift(worker)
        if metadata_drift is not None:
            run.exclude("WORKTREE_METADATA_VIOLATION", f"worktree_metadata_modified: {metadata_drift}")
            return
        if _hash_protected_files(worker.path, self.protected_globs) != self.baseline_protected:
            run.protected_files_intact = False
            run.exclude("PROTECTED_FILE_VIOLATION", "protected_files_modified")
        if run.merge_status == "excluded":
            return
        try:
            run.head_sha = _snapshot(
                git_dir=worker.git_dir,
                work_tree=worker.path,
                branch=worker.branch,
                parent=self.base_sha,
                message=f"relay: stage {self.stage_index + 1} worker {worker.index}",
                worker_pointer=True,
            )
            diff = _repo_git(
                self.workspace, "diff", "--name-only", "--no-renames", "-z", self.base_sha, run.head_sha
            )
        except SwarmGitError as exc:
            run.exclude("WORKTREE_COMMIT_ERROR", exc)
            return
        run.changed_files = sorted(_split_nul(diff.stdout))

    def merge(self) -> None:
        """Merge every committed worker branch in worker order, rolling back and recording text conflicts.

        A merge that does not complete is always rolled back to the last merged commit. If that fails,
        `rollback_error` is set and `SwarmRollbackError` is raised: the checkout must not be graded.
        """
        if self.isolation_error is not None:
            return
        for run in self.runs:
            if run.merge_status == "excluded":
                continue
            if run.head_sha == self.base_sha:
                run.merge_status = "no_changes"
                continue
            self._merge_one(run)
        self._merge_finished = True

    def _merge_one(self, run: WorkerRun) -> None:
        merged = False
        try:
            proc = _repo_git(
                self.workspace, "merge", "--no-ff", "--no-edit", "--quiet", run.worker.branch, ok_codes=None
            )
            if proc.returncode == 0:
                self.merged_sha = _repo_git(self.workspace, "rev-parse", "HEAD").stdout.strip()
                run.merge_status = "merged"
                merged = True
                return
            unmerged = _repo_git(self.workspace, "diff", "--name-only", "--diff-filter=U", "-z").stdout
            run.conflicted_files = sorted({path.replace("\\", "/") for path in _split_nul(unmerged)})
            if not run.conflicted_files:
                raise SwarmGitError(
                    sanitize_public_error(
                        f"`git merge` of worker {run.worker.index} failed without a text conflict "
                        f"(exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
                    )
                )
            run.merge_status = "conflict"
        finally:
            if not merged:
                self._roll_back_merge()

    def _roll_back_merge(self) -> None:
        try:
            _repo_git(self.workspace, "merge", "--abort", ok_codes=None)
        except SwarmGitError:
            pass
        if self._integration_drift(self.merged_sha) is not None:
            self._reset_integration(self.merged_sha)

    @property
    def merge_conflicts(self) -> int:
        return sum(1 for run in self.runs if run.merge_status == "conflict")

    @property
    def conflicted_files(self) -> list[str]:
        return sorted({path for run in self.runs for path in run.conflicted_files})

    @property
    def text_merge_clean(self) -> bool:
        return self._merge_finished and all(run.merge_status in {"merged", "no_changes"} for run in self.runs)

    def _remove_checkout(self, path: Path) -> bool:
        def unregister() -> None:
            try:
                _repo_git(self.workspace, "worktree", "remove", "--force", str(path), ok_codes=None)
            except SwarmGitError:
                return

        return _remove_tree(path, unregister=unregister)

    def _cleanup(self) -> None:
        """Remove every worker checkout, registration and branch, then record whether anything is left."""
        checkouts = [worker.path for worker in self.workers]
        for worker in self.workers:
            try:
                (worker.git_dir / "locked").unlink(missing_ok=True)
                if (worker.git_dir / "gitdir").read_bytes() != worker.git_backlink:
                    (worker.git_dir / "gitdir").write_bytes(worker.git_backlink)
            except OSError:
                continue
        try:
            checkouts.extend(_registered_worktrees(self.workspace))
        except (OSError, SwarmGitError):
            pass
        for path in dict.fromkeys(checkouts):
            self._remove_checkout(path)
        spawn_root_removed = self._spawn_root is None or _remove_tree(self._spawn_root)
        try:
            _repo_git(self.workspace, "worktree", "prune")
            for branch in sorted(_local_branches(self.workspace) - {INTEGRATION_BRANCH}):
                _repo_git(self.workspace, "branch", "-D", "--quiet", branch, ok_codes=None)
            leftover_worktrees = _registered_worktrees(self.workspace)
            leftover_branches = _local_branches(self.workspace) - {INTEGRATION_BRANCH}
        except (OSError, SwarmGitError) as exc:
            self.remaining_worker_worktrees = len(self.workers)
            self.remaining_worker_branches = self.branches_created
            self.cleanup_error = sanitize_public_error(f"worktree registrations could not be inspected: {exc}")
            return
        leftover_paths = {path.resolve() for path in leftover_worktrees}
        self.worktrees_removed = sum(
            1 for w in self.workers if not os.path.lexists(w.path) and w.path not in leftover_paths
        )
        self.branches_deleted = self.branches_created - sum(
            1 for w in self.workers if w.branch in leftover_branches
        )
        self.remaining_worker_worktrees = len(leftover_worktrees)
        self.remaining_worker_branches = len(leftover_branches)
        self.cleanup_deterministic = (
            spawn_root_removed
            and not leftover_worktrees
            and not leftover_branches
            and self.worktrees_removed == len(self.workers)
        )
        if not self.cleanup_deterministic:
            self.cleanup_error = (
                f"{len(self.workers) - self.worktrees_removed} of {len(self.workers)} worker checkouts, "
                f"{len(leftover_worktrees)} worktree registration(s) and "
                f"{len(leftover_branches)} worker branch(es) remain after cleanup"
                f"{'' if spawn_root_removed else '; the fan-out directory could not be removed'}"
            )

    def telemetry(self) -> dict[str, Any]:
        """Return the path-free stage record for the evaluation report."""
        return {
            "parallel_workers": self.worker_count,
            "worker_concurrency": self.worker_concurrency,
            "integration_branch": INTEGRATION_BRANCH,
            "base_sha": self.base_sha,
            "merged_sha": self.merged_sha,
            "text_merge_clean": self.text_merge_clean,
            "merge_conflicts": self.merge_conflicts,
            "conflicted_files": self.conflicted_files,
            "semantic_merge_score": 0.0,
            "isolation_intact": self.isolation_error is None,
            "worktrees_spawned": len(self.workers),
            "worktrees_removed": self.worktrees_removed,
            "branches_created": self.branches_created,
            "branches_deleted": self.branches_deleted,
            "remaining_worker_worktrees": self.remaining_worker_worktrees,
            "remaining_worker_branches": self.remaining_worker_branches,
            "cleanup_deterministic": self.cleanup_deterministic,
            "workers": [
                {
                    "worker_index": run.worker.index,
                    "branch": run.worker.branch,
                    "head_sha": run.head_sha,
                    "changed_files": run.changed_files,
                    "merge_status": run.merge_status,
                    "conflicted_files": run.conflicted_files,
                    "protected_files_intact": run.protected_files_intact,
                    "duration_sec": run.duration_sec,
                    **({"error": run.error, "error_code": run.error_code} if run.error_code else {}),
                }
                for run in self.runs
            ],
        }


def verify_git_worktree_support() -> None:
    """Raise `RuntimeError` unless this host's git can create, list and remove a worktree."""
    _git_executable()
    with tempfile.TemporaryDirectory(prefix="relay_git_probe_") as tmp:
        workspace = Path(tmp).resolve() / "probe"
        workspace.mkdir()
        (workspace / "probe.txt").write_text("probe\n", encoding="utf-8")
        try:
            manager = SwarmWorktreeManager(workspace, base_sha=init_trial_repo(workspace), worker_count=2)
            with manager:
                pass
        except (OSError, SwarmGitError) as exc:
            raise RuntimeError(
                f"`git worktree` is unavailable; refusing to silently degrade swarm isolation. {exc}"
            ) from exc
    if not manager.cleanup_deterministic:
        raise RuntimeError("`git worktree` cleanup is not working; refusing to run an unisolated swarm.")


def check_worker_intents(
    store_path: str | Path,
    *,
    protected_globs: Sequence[str] = ("config/suite_spec.json",),
) -> dict[str, Any]:
    """Advisory pre-merge semantic intent check for `--topology swarm_worktree` workers."""
    from .intent import IntentLedger

    ledger = IntentLedger(store_path)
    conflicts = ledger.detect_conflicts(protected_globs=protected_globs)
    critical = sum(1 for c in conflicts if c["severity"] == "CRITICAL")
    high = sum(1 for c in conflicts if c["severity"] == "HIGH")
    return {
        "ok": len(conflicts) == 0,
        "critical_count": critical,
        "high_count": high,
        "conflicts": conflicts,
    }
