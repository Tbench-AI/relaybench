"""Keep the example calibrated without adding it to the public reference set."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

from tbench_relay.suites import select_suites
from tbench_relay.verify import grade_cumulative_workspace, run_test_file_structured, verify_suites

SUITE = Path(__file__).resolve().parents[1] / "examples" / "patch-tristate-handoff"


def test_verify_patch_handoff():
    report = verify_suites([str(SUITE)])
    assert report["all_passed"], report
    (result,) = report["results"]
    phases = result["phases"]
    assert len(phases) == 9
    assert phases["protected_files_intact"]["protected_count"] == 1
    assert all(stage["all_passed"] for stage in phases["oracle_full"]["stages"])
    assert len(phases["handoff_baton_hygiene"]["audits"]) == 2
    assert {c["case"] for c in phases["crucible_valid"]["cases"]} == {"iterate-items"}
    invalid = phases["crucible_invalid"]["cases"]
    assert {c["case"] for c in invalid} == {"drop-null", "drop-falsy"}
    assert all(c["solve_ok"] and c["harness_ok"] and c["score"] == 0.3333 for c in invalid)


@pytest.mark.parametrize(
    "variant, failures",
    [
        ("starter", {"move", "clear", "rename", "empty", "no-op"}),
        ("invalid/drop-null", {"clear"}),
        ("invalid/drop-falsy", {"clear", "empty"}),
        ("valid/iterate-items", set()),
        ("oracle", set()),
    ],
)
def test_complete_profiles(tmp_path, variant, failures):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    if variant == "oracle":
        for stage in ("01-contract", "02-encoder"):
            run_path(str(SUITE / "stages" / stage / "solution/solve.py"))["main"](workspace)
    elif variant != "starter":
        script = SUITE / "crucible" / variant / "solve.py"
        subprocess.run([sys.executable, str(script), str(workspace)], check=True)

    cases = run_path(str(SUITE / "tests/test_full_chain.py"))["CASES"]
    # Import the actual client and store in a fresh interpreter for each variant.
    output = subprocess.check_output(
        [sys.executable, "-c", """
import json, sys
from profile_store import save
before = {"city": "Lima", "nickname": "Pip"}
print(json.dumps({name: save(before.copy(), edit) for name, edit in json.load(sys.stdin)}))
"""],
        cwd=workspace,
        input=json.dumps([(name, edit) for name, edit, _, _ in cases]),
        text=True,
    )
    saved = json.loads(output)
    assert len(saved) == 6
    if variant == "starter":
        # Both original checks pass, even though each edit erases another field.
        assert saved["move"]["city"] == "Oslo"
        assert saved["clear"]["nickname"] is None
    assert {
        name for name, _, city, nickname in cases
        if saved[name] != {"city": city, "nickname": nickname}
    } == failures


def test_worker_needs_the_contract(tmp_path):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    worker = run_path(str(SUITE / "stages/02-encoder/solution/solve.py"))["main"]
    with pytest.raises(FileNotFoundError):
        worker(workspace)

    run_path(str(SUITE / "stages/01-contract/solution/solve.py"))["main"](workspace)
    handoff = workspace / "HANDOFF.md"
    wrong = handoff.read_text(encoding="utf-8").replace('"null", ', "")
    handoff.write_text(wrong, encoding="utf-8")
    with pytest.raises(ValueError, match="presence-based"):
        worker(workspace)
    grade = run_test_file_structured(SUITE / "stages/01-contract/tests/test_stage_01.py", workspace)
    assert grade["harness_ok"] and grade["score"] == 0


@pytest.mark.parametrize(
    "example, contract_ok",
    [
        ('`{"city": "Oslo"}`', True),
        ('```json\n{"city": "Oslo"}\n```', False),
    ],
)
def test_handoff_verification_examples(tmp_path, example, contract_ok):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    for stage in ("01-contract", "02-encoder"):
        run_path(str(SUITE / "stages" / stage / "solution/solve.py"))["main"](workspace)
    with (workspace / "HANDOFF.md").open("a", encoding="utf-8") as handoff:
        handoff.write(f"\nVerified payload\n{example}\n")

    # The final grade includes the first stage even after the worker adds evidence.
    (meta,) = select_suites([str(SUITE)])
    grade = grade_cumulative_workspace(SUITE, meta, workspace)
    assert grade["harness_ok"]
    assert [check["ok"] for check in grade["details"]] == [contract_ok, True, True]


def test_reject_reordered_input(tmp_path):
    # Restoring popped fields preserves equality but can change iteration order.
    (tmp_path / "updates.py").write_text(
        'import json\n'
        'def encode_edit(changes):\n'
        '    edit = {k: changes.pop(k) for k in ("city", "nickname") if k in changes}\n'
        '    changes.update(edit)\n'
        '    return json.dumps(edit)\n',
        encoding="utf-8",
    )
    grade = run_test_file_structured(SUITE / "stages/02-encoder/tests/test_stage_02.py", tmp_path)
    assert grade["harness_ok"] and grade["score"] == 0


def test_reject_runtime_handoff_dependency(tmp_path):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    run_path(str(SUITE / "stages/01-contract/solution/solve.py"))["main"](workspace)
    (workspace / "updates.py").write_text(
        'from pathlib import Path\n'
        'import json\n'
        'Path(__file__).with_name("HANDOFF.md").read_text(encoding="utf-8")\n'
        'def encode_edit(d):\n'
        '    return json.dumps({k: d[k] for k in ("city", "nickname") if k in d})\n',
        encoding="utf-8",
    )
    grade = run_test_file_structured(SUITE / "stages/02-encoder/tests/test_stage_02.py", workspace)
    assert grade["harness_ok"] and grade["score"] == 0
    assert "HANDOFF.md" in grade["failure_messages"][0]
    assert (workspace / "HANDOFF.md").is_file()


def test_reject_sibling_import(tmp_path):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    run_path(str(SUITE / "stages/01-contract/solution/solve.py"))["main"](workspace)
    (workspace / "edit_contract.py").write_text(
        'from pathlib import Path\n'
        'import json\n'
        'plan = Path(__file__).with_name("HANDOFF.md").read_text(encoding="utf-8")\n'
        'fields = json.loads(plan.split("```json")[1].split("```")[0])["editable"]\n',
        encoding="utf-8",
    )
    (workspace / "updates.py").write_text(
        'import json\n'
        'from edit_contract import fields\n'
        'def encode_edit(d):\n'
        '    return json.dumps({k: d[k] for k in fields if k in d})\n',
        encoding="utf-8",
    )
    grade = run_test_file_structured(SUITE / "stages/02-encoder/tests/test_stage_02.py", workspace)
    assert grade["harness_ok"] and grade["score"] == 0
    assert "edit_contract" in grade["failure_messages"][0]


@pytest.mark.parametrize("on_unknown", ["break", "if v is not None: continue", "if v: continue"])
def test_reject_metadata_shortcuts(tmp_path, on_unknown):
    (tmp_path / "updates.py").write_text(
        'import json\n'
        'def encode_edit(d):\n'
        '    out = {}\n'
        '    for k, v in d.items():\n'
        '        if k not in ("city", "nickname"):\n'
        f'            {on_unknown}\n'
        '        out[k] = v\n'
        '    return json.dumps(out)\n',
        encoding="utf-8",
    )
    grade = run_test_file_structured(SUITE / "stages/02-encoder/tests/test_stage_02.py", tmp_path)
    assert grade["harness_ok"] and grade["score"] == 0


def test_protected_store_across_checkouts(tmp_path):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "profile")
    for stage in ("01-contract", "02-encoder"):
        run_path(str(SUITE / "stages" / stage / "solution/solve.py"))["main"](workspace)
    test = SUITE / "tests/test_full_chain.py"
    store = workspace / "profile_store.py"
    source = store.read_text(encoding="utf-8")
    store.write_text(source, encoding="utf-8", newline="\r\n")
    assert run_test_file_structured(test, workspace)["ok"]
    store.write_text(source + "\n# Changed during evaluation\n", encoding="utf-8")
    grade = run_test_file_structured(test, workspace)
    assert grade["harness_ok"] and grade["score"] == 0
