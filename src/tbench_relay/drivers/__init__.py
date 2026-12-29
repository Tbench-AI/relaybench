"""Native, non-interactive CLI harness adapters for host evaluations."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

from ..providers.openrouter import sanitize_public_error
from ..verify import _coerce_text, _safe_local_env
from ._parsing import HarnessMetadata, parse_output
from ._workspace import WorkspaceDiff, snapshot, workspace_diff, workspace_files

_ArgvBuilder = Callable[[str, Path, Path, Sequence[str]], list[str]]


@dataclass(frozen=True, slots=True)
class CliHarnessSpec:
    name: str
    default_binary: str
    _argv: _ArgvBuilder
    env_keys: tuple[str, ...]
    stdin_prompt: bool = False
    model_env_var: str | None = None

    @property
    def binary_env_var(self) -> str:
        return f"RELAYBENCH_{self.name.upper().replace('-', '_')}_BIN"

    def build_argv(
        self,
        model_id: str,
        instruction_path: Path,
        instruction_text: str,
        workspace: Path,
        extra_args: Sequence[str] | None = None,
        *,
        binary: str | None = None,
    ) -> list[str]:
        """Build literal argv. Text-based presets receive instruction_text via stdin."""
        if not model_id or model_id.startswith("-") or "\x00" in model_id:
            raise ValueError("Expected a non-empty model ID that does not start with '-'.")
        executable = binary or os.environ.get(self.binary_env_var) or self.default_binary
        return [executable, *self._argv(model_id, instruction_path.absolute(), workspace, extra_args or ())]

    def parse_output(self, stdout: str, stderr: str = "") -> HarnessMetadata:
        return parse_output(self.name, stdout, stderr)


@dataclass(frozen=True, slots=True)
class CliHarnessResult:
    exit_code: int | None
    timed_out: bool
    metadata: HarnessMetadata
    stdout_excerpt: str
    stderr_excerpt: str
    workspace_diff: WorkspaceDiff | None
    error_code: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error_code is None


def _codex(model: str, _: Path, _workspace: Path, extra: Sequence[str]) -> list[str]:
    return [
        "--ask-for-approval", "never", "exec", "--json", "--ephemeral", "--skip-git-repo-check",
        "--sandbox", "workspace-write", "--model", model, *extra, "-",
    ]


def _aider(model: str, instructions: Path, workspace: Path, extra: Sequence[str]) -> list[str]:
    return [
        "--yes-always", "--no-git", "--no-gitignore", "--no-pretty", "--no-stream", "--no-check-update",
        "--no-restore-chat-history", "--chat-history-file", os.devnull,
        "--model", model, "--message-file", str(instructions), *extra, "--",
        *[str(path.absolute()) for path in workspace_files(workspace) if _aider_text_file(path)],
    ]


def _aider_text_file(path: Path) -> bool:
    with path.open("rb") as stream:
        return b"\0" not in stream.read(4096)


def _openhands(_model: str, instructions: Path, _workspace: Path, extra: Sequence[str]) -> list[str]:
    # OpenHands takes the model via LLM_MODEL with --override-with-envs.
    return ["--headless", "--json", "--override-with-envs", "--file", str(instructions), *extra]


def _goose(model: str, instructions: Path, _workspace: Path, extra: Sequence[str]) -> list[str]:
    return [
        "run", "--no-session", "--output-format", "json", "--model", model,
        "--instructions", str(instructions), *extra,
    ]


_PROVIDER_KEYS = ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY")
CLI_HARNESSES: Mapping[str, CliHarnessSpec] = MappingProxyType({
    "codex": CliHarnessSpec("codex", "codex", _codex, ("CODEX_API_KEY", "OPENAI_API_KEY"), True),
    "aider": CliHarnessSpec("aider", "aider", _aider, _PROVIDER_KEYS),
    "openhands": CliHarnessSpec(
        "openhands", "openhands", _openhands, ("LLM_API_KEY", "LLM_BASE_URL"), model_env_var="LLM_MODEL",
    ),
    "goose": CliHarnessSpec("goose", "goose", _goose, (*_PROVIDER_KEYS, "GOOSE_PROVIDER")),
})


def _windows_executable(binary: str, path: str | None) -> str:
    resolved = shutil.which(binary, path=path)
    if resolved is None:
        raise FileNotFoundError("Harness executable was not found.")
    if Path(resolved).suffix.lower() in {".cmd", ".bat"}:
        raise OSError("A native executable is required on Windows.")
    return resolved


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def run_cli_harness(
    spec: CliHarnessSpec,
    *,
    model_id: str,
    instruction_path: Path,
    instruction_text: str,
    workspace: Path,
    timeout_sec: float = 300.0,
    extra_args: Sequence[str] | None = None,
    binary: str | None = None,
) -> CliHarnessResult:
    """Run one stage and retain only scrubbed output excerpts and workspace changes."""
    workspace = workspace.absolute()
    env = _safe_local_env(extra={key: os.environ[key] for key in spec.env_keys if key in os.environ})
    secrets = {
        env[key] for key in spec.env_keys
        if key in env and env[key] and key.endswith(("_KEY", "_TOKEN"))
    }
    secret_spellings = sorted(secrets | {json.dumps(secret)[1:-1] for secret in secrets}, key=len, reverse=True)

    home = Path.home()
    home_prefix = str(home)
    home_spellings = {home_prefix, json.dumps(home_prefix)[1:-1], home.as_posix()}
    if home == home.parent:
        home_spellings.clear()

    def redact(text: str, *, max_chars: int | None = None) -> str:
        for secret in secret_spellings:
            text = text.replace(secret, "[REDACTED_API_KEY]")
        for prefix in sorted(home_spellings, key=len, reverse=True):
            text = text.replace(prefix, "[REDACTED_USER_PATH]")
        return sanitize_public_error(text, max_chars=max_chars)

    if spec.model_env_var:
        env[spec.model_env_var] = model_id
    if spec.name == "aider":
        env["COLUMNS"] = "1000"

    stdout, stderr, exit_code = "", "", None
    error_code = error = None
    timed_out = False
    before = None
    try:
        before = snapshot(workspace)
        prompt_dir = nullcontext() if spec.stdin_prompt else tempfile.TemporaryDirectory(prefix="relaybench-prompt-")
        with prompt_dir as directory:
            if directory is not None:
                instruction_path = Path(directory) / "instruction.md"
                instruction_path.write_text(instruction_text, encoding="utf-8", newline="\n")
            argv = spec.build_argv(model_id, instruction_path, instruction_text, workspace, extra_args, binary=binary)
            if os.name == "nt":
                argv[0] = _windows_executable(argv[0], env.get("PATH"))
            proc = subprocess.Popen(
                argv, cwd=workspace, env=env, encoding="utf-8", errors="replace", shell=False,
                stdin=subprocess.PIPE if spec.stdin_prompt else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=os.name != "nt",
            )
            try:
                stdout, stderr = proc.communicate(instruction_text if spec.stdin_prompt else None, timeout=timeout_sec)
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                error_code, error = "CLI_TIMEOUT", f"Harness timed out after {timeout_sec:g}s."
                _kill_process_tree(proc)
                try:
                    stdout, stderr = proc.communicate(timeout=1)
                except subprocess.TimeoutExpired as drain_exc:
                    stdout = _coerce_text(drain_exc.stdout if drain_exc.stdout is not None else exc.stdout)
                    stderr = _coerce_text(drain_exc.stderr if drain_exc.stderr is not None else exc.stderr)
                    # POSIX has no pipe reader threads that could block close().
                    if os.name != "nt":
                        proc.stdout.close()
                        proc.stderr.close()
                    proc.poll()
            except BaseException:
                _kill_process_tree(proc)
                try:
                    proc.wait(timeout=1)
                except (subprocess.TimeoutExpired, OSError):
                    pass
                raise
            else:
                exit_code = proc.returncode
                if exit_code:
                    error_code, error = "CLI_ERROR", f"Harness exited with code {exit_code}."
    except FileNotFoundError:
        error_code, error = "CLI_BINARY_NOT_FOUND", f"Harness executable for {spec.name} was not found."
    except OSError as exc:
        error_code, error = "CLI_OS_ERROR", redact(f"Harness could not run: {exc}", max_chars=300)

    changes = None
    if before is not None:
        try:
            changes = workspace_diff(before, snapshot(workspace), redact)
        except OSError as exc:
            if error_code is None:
                error_code = "CLI_DIFF_ERROR"
                error = redact(f"Could not capture workspace changes: {exc}", max_chars=300)

    metadata = spec.parse_output(stdout, stderr)
    if metadata.returned_model and redact(metadata.returned_model) != metadata.returned_model:
        metadata = replace(metadata, returned_model=None)
    return CliHarnessResult(
        exit_code, timed_out, metadata, redact(stdout, max_chars=300), redact(stderr, max_chars=300),
        changes, error_code, error,
    )
