"""Exercise native harness argv, accounting, workspace changes, and provenance offline."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tbench_relay import drivers
from tbench_relay.cli import build_parser, main
from tbench_relay.drivers import CLI_HARNESSES, run_cli_harness
from tbench_relay.drivers._workspace import MAX_DIFF_CHARS
from tbench_relay.eval import run_evaluation

MODEL = "NativeModel:1.2"
SUITE = "ledger-settlement-relay"
SECRET = "sk-proj-fake12345678901234567890"


def _mock_harness(monkeypatch, run):
    class FakeProcess:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            self.kwargs = kwargs
            self.returncode = None
            self.stdout = io.BytesIO()
            self.stderr = io.BytesIO()

        def communicate(self, input=None, timeout=None):
            result = run(self.argv, input=input, timeout=timeout, **self.kwargs)
            self.returncode = result.returncode
            return result.stdout, result.stderr

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(drivers, "subprocess", SimpleNamespace(
        Popen=FakeProcess, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    ))
    monkeypatch.setattr(drivers, "_windows_executable", lambda binary, path: binary)
    monkeypatch.setattr(drivers, "_kill_process_tree", lambda proc: None)


@pytest.fixture
def stage(tmp_path):
    workspace = tmp_path / "work tree"
    workspace.mkdir()
    instruction = tmp_path / "suite tree" / "stages" / "01" / "instruction.md"
    instruction.parent.mkdir(parents=True)
    instruction.write_text('Edit "file"; keep $HOME and & literal.\n', encoding="utf-8")
    return {
        "workspace": workspace,
        "instruction_path": instruction,
        "instruction_text": instruction.read_text(encoding="utf-8"),
    }


@pytest.mark.parametrize(("driver", "binary", "prefix", "file_flag"), [
    ("codex", "codex", ["--ask-for-approval", "never", "exec", "--json"], None),
    ("aider", "aider", ["--yes-always", "--no-git"], "--message-file"),
    ("openhands", "openhands", ["--headless", "--json", "--override-with-envs"], "--file"),
    ("goose", "goose", ["run", "--no-session", "--output-format", "json"], "--instructions"),
])
def test_preset_argv_and_environment(driver, binary, prefix, file_flag, stage, monkeypatch):
    spec = CLI_HARNESSES[driver]
    monkeypatch.delenv(spec.binary_env_var, raising=False)
    assert build_parser().parse_args(["eval", "--driver", driver]).driver == driver
    model_id = "namespace/model;$(literal)"
    custom = "custom executable"
    extra = ["--example-option", 'literal "quoted" argument']
    assert spec.build_argv(model_id, **stage, extra_args=extra)[0] == binary
    monkeypatch.setenv(spec.binary_env_var, custom)
    monkeypatch.setenv("UNRELATED_PRIVATE_TOKEN", "blocked")
    monkeypatch.setenv("LLM_MODEL", "ambient-model")
    if spec.env_keys:
        monkeypatch.setenv(spec.env_keys[0], "test-credential")
    if driver == "aider":
        (stage["workspace"] / "existing file.py").write_text("pass\n", encoding="utf-8")
    suite = stage["instruction_path"].parents[2]
    prompt_paths = []

    def fake_run(argv, **kwargs):
        assert argv[0] == custom
        assert argv[1:1 + len(prefix)] == prefix
        assert argv[argv.index(extra[0]) + 1] == extra[1]
        assert kwargs["cwd"] == stage["workspace"]
        assert kwargs["shell"] is False
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["timeout"] == 7
        assert all(str(suite) not in arg for arg in argv)
        assert "UNRELATED_PRIVATE_TOKEN" not in kwargs["env"]
        assert spec.binary_env_var not in kwargs["env"]
        if spec.env_keys:
            assert kwargs["env"][spec.env_keys[0]] == "test-credential"
        if driver == "openhands":
            assert kwargs["env"]["LLM_MODEL"] == model_id
        else:
            assert "LLM_MODEL" not in kwargs["env"]
            assert argv[argv.index("--model") + 1] == model_id
        if file_flag:
            assert kwargs["stdin"] == subprocess.DEVNULL
            assert kwargs["input"] is None
            prompt = Path(argv[argv.index(file_flag) + 1])
            assert not prompt.resolve().is_relative_to(stage["workspace"].resolve())
            assert not prompt.resolve().is_relative_to(suite.resolve())
            assert prompt.read_text(encoding="utf-8") == stage["instruction_text"]
            prompt_paths.append(prompt)
        else:
            assert kwargs["stdin"] == subprocess.PIPE
            assert kwargs["input"] == stage["instruction_text"]
            assert stage["instruction_text"] not in argv
        if driver == "aider":
            assert kwargs["env"]["COLUMNS"] == "1000"
            assert "--no-check-update" in argv
            assert str(stage["workspace"] / "existing file.py") in argv
        else:
            assert "COLUMNS" not in kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, "", "")

    _mock_harness(monkeypatch, fake_run)
    assert run_cli_harness(spec, model_id=model_id, timeout_sec=7, extra_args=extra, **stage).ok
    assert all(not prompt.parent.exists() for prompt in prompt_paths)
    assert spec.build_argv(model_id, **stage, binary="explicit executable")[0] == "explicit executable"


def _jsonl(*records):
    return "\n".join(map(json.dumps, records))


@pytest.mark.parametrize(("driver", "stdout", "stderr"), [
    ("codex", _jsonl(
        {"type": "thread.started", "model": "configured-before-completion"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Model: fake"}},
        {"type": "turn.completed", "response": {"model": MODEL}, "usage": {"input_tokens": 10, "output_tokens": 4}},
    ), "Total cost (USD): $0.025"),
    ("aider", (
        "Tokens: 7 sent, 2 received. Cost: $0.010 message, $0.010 session.\n"
        "Tokens: 3 sent, 1 cache write, 2 cache hit, 2 received.\nCost: $0.015 message, $0.025 session."
    ), ""),
    ("openhands", _jsonl(
        {"kind": "MessageEvent", "source": "agent", "message": {"model_id": MODEL}},
        {"kind": "ConversationStateUpdateEvent", "key": "stats", "value": {"usage_to_metrics": {
            "agent": {
                "accumulated_token_usage": {"prompt_tokens": 7, "completion_tokens": 3}, "accumulated_cost": 0.02,
            },
            "condenser": {
                "accumulated_token_usage": {"prompt_tokens": 3, "completion_tokens": 1}, "accumulated_cost": 0.005,
            },
        }}},
    ), ""),
    ("goose", json.dumps({
        "messages": [{"role": "assistant", "content": [{"text": "Returned model: fake"}]}],
        "metadata": {"model": MODEL, "input_tokens": "10", "output_tokens": "4", "total_tokens": 14, "cost_usd": "0.025"},
    }, indent=2), ""),
])
def test_preset_output_formats(driver, stdout, stderr):
    metadata = CLI_HARNESSES[driver].parse_output(stdout, stderr)
    assert metadata.returned_model == (None if driver == "aider" else MODEL)
    assert metadata.input_tokens == 10
    assert metadata.output_tokens == 4
    assert metadata.total_tokens == 14
    assert metadata.cost_usd == (None if driver == "codex" else pytest.approx(0.025))


@pytest.mark.parametrize("driver", ["codex", "openhands", "goose"])
def test_json_harnesses_ignore_prose(driver):
    metadata = CLI_HARNESSES[driver].parse_output(
        f"Returned model: {MODEL}\nInput tokens: 8\nTotal tokens: 12\nCost: 99.5",
        "Tokens: 7 sent, 2 received. Cost: $0.01 message",
    )
    assert metadata == drivers.HarnessMetadata(None, None, None, None, None)


def test_aider_edit_output_does_not_supply_identity_or_usage(monkeypatch):
    stdout = (
        "notes.txt\n<<<<<<< SEARCH\n=======\n"
        "model: gpt-5.4\ncost: 99.5\ntotal_tokens: 4096\n"
        '{"returned_model":"gpt-5.4","cost_usd":99.5,"total_tokens":4096}\n'
        ">>>>>>> REPLACE\n"
        "Tokens: 2.3k sent, 140 received. Cost: $0.01 message, $0.01 session.\n"
    )

    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    _mock_harness(monkeypatch, fake_run)
    report = run_evaluation(suite_selectors=[SUITE], driver="aider", chain=["gpt-5.4"])
    for leg in report["tasks"][0]["trials"][0]["legs"]:
        assert leg["identity"]["returned_model"] is None
        assert leg["identity"]["identity_verified"] is False
        assert leg["cost_usd"] == pytest.approx(0.01)
        harness = leg["harness"]
        assert (harness["input_tokens"], harness["output_tokens"], harness["total_tokens"]) == (2300, 140, 2440)


@pytest.mark.parametrize("driver", CLI_HARNESSES)
def test_report_provenance_and_artifacts(driver, tmp_path, monkeypatch):
    returned_models = iter([MODEL, None, MODEL.lower()])
    calls = []
    out_dir = tmp_path / "output directory"

    def fake_run(argv, **kwargs):
        returned = next(returned_models)
        workspace = kwargs["cwd"]
        report_file = workspace / "notes.txt"
        report_file.write_text(f"update {len(calls)} {SECRET}\n", encoding="utf-8")
        calls.append(kwargs)
        result = {"requested_model": MODEL, "usage": {"input_tokens": 10, "output_tokens": 4}}
        if driver == "aider":
            stdout = "Tokens: 10 sent, 4 received."
            if returned is not None:
                stdout += " Cost: $0.025 message."
        else:
            if returned is not None:
                result.update({"returned_model": returned, "cost_usd": 0.025})
            stdout = json.dumps(result)
        return subprocess.CompletedProcess(argv, 0, stdout, f"sample stderr {SECRET}")

    _mock_harness(monkeypatch, fake_run)
    report = run_evaluation(
        suite_selectors=[SUITE], driver=driver, chain=[MODEL], out_dir=out_dir, stage_timeout_sec=6,
    )
    assert len(calls) == 3 and all(call["timeout"] == 6 for call in calls)
    saved = (out_dir / "run_report.json").read_text(encoding="utf-8")
    assert SECRET not in saved
    assert json.loads(saved) == report
    execution = report["execution"]
    assert execution["driver_actual"] == driver
    assert execution["worker_sandbox"] == "host"
    assert execution["provenance"] == "unverified_local"
    assert execution["leaderboard_eligible"] is False
    assert execution["all_identities_verified"] is False
    assert execution["accounting_complete"] is False
    assert execution["all_protected_files_intact"] is True
    assert execution["total_prompt_tokens"] == 30
    assert execution["total_completion_tokens"] == 12
    assert execution["total_spend_usd"] == pytest.approx(0.05)

    legs = report["tasks"][0]["trials"][0]["legs"]
    for idx, (leg, expected) in enumerate(zip(legs, [MODEL, None, MODEL.lower()], strict=True)):
        assert leg["identity"] == {
            "requested_model": MODEL, "resolved_model": MODEL,
            "returned_model": None if driver == "aider" else expected,
            "driver": driver, "identity_verified": driver != "aider" and idx == 0,
        }
        assert leg["stage_ok"] and leg["protected_files_intact"]
        assert leg["cost_usd"] == (None if idx == 1 else 0.025)
        result = leg["harness"]
        assert result["exit_code"] == 0 and not result["timed_out"] and result["ok"]
        assert (result["input_tokens"], result["output_tokens"], result["total_tokens"]) == (10, 4, 14)
        assert result["workspace_diff"]["added" if idx == 0 else "changed"] == ["notes.txt"]
        log = (out_dir / result["artifacts"]["log"]).read_text(encoding="utf-8")
        diff = (out_dir / result["artifacts"]["workspace_diff"]).read_text(encoding="utf-8")
        assert "exit_code=0" in log and "sample stderr [REDACTED_API_KEY]" in log
        assert f"+update {idx} [REDACTED_API_KEY]" in diff and SECRET not in diff


def test_cli_out_dir_keeps_legacy_out(tmp_path, monkeypatch):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, json.dumps({"returned_model": MODEL}), "")

    _mock_harness(monkeypatch, fake_run)
    out_dir = tmp_path / "bundle"
    report_path = tmp_path / "explicit.json"
    assert main([
        "eval", "--suite", SUITE, "--driver", "codex", "--chain", MODEL,
        "--out-dir", str(out_dir), "--out", str(report_path),
    ]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert json.loads((out_dir / "run_report.json").read_text(encoding="utf-8")) == report
    assert report["execution"]["all_identities_verified"] is True


@pytest.mark.parametrize(("failure", "code", "exit_code", "timed_out"), [
    ("timeout", "CLI_TIMEOUT", None, True),
    ("drain-timeout", "CLI_TIMEOUT", None, True),
    ("nonzero", "CLI_ERROR", 7, False),
    ("missing", "CLI_BINARY_NOT_FOUND", None, False),
])
def test_subprocess_failures(failure, code, exit_code, timed_out, monkeypatch, stage):
    credential = "custom-provider-credential"
    monkeypatch.setenv("OPENAI_API_KEY", credential)
    killed = []

    def fake_run(argv, **kwargs):
        stdout = f'{SECRET} {credential}\n{{"usage": {{"input_tokens": 8}}}}\n'
        stderr = f"{credential} failure details"
        if timed_out:
            if kwargs["input"] is not None:
                (kwargs["cwd"] / "partial.py").write_text("pass\n", encoding="utf-8")
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=stdout.encode(), stderr=stderr.encode())
            assert killed == [argv] and kwargs["timeout"] == 1
            if failure == "drain-timeout":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            return subprocess.CompletedProcess(argv, 1, stdout, stderr)
        if failure == "missing":
            raise FileNotFoundError(credential)
        return subprocess.CompletedProcess(argv, 7, stdout, stderr)

    _mock_harness(monkeypatch, fake_run)
    monkeypatch.setattr(drivers, "_kill_process_tree", lambda proc: killed.append(proc.argv))
    result = run_cli_harness(CLI_HARNESSES["codex"], model_id=MODEL, timeout_sec=2, **stage)
    assert (result.error_code, result.exit_code, result.timed_out, result.ok) == (code, exit_code, timed_out, False)
    assert result.metadata.returned_model is None
    assert SECRET not in result.stdout_excerpt
    assert credential not in result.stdout_excerpt + result.stderr_excerpt + (result.error or "")
    if failure != "missing":
        assert result.metadata.input_tokens == 8
        assert "[REDACTED_API_KEY]" in result.stdout_excerpt
        assert "failure details" in result.stderr_excerpt
    if timed_out:
        assert result.workspace_diff.added == ["partial.py"]


def test_timeout_kills_grandchild_before_workspace_snapshot(stage, tmp_path):
    # Run a wrapper, its child, and a grandchild that would edit the workspace later.
    script = tmp_path / "harness.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        "depth = int(sys.argv[1]) if len(sys.argv) > 1 else 0\n"
        "if depth < 2:\n"
        "    subprocess.run([sys.executable, __file__, str(depth + 1)], check=True)\n"
        "else:\n"
        "    Path('started.txt').touch()\n"
        "    time.sleep(3)\n"
        "    Path('late.txt').touch()\n",
        encoding="utf-8",
    )
    spec = replace(CLI_HARNESSES["codex"], _argv=lambda *_: [str(script)])
    result = run_cli_harness(spec, model_id=MODEL, binary=sys.executable, timeout_sec=2, **stage)
    assert result.timed_out and result.error_code == "CLI_TIMEOUT"
    assert result.workspace_diff.added == ["started.txt"]
    time.sleep(3)
    assert not (stage["workspace"] / "late.txt").exists()


def test_workspace_diff_is_bounded_and_ignores_metadata(stage, monkeypatch):
    workspace = stage["workspace"]
    (workspace / "protected.txt").write_text("locked\n", encoding="utf-8")
    (workspace / "gone.txt").write_text("remove\n", encoding="utf-8")
    (workspace / "edited.txt").write_bytes(b"old\n")
    (workspace / ".git").mkdir()

    def fake_run(argv, **kwargs):
        (workspace / "gone.txt").unlink()
        (workspace / "edited.txt").write_bytes(b"new\n")
        (workspace / ".git" / "index").write_bytes(b"ignore")
        (workspace / ".aider.chat.history.md").write_text("ignore\n", encoding="utf-8")
        (workspace / "picture.dat").write_bytes(b"\x00\x01")
        for idx in range(4):
            (workspace / f"z{idx}.txt").write_text("new line\n" * 1_400, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    _mock_harness(monkeypatch, fake_run)
    result = run_cli_harness(CLI_HARNESSES["aider"], model_id=MODEL, **stage)
    delta = result.workspace_diff
    assert delta.added == ["picture.dat", "z0.txt", "z1.txt", "z2.txt", "z3.txt"]
    assert delta.changed == ["edited.txt"]
    assert delta.deleted == ["gone.txt"]
    assert delta.truncated and len(delta.unified_diff) <= MAX_DIFF_CHARS
    assert "-old\n+new\n" in delta.unified_diff
    assert "--- a/gone.txt\n+++ /dev/null\n" in delta.unified_diff
    assert "Binary or large file: picture.dat" in delta.unified_diff
    assert (workspace / "protected.txt").read_text(encoding="utf-8") == "locked\n"


def test_preset_reports_protected_file_violations(monkeypatch):
    def fake_run(argv, **kwargs):
        (kwargs["cwd"] / "config" / "suite_spec.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"returned_model": MODEL}), "")

    _mock_harness(monkeypatch, fake_run)
    report = run_evaluation(suite_selectors=[SUITE], driver="codex", chain=[MODEL])
    assert not report["execution"]["all_protected_files_intact"]
    leg = report["tasks"][0]["trials"][0]["legs"][0]
    assert leg["error_code"] == "PROTECTED_FILE_VIOLATION"
    assert not leg["stage_ok"] and not leg["protected_files_intact"]
    assert leg["harness"]["workspace_diff"]["changed"] == ["config/suite_spec.json"]


def test_configuration_and_ambiguous_models_do_not_prove_identity():
    spec = CLI_HARNESSES["codex"]
    startup_only = _jsonl(
        {"type": "system", "subtype": "init", "model": MODEL},
        {"type": "result", "requested_model": MODEL, "result": f"Model: {MODEL}"},
    )
    assert spec.parse_output(startup_only).returned_model is None
    mixed = {"modelUsage": {MODEL: {}, "other-model": {}}, "usage": {"input_tokens": True, "output_tokens": -3}}
    assert spec.parse_output(json.dumps(mixed)).returned_model is None
    assert spec.parse_output(json.dumps(mixed)).total_tokens is None


def test_aider_parses_long_cache_hit_summary_line():
    line = "Tokens: 12k sent, 1.5k cache write, 10k cache hit, 1.2k received. Cost: $0.12 message, $0.17 session."
    assert len(line) > 80
    metadata = CLI_HARNESSES["aider"].parse_output(line)
    assert (metadata.input_tokens, metadata.output_tokens, metadata.total_tokens) == (12_000, 1_200, 13_200)
    assert metadata.cost_usd == pytest.approx(0.17)


def test_keyboard_interrupt_kills_process_tree_and_propagates(stage, monkeypatch):
    events = []

    class FakeProcess:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            self.returncode = None

        def communicate(self, input=None, timeout=None):
            raise KeyboardInterrupt

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            raise subprocess.TimeoutExpired(self.argv, timeout)

    monkeypatch.setattr(drivers, "subprocess", SimpleNamespace(
        Popen=FakeProcess, PIPE=subprocess.PIPE, DEVNULL=subprocess.DEVNULL,
        TimeoutExpired=subprocess.TimeoutExpired,
    ))
    monkeypatch.setattr(drivers, "_windows_executable", lambda binary, path: binary)
    monkeypatch.setattr(drivers, "_kill_process_tree", lambda proc: events.append(("kill", proc.argv)))

    with pytest.raises(KeyboardInterrupt):
        run_cli_harness(CLI_HARNESSES["codex"], model_id=MODEL, timeout_sec=5, **stage)

    assert len(events) == 2
    assert events[0][0] == "kill"
    assert events[1] == ("wait", 1)


def test_kill_process_tree_ignores_permission_error_on_posix(monkeypatch):
    if drivers.os.name == "nt":
        pytest.skip("POSIX killpg behavior")

    def raise_perm(_pid, _sig):
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(drivers.os, "killpg", raise_perm)
    drivers._kill_process_tree(SimpleNamespace(pid=12345))


def test_windows_batch_wrappers_are_rejected(monkeypatch):
    monkeypatch.setattr(drivers.shutil, "which", lambda binary, path: "codex.cmd")
    with pytest.raises(OSError, match="native executable"):
        drivers._windows_executable("codex", "")
