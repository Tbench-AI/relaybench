"""Tests for relay-0.2 timeout profiles, shared chain timeout pool, graceful stump-handoff, and dual scoring."""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from tbench_relay import eval as relay_eval
from tbench_relay.cli import build_parser
from tbench_relay.drivers import CliHarnessSpec, run_cli_harness
from tbench_relay.metrics import aggregate_task_trials, is_clean_pass, is_recovery_pass
from tbench_relay.scaffold import scaffold_new_task
from tbench_relay.suite_validation import validate_suite_manifest
from tbench_relay.suites import select_suites


def _write_two_stage_task(tmp_path: Path, slug: str = "long-horizon-test-relay") -> Path:
    task_dir = scaffold_new_task(slug, out_root=tmp_path, stages=2)
    toml_path = task_dir / "task.toml"
    txt = toml_path.read_text(encoding="utf-8")
    txt = txt.replace('schema_version = "relay-0.1"', 'schema_version = "relay-0.2"')
    txt += textwrap.dedent(
        """

        [agent]
        timeout_sec = 18000

        [relay.profiles.standard]
        chain_timeout_sec = 18000
        stage_timeout_sec = 3600
        handoff_grace_sec = 0
        allow_stage_recovery = false

        [relay.profiles.long_horizon]
        chain_timeout_sec = 57600
        stage_timeout_min_sec = 3600
        stage_timeout_max_sec = 14400
        handoff_grace_sec = 300
        allow_stage_recovery = true
        """
    )
    toml_path.write_text(txt, encoding="utf-8")
    return task_dir


def test_relay02_schema_and_profiles_parse_and_validate(tmp_path: Path) -> None:
    task_dir = _write_two_stage_task(tmp_path)
    meta = select_suites([str(task_dir)])[0]
    assert meta["schema_version"] == "relay-0.2"
    assert meta["agent_timeout_sec"] == 18000.0
    assert meta["profiles"]["standard"]["chain_timeout_sec"] == 18000
    assert meta["profiles"]["long_horizon"]["chain_timeout_sec"] == 57600
    assert meta["profiles"]["long_horizon"]["handoff_grace_sec"] == 300
    assert meta["profiles"]["long_horizon"]["allow_stage_recovery"] is True

    # Invalid profile bounds must fail explicitly
    bad = {
        **meta,
        "profiles": {
            "bad": {"stage_timeout_min_sec": 7200, "stage_timeout_max_sec": 3600},
        },
    }
    with pytest.raises(ValueError, match="stage_timeout_min_sec"):
        validate_suite_manifest(bad)

    bad_bool = {
        **meta,
        "profiles": {
            "bad": {"allow_stage_recovery": "yes"},
        },
    }
    with pytest.raises(ValueError, match="allow_stage_recovery"):
        validate_suite_manifest(bad_bool)

    bad_stage_t = {
        **meta,
        "stages": [{**meta["stages"][0], "timeout_sec": 60000}],
    }
    with pytest.raises(ValueError, match="timeout_sec"):
        validate_suite_manifest(bad_stage_t)


def test_eval_cli_flags_and_profile_defaults(tmp_path: Path) -> None:
    parser = build_parser()
    args = parser.parse_args(
        ["eval", "--profile", "long_horizon", "--chain-timeout", "57600", "--handoff-grace", "300", "--allow-stage-recovery"]
    )
    assert args.profile == "long_horizon"
    assert args.stage_timeout is None
    assert args.chain_timeout == 57600.0
    assert args.handoff_grace == 300.0
    assert args.allow_stage_recovery is True

    task_dir = _write_two_stage_task(tmp_path)
    report = relay_eval.run_evaluation(
        suite_selectors=[str(task_dir)],
        driver="oracle",
        profile="long_horizon",
    )
    ex = report["execution"]
    assert ex["profile"] == "long_horizon"
    assert ex["chain_timeout_sec"] == 57600.0
    assert ex["stage_timeout_sec"] == 14400.0
    assert ex["handoff_grace_sec"] == 300.0
    assert ex["allow_stage_recovery"] is True
    leg0 = report["tasks"][0]["trials"][0]["legs"][0]
    assert leg0["stage_timeout_sec"] == 14400.0
    assert "chain_remaining_sec" in leg0


def test_shared_chain_timeout_exhaustion_triggers_chain_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task_dir = _write_two_stage_task(tmp_path)
    ticks = iter([0.0, 0.0, 12.0, 13.0, 13.0, 14.0])

    # Provide a monotonic clock that jumps past the 10s chain pool before stage 2.
    def fake_monotonic() -> float:
        try:
            return next(ticks)
        except StopIteration:
            return 20.0

    monkeypatch.setattr(relay_eval.time, "monotonic", fake_monotonic)
    report = relay_eval.run_evaluation(
        suite_selectors=[str(task_dir)],
        driver="oracle",
        chain_timeout_sec=10.0,
        stage_timeout_sec=30.0,
    )
    trial = report["tasks"][0]["trials"][0]
    assert len(trial["legs"]) == 2
    assert trial["legs"][0]["stage_ok"] is True
    assert trial["legs"][1]["stage_ok"] is False
    assert trial["legs"][1]["error_code"] == "CHAIN_TIMEOUT"
    assert trial["strict_all_legs_pass"] is False


def test_dual_scoring_stump_recovery_pass_keeps_strict_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task_dir = _write_two_stage_task(tmp_path)
    call_idx = {"n": 0}
    real_run_driver = relay_eval._run_driver_stage

    def patched_driver(ctx: Any, **kwargs: Any) -> Any:
        call_idx["n"] += 1
        outcome = real_run_driver(ctx, **kwargs)
        if call_idx["n"] == 1:
            outcome.fail("CLI_TIMEOUT", "Stage 1 timed out after 3600s.")
            outcome.handoff_yielded = True
            outcome.grace_used = True
        return outcome

    monkeypatch.setattr(relay_eval, "_run_driver_stage", patched_driver)

    report = relay_eval.run_evaluation(
        suite_selectors=[str(task_dir)],
        driver="oracle",
        profile="long_horizon",
    )
    ex = report["execution"]
    ov = report["overall"]
    trial = report["tasks"][0]["trials"][0]

    # Intermediate leg failed cleanly, final leg passed 100%.
    assert trial["legs"][0]["stage_ok"] is False
    assert trial["legs"][0]["stumped_handoff"] is True
    assert trial["legs"][0]["handoff_yielded"] is True
    assert trial["legs"][0]["grace_used"] is True
    assert trial["legs"][1]["stage_ok"] is True
    assert trial["strict_all_legs_pass"] is False
    assert trial["passed"] is False
    assert trial["chain_recovery_pass"] is True
    assert trial["recovered_from_stump"] is True
    assert trial["status"] == "RECOVERED_PASS"
    assert trial["recovery_final_score"] == 1.0
    assert is_clean_pass(trial) is False
    assert is_recovery_pass(trial) is True
    assert ex["leaderboard_eligible"] is False
    assert ov["chain_recovery_passes"] == 1
    assert ov["recovered_from_stump_count"] == 1

    agg = aggregate_task_trials([trial], k=1)
    assert agg["strict_passes"] == 0
    assert agg["chain_recovery_passes"] == 1
    assert agg["recovered_from_stump_count"] == 1


def test_protected_file_tamper_fails_both_strict_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task_dir = _write_two_stage_task(tmp_path)
    real_run_driver = relay_eval._run_driver_stage

    def tamper_driver(ctx: Any, **kwargs: Any) -> Any:
        outcome = real_run_driver(ctx, **kwargs)
        ws: Path = kwargs["workspace"]
        for p in ws.rglob("*.json"):
            p.write_text('{"tampered": true}\n', encoding="utf-8")
            break
        return outcome

    monkeypatch.setattr(relay_eval, "_run_driver_stage", tamper_driver)
    report = relay_eval.run_evaluation(
        suite_selectors=[str(task_dir)],
        driver="oracle",
        profile="long_horizon",
    )
    trial = report["tasks"][0]["trials"][0]
    assert trial["protected_files_intact"] is False
    assert trial["strict_all_legs_pass"] is False
    assert trial["chain_recovery_pass"] is False
    assert trial["recovered_from_stump"] is False
    assert is_recovery_pass(trial) is False


def test_cli_harness_graceful_handoff_flush_and_hard_timeout(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    inst = tmp_path / "instruction.md"
    inst.write_text("do work", encoding="utf-8")

    # Script that polls RELAYBENCH_HANDOFF_DEADLINE_FILE, writes HANDOFF.md, exits 0 cleanly.
    graceful_script = tmp_path / "graceful.py"
    graceful_script.write_text(
        textwrap.dedent(
            """
            import os, pathlib, time
            flag = pathlib.Path(os.environ["RELAYBENCH_HANDOFF_DEADLINE_FILE"])
            ho = pathlib.Path(os.environ["RELAYBENCH_HANDOFF_PATH"])
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if flag.exists():
                    ho.write_text("## Stump Handoff\\nRELAY_STUMP_YIELD\\n", encoding="utf-8")
                    raise SystemExit(0)
                time.sleep(0.05)
            raise SystemExit(1)
            """
        ),
        encoding="utf-8",
    )
    spec_grace = CliHarnessSpec(
        "mock-grace",
        sys.executable,
        lambda _m, _i, _w, _e: [str(graceful_script)],
        (),
    )
    res_grace = run_cli_harness(
        spec_grace,
        model_id="test-model",
        instruction_path=inst,
        instruction_text="do work",
        workspace=workspace,
        timeout_sec=3.0,
        handoff_grace_sec=2.5,
        binary=sys.executable,
    )
    assert res_grace.ok is True
    assert res_grace.timed_out is False
    assert res_grace.grace_used is True
    assert res_grace.handoff_yielded is True
    assert (workspace / "HANDOFF.md").is_file()

    # Script that ignores deadline file must still be hard-killed as CLI_TIMEOUT.
    stubborn_script = tmp_path / "stubborn.py"
    stubborn_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    spec_stub = CliHarnessSpec(
        "mock-stub",
        sys.executable,
        lambda _m, _i, _w, _e: [str(stubborn_script)],
        (),
    )
    res_stub = run_cli_harness(
        spec_stub,
        model_id="test-model",
        instruction_path=inst,
        instruction_text="do work",
        workspace=workspace,
        timeout_sec=1.2,
        handoff_grace_sec=0.5,
        binary=sys.executable,
    )
    assert res_stub.ok is False
    assert res_stub.timed_out is True
    assert res_stub.grace_used is True
    assert res_stub.error_code == "CLI_TIMEOUT"


def test_openrouter_default_branch_forwards_timeout_sec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task_dir = _write_two_stage_task(tmp_path)
    meta = select_suites([str(task_dir)])[0]
    captured: dict[str, Any] = {}

    def fake_provider(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {
            "returned_model": "openai/gpt-4o",
            "cost_usd": 0.0,
            "cost_source": "mock",
            "accounting_complete": True,
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        }

    monkeypatch.setattr(relay_eval, "_provider_run_openrouter_stage", fake_provider)
    ctx = relay_eval._DriverContext(
        driver="openrouter",
        sandbox="local",
        topology="sequential",
        stage_timeout_sec=300.0,
        cli_template=None,
        base_url=None,
        api_base_url=relay_eval.DEFAULT_OPENROUTER_CHAT_URL,
        api_key=None,
        openrouter_api_key="sk-test",
        catalog={},
    )
    from tbench_relay.models import resolve_model

    outcome = relay_eval._run_driver_stage(
        ctx,
        stage=meta["stages"][0],
        spec=resolve_model("openai/gpt-4o", allow_unregistered_provider_slug=True),
        suite_dir=task_dir,
        workspace=tmp_path,
        instruction_path=task_dir / meta["stages"][0]["instruction"],
        protected_globs=(),
        remaining_budget_usd=None,
        stage_timeout_override=1234.0,
    )
    assert outcome.ok is True
    assert captured["timeout_sec"] == 1234.0


def test_real_v6_task_tomls_parse_when_present() -> None:
    base = Path(r"C:\Users\Admin\Desktop\vrijen\RelayBench Tasks")
    if not base.is_dir():
        pytest.skip("vrijen RelayBench Tasks directory not present on this host")
    found = 0
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        tomls = list(child.glob("*/task.toml"))
        for tf in tomls:
            meta = select_suites([str(tf.parent)])[0]
            assert meta["schema_version"] == "relay-0.2"
            assert meta["stage_count"] == 5
            assert meta["agent_timeout_sec"] == 18000.0
            found += 1
    assert found >= 6
