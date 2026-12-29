"""Regression tests for suite manifest/tree validation, hardened verifier harness, and phase checks."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tbench_relay.scaffold import scaffold_new_task
from tbench_relay.suite_validation import validate_directory_tree, validate_suite_manifest
from tbench_relay.suites import select_suites
from tbench_relay.verify import (
    STATUS_CANDIDATE_FAILURE,
    STATUS_PASS,
    STATUS_TIMEOUT,
    STATUS_VERIFIER_ERROR,
    run_test_file_structured,
    verify_suite,
)


def test_manifest_validation_rejects_traversal_duplicate_stages_and_bad_bounds() -> None:
    base = select_suites(["ledger-settlement-relay"])[0]

    bad_path = {**base, "handoff_path": "../escape.md"}
    with pytest.raises(ValueError, match="disallowed path segments"):
        validate_suite_manifest(bad_path)

    dup_stage = {**base, "stages": [base["stages"][0], base["stages"][0]]}
    with pytest.raises(ValueError, match="duplicate stage id"):
        validate_suite_manifest(dup_stage)

    bad_drop = {**base, "min_stage_ablation_drop": 0.0}
    with pytest.raises(ValueError, match="min_stage_ablation_drop"):
        validate_suite_manifest(bad_drop)


def test_directory_tree_validation_rejects_depth_and_size_bounds(tmp_path: Path) -> None:
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / "f.txt").write_text("hi", encoding="utf-8")

    with pytest.raises(ValueError, match="max directory depth"):
        validate_directory_tree(tmp_path, max_depth=2)

    with pytest.raises(ValueError, match="max size"):
        validate_directory_tree(tmp_path, max_file_bytes=1)


def test_grader_harness_scrubs_argv_env_and_api_keys_and_isolates_stdout(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-secret-should-not-leak-to-candidate")
    # Candidate module prints unterminated stdout noise and tries to read OPENROUTER_API_KEY / _RELAY_RESULT_NONCE
    (tmp_path / "sneaky.py").write_text(
        "import os, sys\n"
        "sys.stdout.write('unterminated candidate progress...')\n"
        "LEAKED_ENV = os.environ.get('_RELAY_RESULT_NONCE')\n"
        "LEAKED_KEY = os.environ.get('OPENROUTER_API_KEY')\n"
        "LEAKED_ARGV = list(sys.argv)\n",
        encoding="utf-8",
    )
    tf = tmp_path / "test_sneaky.py"
    tf.write_text(
        "import unittest, sneaky\n"
        "class TestSneaky(unittest.TestCase):\n"
        "    def test_nonce_and_keys_not_exposed(self):\n"
        "        self.assertIsNone(sneaky.LEAKED_ENV)\n"
        "        self.assertIsNone(sneaky.LEAKED_KEY)\n"
        "        self.assertEqual(len(sneaky.LEAKED_ARGV), 1)\n",
        encoding="utf-8",
    )
    res = run_test_file_structured(tf, tmp_path, sandbox="local")
    assert res["ok"] is True
    assert res["status"] == STATUS_PASS
    assert res["harness_ok"] is True

    # SyntaxError in test file itself must be classified as VERIFIER_ERROR (harness_ok=False)
    broken_tf = tmp_path / "test_broken.py"
    broken_tf.write_text("class Broken(unittest.TestCase:\n    def test_x(self): pass\n", encoding="utf-8")
    broken_res = run_test_file_structured(broken_tf, tmp_path, sandbox="local")
    assert broken_res["ok"] is False
    assert broken_res["harness_ok"] is False
    assert broken_res["status"] == STATUS_VERIFIER_ERROR
    assert broken_res["score"] is None


def test_grader_timeout_returns_explicit_timeout_status_and_cleans_docker_container(
    tmp_path: Path, monkeypatch
) -> None:
    tf = tmp_path / "test_ok.py"
    tf.write_text(
        "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): self.assertTrue(True)\n",
        encoding="utf-8",
    )
    removed: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["docker", "rm", "-f"]:
            removed.append(cmd[3])
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    res = run_test_file_structured(tf, tmp_path, sandbox="docker", timeout_sec=1.0)
    assert res["ok"] is False
    assert res["harness_ok"] is False
    assert res["status"] == STATUS_TIMEOUT
    assert res["score"] is None
    assert len(removed) == 1
    assert removed[0].startswith("relay-grader-")


def test_verify_suite_fails_if_intermediate_oracle_stage_or_handoff_fails(tmp_path: Path) -> None:
    task_dir = scaffold_new_task("intermediate-check-relay", out_root=tmp_path, stages=2)
    # Break Stage 01 so Stage 01 fails, while Stage 02 overwrites module and passes everything
    st1_solve = task_dir / "stages" / "01-stage-1" / "solution" / "solve.py"
    st1_solve.write_text(
        st1_solve.read_text(encoding="utf-8").replace("return int(value) * {scale}", "return 0"),
        encoding="utf-8",
    )
    meta = select_suites([str(task_dir)])[0]
    report = verify_suite(meta, sandbox="local")
    assert report["passed"] is False
    assert report["phases"]["oracle_full"]["passed"] is False
    assert report["phases"]["oracle_full"]["stages"][0]["all_passed"] is False
    assert report["phases"]["oracle_full"]["stages"][0]["status"] == STATUS_CANDIDATE_FAILURE


class _ReparsePointStat:
    def __init__(self, real: os.stat_result) -> None:
        self._real = real
        self.st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _mark_as_reparse_point(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    real_lstat = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        result = real_lstat(path, *args, **kwargs)
        return _ReparsePointStat(result) if Path(os.fsdecode(path)) == target else result

    monkeypatch.setattr(os, "lstat", lstat)


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (root / "__pycache__" / "nested").mkdir(parents=True)
    (root / "__pycache__" / "mod.pyc").write_bytes(b"cache")
    return root.resolve()


def test_directory_tree_validation_rejects_a_directory_junction(tmp_path: Path, monkeypatch) -> None:
    root = _tree(tmp_path)
    assert validate_directory_tree(root, ignore_cache=True)["files"] == 1
    monkeypatch.setattr(os.path, "isjunction", lambda path: Path(path) == root / "pkg", raising=False)
    with pytest.raises(ValueError, match="reparse-point directory: pkg"):
        validate_directory_tree(root, ignore_cache=True)


def test_directory_tree_validation_rejects_a_junction_inside_an_ignored_directory(
    tmp_path: Path, monkeypatch
) -> None:
    root = _tree(tmp_path)
    monkeypatch.setattr(
        os.path, "isjunction", lambda path: Path(path) == root / "__pycache__" / "nested", raising=False
    )
    with pytest.raises(ValueError, match="disallowed entry in __pycache__ dir: nested"):
        validate_directory_tree(root, ignore_cache=True)


@pytest.mark.parametrize(
    ("relative", "message"),
    [
        ("pkg", "reparse-point directory: pkg"),
        ("pkg/mod.py", "reparse-point file: pkg/mod.py"),
        ("__pycache__/mod.pyc", "disallowed file in __pycache__ dir: mod.pyc"),
        ("", "root must not be a symlink or reparse point"),
    ],
)
def test_directory_tree_validation_rejects_reparse_point_attributes(
    tmp_path: Path, monkeypatch, relative: str, message: str
) -> None:
    root = _tree(tmp_path)
    _mark_as_reparse_point(monkeypatch, root / relative if relative else root)
    with pytest.raises(ValueError, match=message):
        validate_directory_tree(root, ignore_cache=True)


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions exist only on Windows")
def test_directory_tree_validation_rejects_a_real_windows_junction(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret\n", encoding="utf-8")
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(root / "escape"), str(outside)], check=True, capture_output=True
    )
    with pytest.raises(ValueError, match="reparse-point directory: escape"):
        validate_directory_tree(root, ignore_cache=True)
