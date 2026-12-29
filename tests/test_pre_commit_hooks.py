"""Pure-stdlib schema validation and CLI smoke tests for `.pre-commit-hooks.yaml`."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOKS_PATH = REPO_ROOT / ".pre-commit-hooks.yaml"
EXAMPLE_CONTRACT = REPO_ROOT / "examples" / "worker-reviewer.relay"
SAMPLE_HANDOFF = REPO_ROOT / "src" / "tbench_relay" / "data" / "HANDOFF.md"

REQUIRED_FIELDS = ("id", "name", "entry", "language", "files")
EXPECTED_HOOK_IDS = ("relaybench-handoff-lint", "relaybench-contract-check")
_TYPE_TAG_RE = re.compile(r"^[a-z0-9_-]+$")
_KEY_RE = re.compile(r"^[a-z_][a-z0-9_-]*$")


def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_value(raw: str) -> str | list[str]:
    value = raw.strip()
    if value.startswith("["):
        if not value.endswith("]"):
            raise ValueError(f"Unterminated YAML flow list: {value!r}")
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_unquote(part) for part in inner.split(",")]
    return _unquote(value)


def _strip_comment(line: str) -> str:
    in_quote: str | None = None
    for idx, ch in enumerate(line):
        if ch in ("'", '"'):
            if in_quote == ch:
                in_quote = None
            elif in_quote is None:
                in_quote = ch
        elif ch == "#" and in_quote is None and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip()
    return line.rstrip()


def parse_pre_commit_hooks_yaml(text: str) -> list[dict[str, Any]]:
    """Parse the subset of YAML used by `.pre-commit-hooks.yaml` using stdlib only."""
    if "\t" in text:
        raise ValueError("Tabs are not allowed in .pre-commit-hooks.yaml")

    hooks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    current_list_key: str | None = None

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        cleaned = _strip_comment(raw_line)
        if not cleaned.strip():
            continue

        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.lstrip(" ")

        if indent == 0 and stripped.startswith("- "):
            current = {}
            hooks.append(current)
            current_list_key = None
            rest = stripped[2:].strip()
            if ":" not in rest:
                raise ValueError(f"Line {lineno}: expected key/value mapping after '-'")
            key, val = rest.split(":", 1)
            key = key.strip()
            if not _KEY_RE.match(key):
                raise ValueError(f"Line {lineno}: invalid key {key!r}")
            current[key] = _parse_value(val)
            continue

        if current is None:
            raise ValueError(f"Line {lineno}: expected top-level list item starting with '- '")

        if indent == 2 and not stripped.startswith("- "):
            current_list_key = None
            if ":" not in stripped:
                raise ValueError(f"Line {lineno}: expected 'key: value' pair")
            key, val = stripped.split(":", 1)
            key = key.strip()
            if not _KEY_RE.match(key):
                raise ValueError(f"Line {lineno}: invalid key {key!r}")
            if key in current:
                raise ValueError(f"Line {lineno}: duplicate key {key!r} in hook mapping")
            if val.strip() == "":
                current[key] = []
                current_list_key = key
            else:
                current[key] = _parse_value(val)
            continue

        if indent >= 4 and stripped.startswith("- ") and current_list_key is not None:
            current[current_list_key].append(_unquote(stripped[2:]))
            continue

        raise ValueError(f"Line {lineno}: unsupported or malformed YAML line: {raw_line!r}")

    return hooks


def validate_pre_commit_hooks(path: Path = HOOKS_PATH) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    hooks = parse_pre_commit_hooks_yaml(text)
    if not hooks:
        raise ValueError("Expected at least one hook definition in .pre-commit-hooks.yaml")

    seen_ids: set[str] = set()
    by_id: dict[str, dict[str, Any]] = {}

    for idx, hook in enumerate(hooks):
        for field in REQUIRED_FIELDS:
            val = hook.get(field)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"Hook #{idx + 1}: missing or invalid required field {field!r}")

        hook_id = hook["id"]
        if hook_id in seen_ids:
            raise ValueError(f"Duplicate hook id: {hook_id!r}")
        seen_ids.add(hook_id)
        by_id[hook_id] = hook

        if hook["language"] != "python":
            raise ValueError(f"Hook {hook_id!r}: expected language 'python', got {hook['language']!r}")

        if "description" in hook:
            if not isinstance(hook["description"], str) or not hook["description"].strip():
                raise ValueError(f"Hook {hook_id!r}: description must be a non-empty string")

        if "types" in hook:
            types_val = hook["types"]
            if not isinstance(types_val, list) or not types_val:
                raise ValueError(f"Hook {hook_id!r}: 'types' must be a non-empty list")
            for tag in types_val:
                if not isinstance(tag, str) or not _TYPE_TAG_RE.match(tag):
                    raise ValueError(f"Hook {hook_id!r}: invalid type tag {tag!r}")

        re.compile(hook["files"])

    missing = [hid for hid in EXPECTED_HOOK_IDS if hid not in by_id]
    if missing:
        raise ValueError(f"Missing required hook id(s): {missing}")

    handoff_types = set(by_id["relaybench-handoff-lint"].get("types", []))
    if not handoff_types.intersection({"markdown", "text"}):
        raise ValueError("relaybench-handoff-lint must include 'markdown' or 'text' in types")

    contract_types = set(by_id["relaybench-contract-check"].get("types", []))
    if "text" not in contract_types:
        raise ValueError("relaybench-contract-check must include 'text' in types")

    handoff_re = re.compile(by_id["relaybench-handoff-lint"]["files"])
    for matched in ("HANDOFF.md", "docs/HANDOFF.md", "a/b/HANDOFF.md"):
        if not handoff_re.search(matched):
            raise ValueError(f"relaybench-handoff-lint files regex did not match {matched!r}")
    for rejected in ("README.md", "foo.py", "MY_HANDOFF.md", "HANDOFF.md.bak"):
        if handoff_re.search(rejected):
            raise ValueError(f"relaybench-handoff-lint files regex unexpectedly matched {rejected!r}")

    contract_re = re.compile(by_id["relaybench-contract-check"]["files"])
    for matched in ("examples/worker-reviewer.relay", "worker-reviewer.relay", "contracts/a/b.relay"):
        if not contract_re.search(matched):
            raise ValueError(f"relaybench-contract-check files regex did not match {matched!r}")
    for rejected in ("README.md", "foo.py", "worker-reviewer.relay.txt"):
        if contract_re.search(rejected):
            raise ValueError(f"relaybench-contract-check files regex unexpectedly matched {rejected!r}")

    return hooks


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    from tbench_relay.cli import main

    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        rc = main(argv)
    return rc, stdout.getvalue(), stderr.getvalue()


def _create_sample_handoff_repo(root: Path) -> None:
    for rel in (
        "ledger_engine.py",
        "fx_settlement.py",
        "rates/fx_published_2026.json",
        "config/suite_spec.json",
        "incidents/corrupt_tail_wal.json",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{}\n" if rel.endswith(".json") else "pass\n", encoding="utf-8")


def test_pre_commit_hooks_schema_valid() -> None:
    hooks = validate_pre_commit_hooks(HOOKS_PATH)
    assert [h["id"] for h in hooks] == list(EXPECTED_HOOK_IDS)


def test_pre_commit_parser_rejects_tabs_and_malformed_yaml() -> None:
    for bad_yaml in (
        "- id: foo\n\tname: tab\n",
        "id: not-a-list\n",
        "- id: a\n  name: one\n  name: two\n",
        "- id: a\n  types: [unterminated\n",
    ):
        try:
            parse_pre_commit_hooks_yaml(bad_yaml)
        except ValueError:
            continue
        raise AssertionError(f"Expected ValueError for malformed YAML: {bad_yaml!r}")


def test_pre_commit_handoff_lint_entry_single_and_multi_file() -> None:
    hooks = {h["id"]: h for h in validate_pre_commit_hooks(HOOKS_PATH)}
    entry_tokens = shlex.split(hooks["relaybench-handoff-lint"]["entry"])
    assert entry_tokens[0] == "relaybench"
    base_argv = entry_tokens[1:]

    sample_text = SAMPLE_HANDOFF.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _create_sample_handoff_repo(root)
        first = root / "HANDOFF.md"
        second = root / "docs" / "HANDOFF.md"
        second.parent.mkdir(parents=True, exist_ok=True)
        first.write_text(sample_text, encoding="utf-8")
        second.write_text(sample_text, encoding="utf-8")

        prev_cwd = Path.cwd()
        try:
            os.chdir(root)
            rc_single, out_single, err_single = _run_cli(base_argv + ["HANDOFF.md"])
            assert rc_single == 0, f"{out_single}\n{err_single}"
            assert "100/100" in out_single

            rc_single_json, out_single_json, _ = _run_cli(base_argv + ["HANDOFF.md", "--format", "json"])
            assert rc_single_json == 0
            single_data = json.loads(out_single_json)
            assert single_data["passed"] is True
            assert "results" not in single_data

            rc_multi, out_multi, err_multi = _run_cli(base_argv + ["HANDOFF.md", "docs/HANDOFF.md"])
            assert rc_multi == 0, f"{out_multi}\n{err_multi}"
            assert "HANDOFF.md" in out_multi
            assert "docs/HANDOFF.md" in out_multi

            rc_multi_json, out_multi_json, _ = _run_cli(
                base_argv + ["HANDOFF.md", "docs/HANDOFF.md", "--format", "json"]
            )
            assert rc_multi_json == 0
            multi_data = json.loads(out_multi_json)
            assert multi_data["passed"] is True
            assert [r["path"] for r in multi_data["results"]] == ["HANDOFF.md", "docs/HANDOFF.md"]

            rc_multi_md, out_multi_md, _ = _run_cli(
                base_argv + ["HANDOFF.md", "docs/HANDOFF.md", "--format", "markdown"]
            )
            assert rc_multi_md == 0
            assert "### `docs/HANDOFF.md` Quality Report" in out_multi_md

            bad = root / "bad" / "HANDOFF.md"
            bad.parent.mkdir(parents=True, exist_ok=True)
            bad.write_text("## Architecture\nMissing `ghost_file.py`.\n", encoding="utf-8")
            rc_mixed, out_mixed, _ = _run_cli(base_argv + ["HANDOFF.md", "bad/HANDOFF.md"])
            assert rc_mixed == 1
            assert "HANDOFF.md" in out_mixed
            assert "bad/HANDOFF.md" in out_mixed
            assert "RH004" in out_mixed
        finally:
            os.chdir(prev_cwd)


def test_pre_commit_contract_check_entry_single_and_multi_file() -> None:
    hooks = {h["id"]: h for h in validate_pre_commit_hooks(HOOKS_PATH)}
    entry_tokens = shlex.split(hooks["relaybench-contract-check"]["entry"])
    assert entry_tokens[0] == "relaybench"
    base_argv = entry_tokens[1:]

    contract_text = EXAMPLE_CONTRACT.read_text(encoding="utf-8")
    rc_example, out_example, err_example = _run_cli(base_argv + [str(EXAMPLE_CONTRACT)])
    assert rc_example == 0, f"{out_example}\n{err_example}"
    assert "PASS" in out_example

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        first = root / "a.relay"
        second = root / "b.relay"
        bad = root / "bad.relay"
        broken = root / "broken.relay"
        first.write_text(contract_text, encoding="utf-8")
        second.write_text(contract_text, encoding="utf-8")
        bad.write_text(
            "handoff Bad from Worker ensures handoff_doc_score >= 60 to Reviewer requires handoff_doc_score >= 90\n",
            encoding="utf-8",
        )
        broken.write_text("not a valid contract\n", encoding="utf-8")

        rc_single_json, out_single_json, _ = _run_cli(base_argv + [str(first), "--format", "json"])
        assert rc_single_json == 0
        single_data = json.loads(out_single_json)
        assert single_data["status"] == "PASS"
        assert "results" not in single_data

        rc_multi, out_multi, err_multi = _run_cli(base_argv + [str(first), str(second)])
        assert rc_multi == 0, f"{out_multi}\n{err_multi}"
        assert str(first) in out_multi
        assert str(second) in out_multi

        rc_multi_json, out_multi_json, _ = _run_cli(base_argv + [str(first), str(second), "--format", "json"])
        assert rc_multi_json == 0
        multi_data = json.loads(out_multi_json)
        assert multi_data["status"] == "PASS"
        assert multi_data["passed"] is True
        assert len(multi_data["results"]) == 2

        rc_mixed, out_mixed, _ = _run_cli(base_argv + [str(first), str(bad)])
        assert rc_mixed == 1
        assert str(first) in out_mixed
        assert str(bad) in out_mixed
        assert "RC1002" in out_mixed

        rc_err, out_err, _ = _run_cli(base_argv + [str(first), str(broken)])
        assert rc_err == 2
        assert str(first) in out_err
        assert str(broken) in out_err
        assert "ERROR" in out_err


if __name__ == "__main__":
    src_dir = str(REPO_ROOT / "src")
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)
    validate_pre_commit_hooks(HOOKS_PATH)
    print(f"OK: validated {HOOKS_PATH.name} ({', '.join(EXPECTED_HOOK_IDS)})")
