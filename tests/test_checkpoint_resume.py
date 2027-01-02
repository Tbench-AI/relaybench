"""Tests for quota-safe checkpoint/resume, POSIX tar workspace snapshots, --stage-models, and --topology multi_repo."""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import Any

import pytest

from tbench_relay import eval as relay_eval
from tbench_relay.checkpoint import (
    EXIT_PAUSED_QUOTA,
    is_quota_error,
    load_checkpoint,
    parse_stage_models,
    restore_workspace_tar,
    save_workspace_tar,
)
from tbench_relay.cli import main as cli_main
from tbench_relay.scaffold import scaffold_new_task


def test_is_quota_error_structured_without_token_count_false_positives() -> None:
    assert is_quota_error("HTTP_429", "something") is True
    assert is_quota_error("CLI_ERROR", "You have hit your usage limit. Purchase more credits.") is True
    assert is_quota_error("CLI_ERROR", "", stderr="Error: 429 Too Many Requests") is True
    assert is_quota_error("CLI_ERROR", "insufficient_quota on account") is True
    # Must NOT false-positive on bare "429" inside token usage telemetry or benign messages
    assert is_quota_error("CLI_ERROR", '{"output_tokens": 429, "duration_ms": 429}') is False
    assert is_quota_error("CLI_TIMEOUT", "Stage timed out after 3600s") is False


def test_parse_stage_models_heterogeneous_overrides() -> None:
    res = parse_stage_models(
        "1=openai/gpt-5.4, 3=google/gemini-2.5-pro",
        ["deepseek/deepseek-r1"],
        num_stages=3,
    )
    assert res == ["openai/gpt-5.4", "deepseek/deepseek-r1", "google/gemini-2.5-pro"]

    with pytest.raises(ValueError, match="out of range"):
        parse_stage_models("4=openai/gpt-5.4", ["openai/gpt-5.4"], num_stages=3)

    with pytest.raises(ValueError, match="Invalid --stage-models entry"):
        parse_stage_models("bad_spec", ["openai/gpt-5.4"], num_stages=2)


def test_workspace_tar_snapshot_and_dotfile_purge_restore(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (ws / ".env_state").write_text("ok=1\n", encoding="utf-8")
    (ws / "__pycache__").mkdir()
    (ws / "__pycache__" / "junk.pyc").write_bytes(b"\x00\x01")

    tar_path = tmp_path / "snap.tar"
    info = save_workspace_tar(ws, tar_path)
    assert info["file_count"] == 2
    assert len(info["tar_sha256"]) == 64

    # Dirty workspace with stale dotfile + modified file before restore
    (ws / ".stale_hidden").write_text("stale\n", encoding="utf-8")
    (ws / "pkg" / "mod.py").write_text("x = 999\n", encoding="utf-8")

    restored = restore_workspace_tar(ws, tar_path)
    assert restored == 2
    assert not (ws / ".stale_hidden").exists()
    assert (ws / ".env_state").read_text(encoding="utf-8") == "ok=1\n"
    assert (ws / "pkg" / "mod.py").read_text(encoding="utf-8") == "x = 1\n"


def test_restore_workspace_tar_rejects_traversal(tmp_path: Path) -> None:
    bad_tar = tmp_path / "evil.tar"
    with tarfile.open(bad_tar, "w") as tf:
        ti = tarfile.TarInfo(name="../escape.txt")
        ti.size = 0
        tf.addfile(ti)
    with pytest.raises(ValueError, match="traversal|Unsafe"):
        restore_workspace_tar(tmp_path / "ws", bad_tar)


def test_eval_checkpoint_pause_on_quota_and_clean_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_dir = scaffold_new_task("ckpt-resume-relay", out_root=tmp_path, stages=2)
    ckpt_dir = tmp_path / "ckpts"
    real_run_driver = relay_eval._run_driver_stage
    calls: list[str] = []
    fail_stage2 = {"active": True}

    def quota_driver(ctx: Any, **kwargs: Any) -> Any:
        st_id = kwargs["stage"]["id"]
        calls.append(st_id)
        if fail_stage2["active"] and st_id.startswith("02-"):
            out = relay_eval._new_outcome(ctx.driver)
            out.fail("HTTP_429", "You've hit your usage limit. Purchase more credits.")
            return out
        return real_run_driver(ctx, **kwargs)

    monkeypatch.setattr(relay_eval, "_run_driver_stage", quota_driver)

    # First run: stage 1 passes and snapshots; stage 2 hits quota -> PAUSED_QUOTA (exit 42 via CLI)
    out_paused = tmp_path / "paused.json"
    rc1 = cli_main(
        [
            "eval",
            "--suite",
            str(task_dir),
            "--driver",
            "oracle",
            "--stage-models",
            "1=openai/gpt-5.4,2=deepseek/deepseek-r1",
            "--checkpoint-dir",
            str(ckpt_dir),
            "--out",
            str(out_paused),
        ]
    )
    assert rc1 == EXIT_PAUSED_QUOTA
    assert len(calls) == 2
    ckpt_file = ckpt_dir / "ckpt-resume-relay" / "trial_0" / "checkpoint.json"
    ckpt = load_checkpoint(ckpt_file)
    assert ckpt["status"] == "PAUSED_QUOTA"
    assert ckpt["completed_stages"] == [0]
    assert ckpt["paused_stage"] == 1
    assert (ckpt_file.parent / "stage_0_handoff.tar").is_file()
    assert (ckpt_file.parent / "stage_1_paused.tar").is_file()

    # Second run with --resume: skips stage 1 completely and finishes stage 2 cleanly!
    fail_stage2["active"] = False
    calls.clear()
    report = relay_eval.run_evaluation(
        suite_selectors=[str(task_dir)],
        driver="oracle",
        stage_models="1=openai/gpt-5.4,2=deepseek/deepseek-r1",
        checkpoint_dir=ckpt_dir,
        resume=True,
    )
    assert len(calls) == 1
    assert calls[0].startswith("02-")
    ex = report["execution"]
    assert ex["status"] == "COMPLETED"
    assert ex["paused_quota"] is False
    assert ex["resumed_from_checkpoint"] is True
    trial = report["tasks"][0]["trials"][0]
    assert trial["strict_all_legs_pass"] is True
    assert trial["status"] == "PASS"
    assert trial["legs"][0]["identity"]["requested_model"] == "openai/gpt-5.4"
    assert trial["legs"][1]["identity"]["requested_model"] == "deepseek/deepseek-r1"


def test_eval_multi_repo_topology_runs_and_checks_per_repo_locks() -> None:
    report = relay_eval.run_evaluation(
        suite_selectors=["microservice-schema-relay"],
        driver="oracle",
        topology="multi_repo",
    )
    assert report["execution"]["topology_actual"] == "multi_repo"
    assert report["execution"]["all_protected_files_intact"] is True
    trial = report["tasks"][0]["trials"][0]
    assert trial["strict_all_legs_pass"] is True
    assert trial["status"] == "PASS"
