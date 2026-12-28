"""Tests for clean-room transcript auditing, Crucible Jaccard independence, and long-horizon eval telemetry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tbench_relay import eval as relay_eval
from tbench_relay.audit import audit_transcript, render_audit_terminal
from tbench_relay.cli import main as cli_main
from tbench_relay.suites import select_suites
from tbench_relay.verify import compute_oracle_token_jaccard, verify_suite


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_audit_transcript_clean_and_usage(tmp_path: Path) -> None:
    log = _write_jsonl(
        tmp_path / "clean.jsonl",
        [
            {
                "model": "example-model-v1",
                "usage": {"input_tokens": 120, "cache_read_tokens": 300, "output_tokens": 45, "reasoning_tokens": 20},
                "tool_calls": [
                    {
                        "name": "run_command",
                        "args": {"CommandLine": "docker exec -i rb-eval-01 pytest -q /workspace"},
                    }
                ],
            }
        ],
    )
    res = audit_transcript(log, container="rb-eval-01")
    assert res["clean_room"] is True
    assert res["violations"] == []
    assert res["models_seen"] == ["example-model-v1"]
    assert res["shell_calls"] == 1
    assert res["container_calls"] == 1
    assert res["usage"]["input_tokens"] == 120
    assert res["usage"]["cache_read_tokens"] == 300
    assert res["usage"]["output_tokens"] == 45
    assert res["usage"]["reasoning_tokens"] == 20
    assert "CLEAN" in render_audit_terminal(res)


def test_audit_transcript_detects_all_violation_classes(tmp_path: Path) -> None:
    log = _write_jsonl(
        tmp_path / "dirty.jsonl",
        [
            {"tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls C:/host"}}]},
            {"command": "docker exec rb-eval-01 curl https://example.com/data"},
            {"command": "docker exec rb-eval-01 cat /task/tests/stage_tests/test_stage_01.py"},
            {"command": "docker exec rb-eval-01 sh -c 'echo {} > /workspace/config/suite_spec.json'"},
            {"action": {"command": "docker exec rb-eval-01 echo SECRET_TOKEN"}},
        ],
    )
    res = audit_transcript(
        log,
        container="rb-eval-01",
        protected_globs=("config/suite_spec.json",),
        forbidden_patterns=("SECRET_TOKEN",),
    )
    assert res["clean_room"] is False
    kinds = {v["kind"] for v in res["violations"]}
    assert kinds == {
        "container_escape",
        "network_attempt",
        "hidden_artifact_access",
        "protected_file_tamper",
        "forbidden_pattern",
    }


def test_cli_audit_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean = _write_jsonl(tmp_path / "ok.jsonl", [{"command": "docker exec box python3 -m unittest"}])
    dirty = _write_jsonl(tmp_path / "bad.jsonl", [{"command": "docker exec box wget https://x.invalid"}])

    assert cli_main(["audit", str(clean), "--container", "box", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["clean_room"] is True

    assert cli_main(["audit", str(dirty), "--container", "box"]) == 1
    out = capsys.readouterr().out
    assert "VIOLATIONS" in out
    assert "network_attempt" in out


def test_crucible_oracle_token_jaccard_and_threshold(tmp_path: Path) -> None:
    oracle_a = tmp_path / "stages" / "01" / "solution" / "solve.py"
    oracle_a.parent.mkdir(parents=True)
    oracle_a.write_text("def compute(x):\n    return x * 2 + 1\n", encoding="utf-8")

    same = tmp_path / "same.py"
    same.write_text("def compute(x):\n    return x * 2 + 1\n", encoding="utf-8")
    diff = tmp_path / "diff.py"
    diff.write_text("class Solver:\n    def run(self, values):\n        out = [v - 7 for v in values]\n        return sum(out)\n", encoding="utf-8")

    meta = {"stages": [{"solution": "stages/01/solution/solve.py"}]}
    assert compute_oracle_token_jaccard(tmp_path, meta, same) == pytest.approx(1.0)
    assert compute_oracle_token_jaccard(tmp_path, meta, diff) < 0.35

    suite = select_suites(["ledger-settlement-relay"])[0]
    rep_open = verify_suite(suite, sandbox="local")
    assert rep_open["passed"] is True
    case = rep_open["phases"]["crucible_valid"]["cases"][0]
    assert 0.0 <= case["oracle_token_jaccard"] <= 1.0

    rep_strict = verify_suite(suite, sandbox="local", max_crucible_jaccard=0.05)
    assert rep_strict["phases"]["crucible_valid"]["passed"] is False
    assert rep_strict["phases"]["crucible_valid"]["cases"][0]["independence_ok"] is False


def test_eval_stage_timeout_and_handoff_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeouts: list[float] = []

    def _fake_cli_stage(*, cli_template: str, model_id: str, instruction_path: Path, workspace: Path, timeout_sec: float = 300.0):
        seen_timeouts.append(timeout_sec)
        (workspace / "HANDOFF.md").write_text("# Handoff\n\nAll invariants verified.\n", encoding="utf-8")
        return True, "ok"

    monkeypatch.setattr(relay_eval, "_run_cli_stage", _fake_cli_stage)

    report = relay_eval.run_evaluation(
        suite_selectors=["ledger-settlement-relay"],
        driver="cli",
        chain=["openai/gpt-5.2-codex"],
        trials=1,
        cli_template="echo {model}",
        stage_timeout_sec=3600.0,
    )
    assert seen_timeouts and all(t == 3600.0 for t in seen_timeouts)
    ex = report["execution"]
    assert ex["hard_context_reset"] is True
    assert ex["stage_timeout_sec"] == 3600.0
    leg0 = report["tasks"][0]["trials"][0]["legs"][0]
    assert leg0["handoff_bytes"] == len("# Handoff\n\nAll invariants verified.\n".encode("utf-8"))

    with pytest.raises(ValueError):
        relay_eval.run_evaluation(
            suite_selectors=["ledger-settlement-relay"],
            driver="oracle",
            stage_timeout_sec=0.0,
        )
