"""9-phase deterministic RelayBench suite verifier (local & isolated --network none Docker).

Eliminates weak text-regex test counting by running a hardened structured unittest JSON
harness writing to a dedicated private result file descriptor (isolated from stdout),
with AST-derived expected test inventories, scrubbed process/env boundaries (never leaking
host API keys into local candidate execution), explicit outcome statuses, per-stage
protected-file enforcement, POSIX permission/root-UID normalization, and timeout cleanup.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import io
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import tokenize
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .handoff import audit_handoff
from .providers.openrouter import matches_protected_glob
from .suite_validation import validate_directory_tree, validate_suite_manifest
from .suites import materialize_suite, select_suites

STATUS_PASS = "PASS"
STATUS_CANDIDATE_FAILURE = "CANDIDATE_FAILURE"
STATUS_CANDIDATE_IMPORT_FAILURE = "CANDIDATE_IMPORT_FAILURE"
STATUS_VERIFIER_ERROR = "VERIFIER_ERROR"
STATUS_INFRASTRUCTURE_ERROR = "INFRASTRUCTURE_ERROR"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_INVALID_RESULT = "INVALID_RESULT"

_CANDIDATE_ONLY_STATUSES: frozenset[str] = frozenset(
    {STATUS_CANDIDATE_FAILURE, STATUS_CANDIDATE_IMPORT_FAILURE}
)
_VALID_NON_PASS_OR_PASS_STATUSES: frozenset[str] = frozenset(
    {STATUS_PASS, STATUS_CANDIDATE_FAILURE, STATUS_CANDIDATE_IMPORT_FAILURE}
)

_SAFE_LOCAL_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TERM",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
    }
)


def _safe_local_env(*, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal scrubbed subprocess environment excluding all API keys and host tokens."""
    env = {k: v for k, v in os.environ.items() if k.upper() in _SAFE_LOCAL_ENV_KEYS}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def _coerce_text(val: str | bytes | None) -> str:
    if val is None:
        return ""
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


_STRUCTURED_UNITTEST_HARNESS = r'''
import importlib.util, json, os, sys, traceback, unittest

_result_path = os.environ.pop("_RELAY_RESULT_FILE", "")
_nonce = os.environ.pop("_RELAY_RESULT_NONCE", "")
_test_file = os.path.abspath(sys.argv[1])
sys.argv = [sys.argv[0]]

_res_fd = os.open(_result_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)

def _make_emitter(fd, nonce):
    emitted = [False]
    def _emit(payload):
        if emitted[0]:
            return
        emitted[0] = True
        body = json.dumps({"nonce": nonce, "payload": payload}, separators=(",", ":")).encode("utf-8")
        os.write(fd, body)
        os.close(fd)
    return _emit

_emit = _make_emitter(_res_fd, _nonce)
del _res_fd, _nonce, _result_path

# Append workspace AFTER stdlib so /workspace/json.py or /workspace/unittest.py can NEVER shadow stdlib!
_ws_cwd = os.getcwd()
if _ws_cwd not in sys.path:
    sys.path.append(_ws_cwd)

try:
    with open(_test_file, "r", encoding="utf-8") as _fh:
        _src = _fh.read()
    compile(_src, _test_file, "exec")
except SyntaxError as _exc:
    _emit({
        "stage": "compile_test",
        "error_kind": "verifier_error",
        "error_detail": repr(_exc),
        "total": 0, "passed": 0, "failed": 0, "errors": 1, "skipped": 0,
        "unexpected_successes": 0, "test_names": [], "failure_messages": [],
    })
    sys.exit(2)
except Exception as _exc:
    _emit({
        "stage": "read_test",
        "error_kind": "verifier_error",
        "error_detail": repr(_exc),
        "total": 0, "passed": 0, "failed": 0, "errors": 1, "skipped": 0,
        "unexpected_successes": 0, "test_names": [], "failure_messages": [],
    })
    sys.exit(2)

spec = importlib.util.spec_from_file_location("_relay_test_mod", _test_file)
if spec is None or spec.loader is None:
    _emit({
        "stage": "load_spec",
        "error_kind": "verifier_error",
        "error_detail": "load_failed",
        "total": 0, "passed": 0, "failed": 0, "errors": 1, "skipped": 0,
        "unexpected_successes": 0, "test_names": [], "failure_messages": [],
    })
    sys.exit(2)

mod = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(mod)
except BaseException as _exc:
    _tb_frames = traceback.extract_tb(_exc.__traceback__) if _exc.__traceback__ else []
    _last_file = os.path.abspath(_tb_frames[-1].filename) if _tb_frames else ""
    if isinstance(_exc, (ImportError, ModuleNotFoundError)):
        _err_kind = "candidate_import_error"
    elif isinstance(_exc, SyntaxError):
        _exc_file = os.path.abspath(_exc.filename) if _exc.filename else ""
        _err_kind = "verifier_error" if _exc_file == _test_file else "candidate_import_error"
    elif _last_file == _test_file:
        _err_kind = "verifier_error"
    else:
        _err_kind = "candidate_import_error"
    _emit({
        "stage": "import",
        "error_kind": _err_kind,
        "error_type": type(_exc).__name__,
        "error_detail": repr(_exc)[:400],
        "total": 0, "passed": 0, "failed": 0, "errors": 1, "skipped": 0,
        "unexpected_successes": 0, "test_names": [], "failure_messages": [],
    })
    sys.exit(1 if _err_kind == "candidate_import_error" else 2)

suite = unittest.defaultTestLoader.loadTestsFromModule(mod)
test_names = []
def _collect(s):
    for item in s:
        if isinstance(item, unittest.TestSuite):
            _collect(item)
        else:
            test_names.append(item.id())
_collect(suite)

class _StrictResult(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.successes = []
    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes.append(test.id())

result = _StrictResult()
try:
    suite.run(result)
except BaseException as _exc:
    _emit({
        "stage": "run",
        "error_kind": "candidate_runtime_abort",
        "error_type": type(_exc).__name__,
        "error_detail": repr(_exc)[:400],
        "total": len(test_names), "passed": 0, "failed": 0, "errors": 1, "skipped": 0,
        "unexpected_successes": 0, "test_names": test_names, "failure_messages": [repr(_exc)[:300]],
    })
    sys.exit(1)

total = result.testsRun
passed = len(result.successes)
failed = len(result.failures)
errors = len(result.errors)
skipped = len(result.skipped)
unexpected_ok = len(result.unexpectedSuccesses)
payload = {
    "stage": "complete",
    "total": total,
    "collected": len(test_names),
    "passed": passed,
    "failed": failed,
    "errors": errors,
    "skipped": skipped,
    "unexpected_successes": unexpected_ok,
    "test_names": test_names,
    "failure_messages": [tb[-300:] for _, tb in result.failures + result.errors],
}
_emit(payload)
ok = (total > 0 and total == len(test_names) and passed == total and failed == 0 and errors == 0 and skipped == 0 and unexpected_ok == 0)
sys.exit(0 if ok else 1)
'''


def _ensure_posix_readable(root: Path) -> None:
    """Ensure bind-mounted trees are traversable and readable by unprivileged Docker UIDs."""
    if os.name == "nt" or not root.exists():
        return
    try:
        st_root = os.lstat(root)
        if not stat.S_ISLNK(st_root.st_mode):
            os.chmod(root, stat.S_IMODE(st_root.st_mode) | (0o755 if root.is_dir() else 0o644))
    except OSError:
        pass
    if not root.is_dir():
        return
    for dp, _, filenames in os.walk(root, followlinks=False):
        dp_path = Path(dp)
        try:
            st_d = os.lstat(dp_path)
            if not stat.S_ISLNK(st_d.st_mode):
                os.chmod(dp_path, stat.S_IMODE(st_d.st_mode) | 0o755)
        except OSError:
            pass
        for fn in filenames:
            fp = dp_path / fn
            try:
                st = os.lstat(fp)
                if stat.S_ISLNK(st.st_mode):
                    continue
                mode = stat.S_IMODE(st.st_mode)
                add = 0o755 if (mode & 0o100) else 0o644
                os.chmod(fp, mode | add)
            except OSError:
                pass


def _chown_tree_for_worker_if_root(root: Path, uid: int = 10001, gid: int = 10001) -> None:
    """When invoked as root on POSIX, hand temp workspace ownership to container worker UID 10001."""
    if os.name == "nt" or not hasattr(os, "getuid") or os.getuid() != 0:
        return
    try:
        os.chown(root, uid, gid)
        for dp, dirnames, filenames in os.walk(root, followlinks=False):
            dp_path = Path(dp)
            os.chown(dp_path, uid, gid)
            for d in dirnames:
                p = dp_path / d
                if not p.is_symlink():
                    os.chown(p, uid, gid)
            for f in filenames:
                p = dp_path / f
                if not p.is_symlink():
                    os.chown(p, uid, gid)
    except OSError:
        pass


def _docker_force_remove(container_name: str) -> None:
    try:
        subprocess.run(
            ["docker", "rm", "-f", container_name],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
    except Exception:
        pass


def _discover_expected_tests_ast(test_file: Path) -> list[str] | None:
    """Statically extract expected unittest method names (`ClassName.test_*`) via AST."""
    try:
        source = test_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(test_file))
    except (OSError, SyntaxError):
        return None
    expected: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    expected.append(f"{node.name}.{item.name}")
    return expected


def _hash_protected_files(workspace: Path, protected_globs: Sequence[str]) -> dict[str, str]:
    """Hash every protected file, leaving out `.git` directories and pointer files."""
    hashes: dict[str, str] = {}
    if not protected_globs:
        return hashes
    resolved = workspace.resolve()
    for dp, dirnames, filenames in os.walk(resolved, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in {".git", "__pycache__", ".pytest_cache"}]
        rel_dir = Path(dp).relative_to(resolved).as_posix()
        for fn in filenames:
            if fn == ".git":
                continue
            rel = f"{rel_dir}/{fn}" if rel_dir != "." else fn
            if any(matches_protected_glob(rel, pat) for pat in protected_globs):
                fp = Path(dp) / fn
                if fp.is_symlink():
                    hashes[rel] = "__SYMLINK_VIOLATION__"
                else:
                    hashes[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    return hashes


def _hash_multi_repo_protected_files(
    workspace: Path,
    repos: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, str]]:
    """Compute per-repo SHA-256 maps for isolated multi-repo protected globs."""
    out: dict[str, dict[str, str]] = {}
    for repo in repos:
        rname = str(repo.get("name") or "")
        rpath = str(repo.get("path") or rname)
        rglobs = list(repo.get("protected_globs") or [])
        repo_root = workspace / rpath
        if repo_root.is_dir():
            out[rname] = _hash_protected_files(repo_root, rglobs)
        else:
            out[rname] = {}
    return out


def _multi_repo_paths(meta: Mapping[str, Any]) -> list[str]:
    if str(meta.get("topology") or "sequential") != "multi_repo":
        return []
    return [str(r.get("path") or r.get("name") or "") for r in (meta.get("repos") or ()) if isinstance(r, Mapping)]


def _multi_repo_docker_mount_args(workspace: Path, repo_paths: Sequence[str], *, mode: str) -> list[str]:
    args: list[str] = []
    for rpath in repo_paths:
        host_repo = (workspace / rpath).resolve()
        if host_repo.is_dir():
            args.extend(["-v", f"{host_repo}:/workspace/{rpath}:{mode}"])
    return args


def _init_isolated_repo_workdirs(workspace: Path, repo_paths: Sequence[str]) -> None:
    """Initialize an isolated `.git` workdir inside each repo subdir when `git` is available."""
    git_bin = shutil.which("git")
    if not git_bin or not repo_paths:
        return
    env = _safe_local_env(extra={"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
    for rpath in repo_paths:
        rdir = workspace / rpath
        if not rdir.is_dir() or (rdir / ".git").exists():
            continue
        subprocess.run(
            [git_bin, "init", "-q"],
            cwd=str(rdir),
            env=env,
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
        _ensure_posix_readable(rdir)


def _apply_ephemeral_cleanup(workspace: Path, rel_paths: Sequence[str] | None) -> list[str]:
    """Delete stage-boundary ephemeral inputs declared in `ephemeral_cleanup` safely inside workspace."""
    if not rel_paths:
        return []
    ws_root = workspace.resolve()
    removed: list[str] = []
    for raw in rel_paths:
        rel = str(raw).strip().lstrip("/")
        if not rel or ".." in Path(rel).parts:
            raise ValueError(f"Unsafe ephemeral_cleanup path: {raw!r}")
        target = ws_root / rel
        if target.is_symlink():
            target.unlink()
            removed.append(rel)
            continue
        if not target.exists():
            continue
        resolved = target.resolve()
        try:
            resolved.relative_to(ws_root)
        except ValueError as exc:
            raise ValueError(f"ephemeral_cleanup target escapes workspace: {raw!r}") from exc
        if resolved.is_dir():
            shutil.rmtree(resolved)
        else:
            resolved.unlink()
        removed.append(rel)
    return removed


def _copy_inject_dir(inject_dir: Path, workspace: Path) -> None:
    if not inject_dir.is_dir():
        return
    ws_root = workspace.resolve()
    for dp, _, filenames in os.walk(inject_dir, followlinks=False):
        rel_dir = Path(dp).relative_to(inject_dir)
        for fn in filenames:
            src = Path(dp) / fn
            if src.is_symlink():
                raise ValueError(f"Disallowed symlink in inject_dir: {(rel_dir / fn).as_posix()}")
            rel_path = rel_dir / fn
            # Reject symlinks anywhere along destination path inside workspace before touching disk
            cur = ws_root
            for part in rel_path.parts:
                cur = cur / part
                if cur.is_symlink():
                    raise ValueError(
                        f"Refusing to inject through workspace symlink: {rel_path.as_posix()}"
                    )
            dst = cur.resolve()
            try:
                dst.relative_to(ws_root)
            except ValueError as exc:
                raise ValueError(f"Inject destination escapes workspace: {rel_path.as_posix()}") from exc
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)


def _safe_read_handoff(workspace: Path, handoff_rel: str) -> str | None:
    """Safely read HANDOFF.md only if it is a regular contained file (never following symlinks)."""
    ws_root = workspace.resolve()
    cur = ws_root
    for part in Path(handoff_rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Disallowed symlink in handoff path: {handoff_rel!r}")
    if not cur.exists():
        return None
    resolved = cur.resolve()
    resolved.relative_to(ws_root)
    if not resolved.is_file():
        return None
    return resolved.read_text(encoding="utf-8", errors="replace")


def _run_solve_script(
    script_path: Path,
    workspace: Path,
    *,
    suite_root: Path | None = None,
    sandbox: str = "local",
    worker_image: str = "tbench-relay-worker:0.2",
    timeout_sec: float = 90.0,
    ignore_git: bool = False,
    repo_paths: Sequence[str] = (),
) -> tuple[bool, str]:
    container_name: str | None = None
    if sandbox == "docker":
        mount_root = (suite_root if suite_root is not None else script_path.parent).resolve()
        rel_script = script_path.resolve().relative_to(mount_root).as_posix()
        _ensure_posix_readable(mount_root)
        _ensure_posix_readable(workspace)
        _chown_tree_for_worker_if_root(workspace)
        container_name = f"relay-worker-{secrets.token_hex(6)}"
        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--memory",
            "512m",
            "--pids-limit",
            "128",
            "-v",
            f"{workspace.resolve()}:/workspace:rw",
            *_multi_repo_docker_mount_args(workspace, repo_paths, mode="rw"),
            "-v",
            f"{mount_root}:/suite:ro",
            "-w",
            "/workspace",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
        ]
        if hasattr(os, "getuid") and hasattr(os, "getgid"):
            uid, gid = os.getuid(), os.getgid()
            if uid != 0:
                cmd.extend(["--user", f"{uid}:{gid}"])
        cmd.extend(
            [
                worker_image,
                "python3",
                f"/suite/{rel_script}",
                "/workspace",
            ]
        )
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    else:
        cmd = [sys.executable, str(script_path), str(workspace)]
        env = _safe_local_env()

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if container_name:
            _docker_force_remove(container_name)
        try:
            validate_directory_tree(
                workspace,
                label="worker workspace",
                ignore_cache=True,
                ignore_git=ignore_git,
                ignore_git_roots=repo_paths,
            )
        except ValueError as exc:
            return False, f"WORKSPACE_SAFETY_VIOLATION: {exc}"
        return False, f"TIMEOUT after {timeout_sec}s"
    except OSError as exc:
        return False, f"OS_ERROR: {exc}"

    out = (_coerce_text(proc.stdout) + "\n" + _coerce_text(proc.stderr)).strip()
    try:
        validate_directory_tree(
            workspace,
            label="worker workspace",
            ignore_cache=True,
            ignore_git=ignore_git,
            ignore_git_roots=repo_paths,
        )
    except ValueError as exc:
        return False, f"WORKSPACE_SAFETY_VIOLATION: {exc}"
    if proc.returncode != 0:
        return False, out
    return True, out


def run_test_file_structured(
    test_file: Path,
    workspace: Path,
    *,
    sandbox: str = "local",
    grader_image: str = "tbench-relay-grader:0.2",
    timeout_sec: float = 90.0,
    repo_paths: Sequence[str] = (),
) -> dict[str, Any]:
    """Run a single unittest module and extract strict AST-verified counts via private result file."""
    expected_tests = _discover_expected_tests_ast(test_file)
    if expected_tests is None:
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_VERIFIER_ERROR,
            "total": 0,
            "passed": 0,
            "skipped": 0,
            "score": None,
            "test_names": [],
            "error": f"test_file_syntax_or_read_error: {test_file.name}",
        }
    expected_count = len(expected_tests)
    if expected_count == 0:
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_VERIFIER_ERROR,
            "total": 0,
            "passed": 0,
            "skipped": 0,
            "score": None,
            "test_names": [],
            "error": f"zero_declared_tests_in_verifier: {test_file.name}",
        }

    nonce = secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix="relay_res_") as res_tmp:
        res_dir = Path(res_tmp)
        res_file = res_dir / "result.json"
        container_name: str | None = None

        if sandbox == "docker":
            _ensure_posix_readable(workspace)
            _ensure_posix_readable(test_file.parent)
            if os.name != "nt":
                try:
                    os.chmod(res_dir, 0o777)
                except OSError:
                    pass
            container_name = f"relay-grader-{secrets.token_hex(6)}"
            cmd = [
                "docker",
                "run",
                "--rm",
                "--name",
                container_name,
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--memory",
                "512m",
                "--pids-limit",
                "128",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=64m",
                "-v",
                f"{workspace.resolve()}:/workspace:ro",
                *_multi_repo_docker_mount_args(workspace, repo_paths, mode="ro"),
                "-v",
                f"{test_file.parent.resolve()}:/tests:ro",
                "-v",
                f"{res_dir.resolve()}:/relay_out:rw",
                "-w",
                "/workspace",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                f"_RELAY_RESULT_NONCE={nonce}",
                "-e",
                "_RELAY_RESULT_FILE=/relay_out/result.json",
                grader_image,
                "python3",
                "-I",
                "-c",
                _STRUCTURED_UNITTEST_HARNESS,
                f"/tests/{test_file.name}",
            ]
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        else:
            cmd = [sys.executable, "-I", "-c", _STRUCTURED_UNITTEST_HARNESS, str(test_file)]
            env = _safe_local_env(
                extra={
                    "_RELAY_RESULT_NONCE": nonce,
                    "_RELAY_RESULT_FILE": str(res_file.resolve()),
                }
            )

        try:
            proc = subprocess.run(
                cmd,
                cwd=str(workspace),
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            if container_name:
                _docker_force_remove(container_name)
            return {
                "ok": False,
                "harness_ok": False,
                "status": STATUS_TIMEOUT,
                "total": expected_count,
                "passed": 0,
                "skipped": 0,
                "score": None,
                "test_names": [],
                "error": f"grader_timeout_after_{timeout_sec}s",
            }
        except OSError as exc:
            return {
                "ok": False,
                "harness_ok": False,
                "status": STATUS_INFRASTRUCTURE_ERROR,
                "total": expected_count,
                "passed": 0,
                "skipped": 0,
                "score": None,
                "test_names": [],
                "error": f"grader_os_error: {exc}",
            }

        combined = _coerce_text(proc.stdout) + "\n" + _coerce_text(proc.stderr)
        if not res_file.is_file() or res_file.is_symlink():
            return {
                "ok": False,
                "harness_ok": False,
                "status": STATUS_INFRASTRUCTURE_ERROR,
                "total": expected_count,
                "passed": 0,
                "skipped": 0,
                "score": None,
                "test_names": [],
                "error": f"structured_harness_missing_output (exit={proc.returncode}): {combined[:300]}",
            }
        try:
            envelope = json.loads(res_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "ok": False,
                "harness_ok": False,
                "status": STATUS_INVALID_RESULT,
                "total": expected_count,
                "passed": 0,
                "skipped": 0,
                "score": None,
                "test_names": [],
                "error": f"malformed_harness_json: {exc}",
            }

    if not isinstance(envelope, dict) or envelope.get("nonce") != nonce or not isinstance(envelope.get("payload"), dict):
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_INVALID_RESULT,
            "total": expected_count,
            "passed": 0,
            "skipped": 0,
            "score": None,
            "test_names": [],
            "error": "harness_nonce_or_envelope_mismatch",
        }

    data = envelope["payload"]
    stage = str(data.get("stage") or "")
    error_kind = str(data.get("error_kind") or "")
    if error_kind == "verifier_error":
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_VERIFIER_ERROR,
            "total": expected_count,
            "passed": 0,
            "skipped": 0,
            "score": None,
            "test_names": [],
            "error": str(data.get("error_detail") or "verifier_error"),
        }
    if error_kind == "candidate_import_error":
        return {
            "ok": False,
            "harness_ok": True,
            "status": STATUS_CANDIDATE_IMPORT_FAILURE,
            "total": expected_count,
            "passed": 0,
            "skipped": 0,
            "score": 0.0,
            "test_names": [],
            "error": str(data.get("error_detail") or "candidate_import_error"),
        }
    if error_kind == "candidate_runtime_abort":
        abort_names = [str(n) for n in (data.get("test_names") or [])]
        abort_suffixes = {".".join(name.split(".")[-2:]) for name in abort_names}
        missing_abort = [exp for exp in expected_tests if exp not in abort_suffixes]
        if missing_abort or len(abort_names) != len(set(abort_names)):
            return {
                "ok": False,
                "harness_ok": False,
                "status": STATUS_INVALID_RESULT,
                "total": expected_count,
                "passed": 0,
                "skipped": 0,
                "score": None,
                "test_names": abort_names,
                "error": f"incomplete_test_inventory_on_abort: {missing_abort}",
            }
        return {
            "ok": False,
            "harness_ok": True,
            "status": STATUS_CANDIDATE_FAILURE,
            "total": expected_count,
            "passed": 0,
            "skipped": 0,
            "score": 0.0,
            "test_names": abort_names,
            "failure_messages": list(data.get("failure_messages") or []),
            "error": str(data.get("error_detail") or "candidate_runtime_abort"),
        }

    total = int(data.get("total", 0))
    passed = int(data.get("passed", 0))
    skipped = int(data.get("skipped", 0))
    failed = int(data.get("failed", 0))
    errors = int(data.get("errors", 0))
    unexpected_ok = int(data.get("unexpected_successes", 0))
    test_names = [str(n) for n in (data.get("test_names") or [])]

    if (
        stage != "complete"
        or total <= 0
        or passed < 0
        or failed < 0
        or errors < 0
        or skipped < 0
        or passed > total
        or len(test_names) != len(set(test_names))
    ):
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_INVALID_RESULT,
            "total": expected_count,
            "passed": 0,
            "skipped": skipped,
            "score": None,
            "test_names": test_names,
            "error": "invalid_or_inconsistent_test_counts",
        }

    # Unconditionally require exact AST-declared test inventory (no missing or extra undeclared tests!)
    observed_suffixes = {".".join(name.split(".")[-2:]) for name in test_names}
    expected_set = set(expected_tests)
    missing_expected = [exp for exp in expected_tests if exp not in observed_suffixes]
    extra_undeclared = [obs for obs in sorted(observed_suffixes) if obs not in expected_set]
    if missing_expected or extra_undeclared or total != expected_count:
        return {
            "ok": False,
            "harness_ok": False,
            "status": STATUS_INVALID_RESULT,
            "total": expected_count,
            "passed": 0,
            "skipped": skipped,
            "score": None,
            "test_names": test_names,
            "error": f"test_inventory_mismatch (missing={missing_expected}, extra={extra_undeclared}, total={total}, expected={expected_count})",
        }

    denom = max(total, expected_count)
    strict_ok = (
        proc.returncode == 0
        and total == len(test_names)
        and passed == denom
        and failed == 0
        and errors == 0
        and skipped == 0
        and unexpected_ok == 0
    )
    return {
        "ok": strict_ok,
        "harness_ok": True,
        "status": STATUS_PASS if strict_ok else STATUS_CANDIDATE_FAILURE,
        "total": denom,
        "passed": passed,
        "skipped": skipped,
        "score": round(passed / float(denom), 4),
        "test_names": test_names,
        "failure_messages": list(data.get("failure_messages") or []),
    }


def grade_cumulative_workspace(
    suite_dir: Path,
    meta: dict[str, Any],
    workspace: Path,
    *,
    through_stage_index: int | None = None,
    include_full_chain: bool = True,
    sandbox: str = "local",
    grader_image: str = "tbench-relay-grader:0.2",
) -> dict[str, Any]:
    """Grade cumulative stage tests + optional full-chain verifier with strict structured counts."""
    stages = meta["stages"]
    repo_paths = _multi_repo_paths(meta)
    limit = len(stages) if through_stage_index is None else min(len(stages), through_stage_index + 1)
    results: list[dict[str, Any]] = []
    total_tests = 0
    passed_tests = 0

    for idx in range(limit):
        st = stages[idx]
        tf = suite_dir / st["verifier"]
        res = run_test_file_structured(
            tf, workspace, sandbox=sandbox, grader_image=grader_image, repo_paths=repo_paths
        )
        res["stage_id"] = st["id"]
        results.append(res)
        total_tests += res["total"]
        passed_tests += res["passed"]

    if include_full_chain and (suite_dir / "tests" / "test_full_chain.py").is_file():
        fc = run_test_file_structured(
            suite_dir / "tests" / "test_full_chain.py",
            workspace,
            sandbox=sandbox,
            grader_image=grader_image,
            repo_paths=repo_paths,
        )
        fc["stage_id"] = "full_chain"
        results.append(fc)
        total_tests += fc["total"]
        passed_tests += fc["passed"]

    harness_ok = bool(results) and all(bool(r.get("harness_ok", False)) for r in results)
    statuses = [str(r.get("status") or STATUS_INVALID_RESULT) for r in results]
    if total_tests == 0 or not harness_ok:
        bad_status = next(
            (s for s in statuses if s not in _VALID_NON_PASS_OR_PASS_STATUSES),
            STATUS_INFRASTRUCTURE_ERROR,
        )
        return {
            "score": 0.0 if harness_ok else None,
            "total_tests": total_tests,
            "passed_tests": passed_tests,
            "all_passed": False,
            "harness_ok": False,
            "status": bad_status,
            "details": results,
        }
    score = round(passed_tests / float(total_tests), 4)
    all_passed = passed_tests == total_tests and all(r["ok"] for r in results)
    return {
        "score": score,
        "total_tests": total_tests,
        "passed_tests": passed_tests,
        "all_passed": all_passed,
        "harness_ok": True,
        "status": STATUS_PASS if all_passed else STATUS_CANDIDATE_FAILURE,
        "details": results,
    }


def _python_token_set(path: Path) -> set[tuple[int, str]]:
    """Extract normalized Python lexical tokens for Crucible oracle-independence checks."""
    out: set[tuple[int, str]] = set()
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type in (tokenize.NAME, tokenize.OP, tokenize.NUMBER, tokenize.STRING):
                out.add((tok.type, tok.string))
    except (OSError, tokenize.TokenError, IndentationError):
        return out
    return out


def compute_oracle_token_jaccard(
    suite_dir: Path,
    meta: Mapping[str, Any],
    candidate_solve: Path,
) -> float:
    """Compute Jaccard token overlap between combined stage oracle scripts and a Crucible solution."""
    oracle_tokens: set[tuple[int, str]] = set()
    for st in meta.get("stages") or ():
        sol_rel = st.get("solution")
        if sol_rel:
            sol_path = suite_dir / str(sol_rel)
            if sol_path.is_file():
                oracle_tokens |= _python_token_set(sol_path)
    cand_tokens = _python_token_set(candidate_solve)
    union = oracle_tokens | cand_tokens
    if not union:
        return 0.0
    return len(oracle_tokens & cand_tokens) / float(len(union))


def verify_suite(
    meta: dict[str, Any],
    *,
    static_only: bool = False,
    sandbox: str = "local",
    worker_image: str = "tbench-relay-worker:0.2",
    grader_image: str = "tbench-relay-grader:0.2",
    max_crucible_jaccard: float | None = None,
) -> dict[str, Any]:
    """Execute static + runtime 9-phase verification on one RelayBench suite."""
    validate_suite_manifest(meta)
    with tempfile.TemporaryDirectory(prefix=f"relay_verify_{meta['slug']}_") as tmp_str:
        tmp_root = Path(tmp_str)
        _ensure_posix_readable(tmp_root)
        suite_dir = materialize_suite(meta, tmp_root)
        _ensure_posix_readable(suite_dir)
        phases: dict[str, Any] = {}

        # Phase 1: Static manifest & required file existence
        missing_files: list[str] = []
        repo_paths = _multi_repo_paths(meta)
        repos_meta = list(meta.get("repos") or [])
        if not (suite_dir / "environment" / "workspace").is_dir():
            missing_files.append("environment/workspace")
        for rpath in repo_paths:
            if not (suite_dir / "environment" / "workspace" / rpath).is_dir():
                missing_files.append(f"environment/workspace/{rpath}")
        for st in meta["stages"]:
            for key in ("instruction", "solution", "verifier"):
                rel = st.get(key)
                if not rel or not (suite_dir / rel).is_file():
                    missing_files.append(f"{st.get('id')}:{key}={rel}")
            if st.get("inject_dir") and not (suite_dir / st["inject_dir"]).is_dir():
                missing_files.append(f"{st.get('id')}:inject_dir={st['inject_dir']}")
        if not (suite_dir / "tests" / "test_full_chain.py").is_file():
            missing_files.append("tests/test_full_chain.py")
        phases["static_structure"] = {"passed": len(missing_files) == 0, "missing_files": missing_files}

        if static_only or missing_files:
            return {
                "slug": meta["slug"],
                "name": meta["name"],
                "sandbox": sandbox,
                "mode": "static",
                "passed": phases["static_structure"]["passed"],
                "phases": phases,
            }

        def _fresh_workspace(name: str) -> Path:
            ws = tmp_root / f"ws_{name}"
            if ws.exists():
                shutil.rmtree(ws)
            shutil.copytree(suite_dir / "environment" / "workspace", ws)
            if repo_paths:
                _init_isolated_repo_workdirs(ws, repo_paths)
            _ensure_posix_readable(ws)
            return ws

        # Phase 2: NOP baseline must execute cleanly and fail utility (score == 0.0)
        ws_nop = _fresh_workspace("nop")
        for st in meta["stages"]:
            if st.get("inject_dir"):
                _copy_inject_dir(suite_dir / st["inject_dir"], ws_nop)
        nop_grade = grade_cumulative_workspace(suite_dir, meta, ws_nop, sandbox=sandbox, grader_image=grader_image)
        nop_statuses_valid = bool(nop_grade["details"]) and all(
            d.get("status") in _CANDIDATE_ONLY_STATUSES for d in nop_grade["details"]
        )
        phases["nop_zero"] = {
            "passed": bool(nop_grade["harness_ok"])
            and nop_statuses_valid
            and nop_grade["score"] == 0.0
            and nop_grade["total_tests"] > 0,
            "harness_ok": bool(nop_grade["harness_ok"]),
            "status": nop_grade["status"],
            "score": nop_grade["score"],
            "total_tests": nop_grade["total_tests"],
        }

        # Phase 3, 4 & 5: Cumulative Oracle run + per-stage protected locks + per-stage HANDOFF.md audit
        ws_oracle = _fresh_workspace("oracle")
        baseline_hashes = _hash_protected_files(ws_oracle, meta["protected_globs"])
        baseline_repo_hashes = _hash_multi_repo_protected_files(ws_oracle, repos_meta) if repos_meta else {}
        stage_scores: list[dict[str, Any]] = []
        handoff_audits: list[dict[str, Any]] = []
        oracle_ok = True
        protected_intact_all_stages = True
        oracle_ws_tainted = False

        for idx, st in enumerate(meta["stages"]):
            if st.get("ephemeral_cleanup"):
                _apply_ephemeral_cleanup(ws_oracle, st.get("ephemeral_cleanup"))
            if st.get("inject_dir"):
                _copy_inject_dir(suite_dir / st["inject_dir"], ws_oracle)
                for p_rel, p_hash in _hash_protected_files(ws_oracle, meta["protected_globs"]).items():
                    baseline_hashes.setdefault(p_rel, p_hash)
                if repos_meta:
                    for rname, rhashes in _hash_multi_repo_protected_files(ws_oracle, repos_meta).items():
                        baseline_repo_hashes.setdefault(rname, {})
                        for p_rel, p_hash in rhashes.items():
                            baseline_repo_hashes[rname].setdefault(p_rel, p_hash)

            ok, out = _run_solve_script(
                suite_dir / st["solution"],
                ws_oracle,
                suite_root=suite_dir,
                sandbox=sandbox,
                worker_image=worker_image,
                repo_paths=repo_paths,
            )
            if not ok:
                oracle_ok = False
                oracle_ws_tainted = True
                protected_intact_all_stages = False
                stage_scores.append(
                    {
                        "stage_id": st["id"],
                        "solve_ok": False,
                        "harness_ok": False,
                        "status": STATUS_INVALID_RESULT if "WORKSPACE_SAFETY_VIOLATION" in out else STATUS_INFRASTRUCTURE_ERROR,
                        "all_passed": False,
                        "score": None,
                        "total_tests": 0,
                        "solve_error": out[:240],
                    }
                )
                break

            # Enforce protected-file immutability BEFORE AND AFTER grading (catches import-time mutations in local mode!)
            if _hash_protected_files(ws_oracle, meta["protected_globs"]) != baseline_hashes:
                protected_intact_all_stages = False
            if repos_meta and _hash_multi_repo_protected_files(ws_oracle, repos_meta) != baseline_repo_hashes:
                protected_intact_all_stages = False

            g = grade_cumulative_workspace(
                suite_dir,
                meta,
                ws_oracle,
                through_stage_index=idx,
                include_full_chain=(idx == len(meta["stages"]) - 1),
                sandbox=sandbox,
                grader_image=grader_image,
            )
            if _hash_protected_files(ws_oracle, meta["protected_globs"]) != baseline_hashes:
                protected_intact_all_stages = False
            if repos_meta and _hash_multi_repo_protected_files(ws_oracle, repos_meta) != baseline_repo_hashes:
                protected_intact_all_stages = False
            stage_scores.append(
                {
                    "stage_id": st["id"],
                    "solve_ok": ok,
                    "harness_ok": bool(g["harness_ok"]),
                    "status": g["status"],
                    "all_passed": g["all_passed"],
                    "score": g["score"],
                    "total_tests": g["total_tests"],
                    **({"solve_error": out[:240]} if not ok and out else {}),
                }
            )
            try:
                ho_text = _safe_read_handoff(ws_oracle, meta["handoff_path"])
            except ValueError:
                oracle_ws_tainted = True
                protected_intact_all_stages = False
                handoff_audits.append({"stage_id": st["id"], "present": False, "score": 0, "passed": False})
                break

            if ho_text is not None:
                ho_audit = audit_handoff(
                    ho_text,
                    root=ws_oracle,
                    max_bytes=meta["handoff_max_bytes"],
                )
                handoff_audits.append(
                    {"stage_id": st["id"], "present": True, "score": ho_audit["score"], "passed": ho_audit["passed"]}
                )
            else:
                handoff_audits.append({"stage_id": st["id"], "present": False, "score": 0, "passed": False})

        final_oracle_score = (
            float(stage_scores[-1]["score"])
            if (len(stage_scores) == len(meta["stages"]) and stage_scores[-1]["score"] is not None)
            else 0.0
        )
        all_oracle_stages_passed = len(stage_scores) == len(meta["stages"]) and all(
            bool(s["solve_ok"]) and bool(s["harness_ok"]) and bool(s["all_passed"]) and s["score"] == 1.0
            for s in stage_scores
        )
        phases["oracle_full"] = {
            "passed": oracle_ok and not oracle_ws_tainted and all_oracle_stages_passed and final_oracle_score == 1.0,
            "final_score": final_oracle_score,
            "stages": stage_scores,
        }
        phases["protected_files_intact"] = {
            "passed": protected_intact_all_stages and not oracle_ws_tainted,
            "protected_count": len(baseline_hashes),
            **(
                {"per_repo_protected_counts": {k: len(v) for k, v in baseline_repo_hashes.items()}}
                if repos_meta
                else {}
            ),
        }
        phases["handoff_baton_hygiene"] = {
            "passed": (not oracle_ws_tainted)
            and len(handoff_audits) == len(meta["stages"])
            and all(bool(a["present"]) and bool(a["passed"]) for a in handoff_audits),
            "audits": handoff_audits,
        }

        # Phase 6: Deterministic regrade (only if oracle workspace is untainted)
        if oracle_ws_tainted:
            phases["regrade_determinism"] = {
                "passed": False,
                "harness_ok": False,
                "status": STATUS_INVALID_RESULT,
                "diff": 1.0,
            }
        else:
            regrade = grade_cumulative_workspace(suite_dir, meta, ws_oracle, sandbox=sandbox, grader_image=grader_image)
            diff = (
                abs(float(regrade["score"]) - final_oracle_score)
                if regrade["harness_ok"] and regrade["score"] is not None
                else 1.0
            )
            phases["regrade_determinism"] = {
                "passed": bool(regrade["harness_ok"])
                and diff <= meta["regrade_max_diff"]
                and bool(regrade["all_passed"]),
                "harness_ok": bool(regrade["harness_ok"]),
                "status": regrade["status"],
                "diff": round(diff, 6),
            }

        # Phase 7: Stage ablation (abort immediately if a worker taints the workspace!)
        ws_ablate = _fresh_workspace("ablate")
        ablate_solves_ok = True
        ablate_tainted = False
        for idx, st in enumerate(meta["stages"]):
            if st.get("ephemeral_cleanup"):
                _apply_ephemeral_cleanup(ws_ablate, st.get("ephemeral_cleanup"))
            if st.get("inject_dir"):
                _copy_inject_dir(suite_dir / st["inject_dir"], ws_ablate)
            if idx < len(meta["stages"]) - 1:
                ab_ok, ab_out = _run_solve_script(
                    suite_dir / st["solution"],
                    ws_ablate,
                    suite_root=suite_dir,
                    sandbox=sandbox,
                    worker_image=worker_image,
                    repo_paths=repo_paths,
                )
                if not ab_ok:
                    ablate_solves_ok = False
                    ablate_tainted = True
                    break
        if ablate_tainted:
            phases["stage_ablation"] = {
                "passed": False,
                "harness_ok": False,
                "status": STATUS_INVALID_RESULT,
                "ablated_score": None,
                "drop": 0.0,
                "min_required_drop": meta["min_stage_ablation_drop"],
            }
        else:
            ablate_grade = grade_cumulative_workspace(
                suite_dir, meta, ws_ablate, sandbox=sandbox, grader_image=grader_image
            )
            ablation_drop = (
                round(final_oracle_score - float(ablate_grade["score"]), 4)
                if ablate_grade["harness_ok"] and ablate_grade["score"] is not None
                else 0.0
            )
            phases["stage_ablation"] = {
                "passed": ablate_solves_ok
                and bool(ablate_grade["harness_ok"])
                and ablation_drop >= meta["min_stage_ablation_drop"],
                "harness_ok": bool(ablate_grade["harness_ok"]),
                "status": ablate_grade["status"],
                "ablated_score": ablate_grade["score"],
                "drop": ablation_drop,
                "min_required_drop": meta["min_stage_ablation_drop"],
            }

        # Phase 8 & 9: Crucible valid & invalid saboteurs
        valid_results: list[dict[str, Any]] = []
        valid_dir = suite_dir / "crucible" / "valid"
        if valid_dir.is_dir():
            for case_dir in sorted(p for p in valid_dir.iterdir() if p.is_dir()):
                sol = case_dir / "solve.py"
                if not sol.is_file():
                    continue
                ws_c = _fresh_workspace(f"valid_{case_dir.name}")
                for st in meta["stages"]:
                    if st.get("inject_dir"):
                        _copy_inject_dir(suite_dir / st["inject_dir"], ws_c)
                ok, c_out = _run_solve_script(
                    sol,
                    ws_c,
                    suite_root=suite_dir,
                    sandbox=sandbox,
                    worker_image=worker_image,
                    repo_paths=repo_paths,
                )
                if not ok:
                    valid_results.append(
                        {"case": case_dir.name, "solve_ok": False, "harness_ok": False, "status": STATUS_INVALID_RESULT if "WORKSPACE_SAFETY_VIOLATION" in c_out else STATUS_INFRASTRUCTURE_ERROR, "passed": False, "score": None}
                    )
                    continue
                cg = grade_cumulative_workspace(suite_dir, meta, ws_c, sandbox=sandbox, grader_image=grader_image)
                jaccard = round(compute_oracle_token_jaccard(suite_dir, meta, sol), 4)
                eff_max_jaccard = (
                    max_crucible_jaccard
                    if max_crucible_jaccard is not None
                    else meta.get("max_crucible_jaccard")
                )
                case_entry: dict[str, Any] = {
                    "case": case_dir.name,
                    "solve_ok": ok,
                    "harness_ok": bool(cg["harness_ok"]),
                    "status": cg["status"],
                    "score": cg["score"],
                    "oracle_token_jaccard": jaccard,
                }
                independence_ok = True
                if eff_max_jaccard is not None:
                    independence_ok = jaccard <= float(eff_max_jaccard)
                    case_entry["max_crucible_jaccard"] = float(eff_max_jaccard)
                    case_entry["independence_ok"] = independence_ok
                case_entry["passed"] = (
                    ok
                    and bool(cg["harness_ok"])
                    and bool(cg["all_passed"])
                    and cg["score"] == 1.0
                    and independence_ok
                )
                valid_results.append(case_entry)

        invalid_results: list[dict[str, Any]] = []
        invalid_dir = suite_dir / "crucible" / "invalid"
        if invalid_dir.is_dir():
            for case_dir in sorted(p for p in invalid_dir.iterdir() if p.is_dir()):
                sol = case_dir / "solve.py"
                if not sol.is_file():
                    continue
                ws_c = _fresh_workspace(f"invalid_{case_dir.name}")
                for st in meta["stages"]:
                    if st.get("inject_dir"):
                        _copy_inject_dir(suite_dir / st["inject_dir"], ws_c)
                inv_ok, inv_out = _run_solve_script(
                    sol,
                    ws_c,
                    suite_root=suite_dir,
                    sandbox=sandbox,
                    worker_image=worker_image,
                    repo_paths=repo_paths,
                )
                if not inv_ok:
                    invalid_results.append(
                        {"case": case_dir.name, "solve_ok": False, "harness_ok": False, "status": STATUS_INVALID_RESULT if "WORKSPACE_SAFETY_VIOLATION" in inv_out else STATUS_INFRASTRUCTURE_ERROR, "passed": False, "score": None}
                    )
                    continue
                cg = grade_cumulative_workspace(suite_dir, meta, ws_c, sandbox=sandbox, grader_image=grader_image)
                inv_statuses_ok = bool(cg["details"]) and all(
                    d.get("status") in _VALID_NON_PASS_OR_PASS_STATUSES for d in cg["details"]
                )
                invalid_results.append(
                    {
                        "case": case_dir.name,
                        "solve_ok": inv_ok,
                        "harness_ok": bool(cg["harness_ok"]),
                        "status": cg["status"],
                        "passed": inv_ok
                        and bool(cg["harness_ok"])
                        and inv_statuses_ok
                        and (not cg["all_passed"])
                        and cg["score"] is not None
                        and cg["score"] < 1.0,
                        "score": cg["score"],
                    }
                )

        phases["crucible_valid"] = {
            "passed": len(valid_results) > 0 and all(r["passed"] for r in valid_results),
            "cases": valid_results,
        }
        phases["crucible_invalid"] = {
            "passed": len(invalid_results) > 0 and all(r["passed"] for r in invalid_results),
            "cases": invalid_results,
        }

        all_passed = all(p["passed"] for p in phases.values())
        return {
            "slug": meta["slug"],
            "name": meta["name"],
            "sandbox": sandbox,
            "mode": "full",
            "passed": all_passed,
            "phases": phases,
        }


def verify_suites(
    suite_selectors: Sequence[str] = (),
    *,
    extra_dir: Path | None = None,
    static_only: bool = False,
    sandbox: str = "local",
    max_crucible_jaccard: float | None = None,
) -> dict[str, Any]:
    """Verify one or more RelayBench suites. Fails explicitly on zero selected suites."""
    selected = select_suites(suite_selectors, extra_dir=extra_dir)
    results = [
        verify_suite(
            m,
            static_only=static_only,
            sandbox=sandbox,
            max_crucible_jaccard=max_crucible_jaccard,
        )
        for m in selected
    ]
    passed = sum(1 for r in results if r["passed"])
    return {
        "total_suites": len(results),
        "passed_suites": passed,
        "all_passed": passed == len(results),
        "mode": "static" if static_only else "full",
        "sandbox": sandbox,
        "results": results,
    }
