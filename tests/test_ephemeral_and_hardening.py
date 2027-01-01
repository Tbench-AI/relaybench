"""Regression tests for ephemeral_cleanup, stdlib shadowing isolation, task.toml linting, and crucible counts."""

from __future__ import annotations

from pathlib import Path

import pytest

from tbench_relay.crucible import verify_crucible_summary
from tbench_relay.rubric_lint import lint_suite_dir
from tbench_relay.verify import _apply_ephemeral_cleanup, run_test_file_structured


def test_apply_ephemeral_cleanup_removes_declared_dirs_and_blocks_escape(tmp_path: Path):
    ep1 = tmp_path / "ephemeral_s1"
    ep1.mkdir()
    (ep1 / "secret.json").write_text('{"k": 1}\n', encoding="utf-8")
    keep = tmp_path / "keep.txt"
    keep.write_text("ok", encoding="utf-8")

    removed = _apply_ephemeral_cleanup(tmp_path, ["ephemeral_s1", "nonexistent_dir"])
    assert removed == ["ephemeral_s1"]
    assert not ep1.exists()
    assert keep.is_file()

    with pytest.raises(ValueError):
        _apply_ephemeral_cleanup(tmp_path, ["../escape"])


def test_structured_harness_blocks_workspace_stdlib_shadowing(tmp_path: Path):
    # Agent drops malicious /workspace/json.py and /workspace/unittest.py to try to hijack tests
    (tmp_path / "json.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (tmp_path / "unittest.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (tmp_path / "candidate.py").write_text("VAL = 1\n", encoding="utf-8")

    tdir = tmp_path / "_tests"
    tdir.mkdir()
    tf = tdir / "test_sample.py"
    tf.write_text(
        "import json, unittest\n"
        "import candidate\n"
        "class T(unittest.TestCase):\n"
        "    def test_real(self):\n"
        "        self.assertEqual(json.loads('{\"v\": 1}')['v'], candidate.VAL)\n"
        "    def test_fail_on_wrong(self):\n"
        "        self.assertEqual(candidate.VAL, 2)\n",
        encoding="utf-8",
    )
    res = run_test_file_structured(tf, tmp_path, sandbox="local")
    assert res["harness_ok"] is True
    assert res["ok"] is False
    assert res["passed"] == 1
    assert res["total"] == 2


def test_lint_suite_supports_canonical_task_toml(tmp_path: Path):
    suites_root = Path(__file__).resolve().parent.parent / "src" / "tbench_relay" / "suites"
    ledger = suites_root / "ledger-settlement-relay"
    res = lint_suite_dir(ledger)
    assert res["ok"] is True
    assert res["source"] == "task.toml"
    assert res["stage_count"] >= 2


def test_verify_crucible_summary_counts_skip_and_no_ablations():
    controls = [
        {"name": "starter", "reward": 0, "expected": 0},
        {"name": "oracle", "reward": 1, "expected": 1},
        {"name": "oracle-regrade", "reward": 1, "expected": 1},
        {"name": "alt-solution", "reward": 1, "expected": 1},
        {"name": "neg-handoff-ablated", "reward": 0, "expected": 0},
        {"name": "skip-tx-fence", "reward": 0, "expected": 0},
        {"name": "no-wal-crc", "reward": 0, "expected": 0},
    ]
    out = verify_crucible_summary(controls)
    assert out["valid"] is True
    assert out["ablations_total"] == 3
    assert out["ablations_caught"] == 3
