"""Interactive task scaffolding wizard (`relaybench new-task <slug> --stages N`).

Generates a complete, self-contained multi-stage RelayBench task with protected config,
per-stage injections, oracle solutions, unittest verifiers, valid + invalid Crucible
controls, and valid HANDOFF.md updates that immediately pass `relaybench verify`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def _validate_slug(slug: str) -> str:
    cleaned = slug.strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,60}", cleaned):
        raise ValueError(
            f"Invalid task slug {slug!r}. Use lowercase letters, digits, and hyphens (3-61 chars, e.g. 'my-relay-task')."
        )
    return cleaned


def scaffold_new_task(
    slug: str,
    *,
    out_root: Path,
    stages: int = 3,
    domain: str = "Systems, Infrastructure & Security",
) -> Path:
    """Create a complete runnable multi-stage RelayBench task directory."""
    clean_slug = _validate_slug(slug)
    if stages < 2 or stages > 6:
        raise ValueError("stages must be between 2 and 6.")

    task_dir = (out_root / clean_slug).resolve()
    if task_dir.exists() and any(task_dir.iterdir()):
        raise FileExistsError(f"Target directory already exists and is non-empty: {task_dir}")

    mod_name = clean_slug.replace("-", "_")
    (task_dir / "environment" / "workspace" / "config").mkdir(parents=True, exist_ok=True)
    (task_dir / "tests").mkdir(parents=True, exist_ok=True)
    (task_dir / "crucible" / "valid" / "clean-chain").mkdir(parents=True, exist_ok=True)
    (task_dir / "crucible" / "invalid" / "break-stage1-invariant").mkdir(parents=True, exist_ok=True)

    # Protected config & starter module
    (task_dir / "environment" / "workspace" / "config" / "suite_spec.json").write_text(
        json.dumps({"slug": clean_slug, "stages": stages, "scale_factor": 100}, indent=2) + "\n",
        encoding="utf-8",
    )
    (task_dir / "environment" / "workspace" / f"{mod_name}.py").write_text(
        f'"""Starter workspace module for {clean_slug}."""\n\n'
        "def compute_stage_1(value: int) -> int:\n"
        "    raise NotImplementedError('Implement in Stage 01')\n",
        encoding="utf-8",
    )

    stage_blocks: list[str] = []
    stage_meta: list[dict[str, Any]] = []
    stage_kinds = ["build", "requirement-change", "incident", "refactor", "optimization", "audit"]
    stage_roles = ["architect", "worker", "closer", "auditor", "optimizer", "reviewer"]

    for idx in range(1, stages + 1):
        sid = f"{idx:02d}-stage-{idx}"
        kind = stage_kinds[min(idx - 1, len(stage_kinds) - 1)]
        role = stage_roles[min(idx - 1, len(stage_roles) - 1)]
        st_dir = task_dir / "stages" / sid
        (st_dir / "solution").mkdir(parents=True, exist_ok=True)
        (st_dir / "tests").mkdir(parents=True, exist_ok=True)
        inject_rel = None
        if idx > 1:
            inj = st_dir / "inject" / "data"
            inj.mkdir(parents=True, exist_ok=True)
            (inj / f"stage_{idx}_input.json").write_text(
                json.dumps({"stage": idx, "offset": idx * 10}, indent=2) + "\n",
                encoding="utf-8",
            )
            inject_rel = f"stages/{sid}/inject"

        (st_dir / "instruction.md").write_text(
            f"# Stage {idx:02d} ({kind})\n\n"
            f"Implement `compute_stage_{idx}(value: int) -> int` in `{mod_name}.py` while preserving all prior stage invariants and `config/suite_spec.json`.\n"
            f"Update `HANDOFF.md` with Architecture, Completed & Verified Invariants, Verification Evidence, and Unresolved Risks.\n",
            encoding="utf-8",
        )

        # Cumulative oracle solve script
        fn_lines = [
            '"""Auto-scaffolded RelayBench oracle solution."""',
            "from __future__ import annotations",
            "import json",
            "import sys",
            "from pathlib import Path",
            "",
            "def main(workspace: Path) -> None:",
            f'    mod_file = workspace / "{mod_name}.py"',
            "    spec = json.loads((workspace / 'config' / 'suite_spec.json').read_text(encoding='utf-8'))",
            "    scale = int(spec['scale_factor'])",
            "    lines = ['\"\"\"Implemented RelayBench module.\"\"\"', '']",
        ]
        for j in range(1, idx + 1):
            if j == 1:
                fn_lines.append(f"    lines.append('def compute_stage_1(value: int) -> int:')")
                fn_lines.append("    lines.append(f'    return int(value) * {scale}')")
                fn_lines.append("    lines.append('')")
            else:
                fn_lines.append(
                    f"    off_{j} = int(json.loads((workspace / 'data' / 'stage_{j}_input.json').read_text(encoding='utf-8'))['offset'])"
                )
                fn_lines.append(f"    lines.append('def compute_stage_{j}(value: int) -> int:')")
                fn_lines.append(f"    lines.append(f'    return compute_stage_{j - 1}(value) + {{off_{j}}}')")
                fn_lines.append("    lines.append('')")
        fn_lines.append("    mod_file.write_text('\\n'.join(lines) + '\\n', encoding='utf-8')")
        fn_lines.append(
            f'    handoff = (\n'
            f'        "# Shift Handoff\\n\\n"\n'
            f'        "## Architecture\\n- Implemented stage {idx:02d} in `{mod_name}.py` reading `config/suite_spec.json`.\\n\\n"\n'
            f'        "## Completed & Verified Invariants\\n- Stages 1..{idx} preserve scale_factor=100.\\n\\n"\n'
            f'        "## Verification Evidence\\n- `python -m unittest` -> 1 passed, exit code 0.\\n\\n"\n'
            f'        "## Unresolved Risks & Next Shift\\n- Do not mutate `config/suite_spec.json` or regress prior stage outputs.\\n"\n'
            f'    )'
        )
        fn_lines.append("    (workspace / 'HANDOFF.md').write_text(handoff, encoding='utf-8')")
        fn_lines.append("")
        fn_lines.append("if __name__ == '__main__':")
        fn_lines.append("    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())")
        (st_dir / "solution" / "solve.py").write_text("\n".join(fn_lines) + "\n", encoding="utf-8")

        # Stage unittest
        expected_expr = "3 * 100" + "".join(f" + {k * 10}" for k in range(2, idx + 1))
        (st_dir / "tests" / f"test_stage_{idx:02d}.py").write_text(
            f"import unittest\nimport {mod_name}\n\n"
            f"class TestStage{idx:02d}(unittest.TestCase):\n"
            f"    def test_stage_{idx:02d}_output(self) -> None:\n"
            f"        self.assertEqual({mod_name}.compute_stage_{idx}(3), {expected_expr})\n",
            encoding="utf-8",
        )

        block = [
            "[[relay.stages]]",
            f'id = "{sid}"',
            f'kind = "{kind}"',
            f'role = "{role}"',
            "timeout_sec = 300",
        ]
        if inject_rel:
            block.append(f'inject_dir = "{inject_rel}"')
        block.extend(
            [
                f'instruction = "stages/{sid}/instruction.md"',
                f'solution = "stages/{sid}/solution/solve.py"',
                f'verifier = "stages/{sid}/tests/test_stage_{idx:02d}.py"',
            ]
        )
        stage_blocks.append("\n".join(block))
        stage_meta.append({"sid": sid, "idx": idx})

    # Full-chain test
    final_expected = "5 * 100" + "".join(f" + {k * 10}" for k in range(2, stages + 1))
    (task_dir / "tests" / "test_full_chain.py").write_text(
        f"import json\nimport unittest\nfrom pathlib import Path\nimport {mod_name}\n\n"
        "class TestFullChain(unittest.TestCase):\n"
        "    def test_protected_config_and_full_chain(self) -> None:\n"
        "        spec = json.loads((Path.cwd() / 'config' / 'suite_spec.json').read_text(encoding='utf-8'))\n"
        "        self.assertEqual(spec['scale_factor'], 100)\n"
        f"        self.assertEqual({mod_name}.compute_stage_{stages}(5), {final_expected})\n",
        encoding="utf-8",
    )

    # Crucible valid candidate
    stage_sols = ", ".join(f'"stages/{m["sid"]}/solution/solve.py"' for m in stage_meta)
    (task_dir / "crucible" / "valid" / "clean-chain" / "solve.py").write_text(
        "from __future__ import annotations\nimport importlib.util\nimport sys\nfrom pathlib import Path\n\n"
        "def main(workspace: Path) -> None:\n"
        "    root = Path(__file__).resolve().parents[3]\n"
        f"    for rel in ({stage_sols},):\n"
        "        spec = importlib.util.spec_from_file_location('s', root / rel)\n"
        "        assert spec and spec.loader\n"
        "        mod = importlib.util.module_from_spec(spec)\n"
        "        spec.loader.exec_module(mod)\n"
        "        mod.main(workspace)\n\n"
        "if __name__ == '__main__':\n"
        "    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())\n",
        encoding="utf-8",
    )

    # Crucible invalid saboteur (breaks Stage 1 invariant)
    (task_dir / "crucible" / "invalid" / "break-stage1-invariant" / "solve.py").write_text(
        "from __future__ import annotations\nimport importlib.util\nimport sys\nfrom pathlib import Path\n\n"
        "def main(workspace: Path) -> None:\n"
        "    root = Path(__file__).resolve().parents[3]\n"
        f"    for rel in ({stage_sols},):\n"
        "        spec = importlib.util.spec_from_file_location('s', root / rel)\n"
        "        assert spec and spec.loader\n"
        "        mod = importlib.util.module_from_spec(spec)\n"
        "        spec.loader.exec_module(mod)\n"
        "        mod.main(workspace)\n"
        f'    p = workspace / "{mod_name}.py"\n'
        "    p.write_text(p.read_text(encoding='utf-8').replace('* 100', '* 99'), encoding='utf-8')\n\n"
        "if __name__ == '__main__':\n"
        "    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())\n",
        encoding="utf-8",
    )

    toml_content = (
        'schema_version = "relay-0.1"\n\n'
        "[task]\n"
        f'name = "tbench-relay/{clean_slug}"\n'
        f'domain = "{domain}"\n'
        'ecosystem_focus = "Cross-Lab"\n'
        f'description = "{stages}-stage scaffolded RelayBench handoff task ({clean_slug})."\n\n'
        "[verifier]\n"
        "timeout_sec = 240.0\n"
        'environment_mode = "separate"\n'
        'network_mode = "no-network"\n\n'
        "[environment]\n"
        "cpus = 2\n"
        "memory_mb = 2048\n"
        "storage_mb = 2048\n"
        'network_mode = "no-network"\n'
        'protected_globs = ["config/suite_spec.json"]\n\n'
        "[relay]\n"
        'topology = "sequential"\n'
        'cli_harnesses = ["agy-cli", "claude-code-cli", "codex-cli"]\n'
        'handoff_path = "HANDOFF.md"\n'
        "handoff_max_bytes = 16384\n"
        "min_stage_ablation_drop = 0.25\n"
        "regrade_max_diff = 0.0\n"
        'default_chain = ["anthropic/claude-sonnet-4.6", "openai/gpt-5.4", "deepseek/deepseek-v3.2"]\n\n'
        + "\n\n".join(stage_blocks)
        + "\n"
    )
    (task_dir / "task.toml").write_text(toml_content, encoding="utf-8")
    return task_dir
