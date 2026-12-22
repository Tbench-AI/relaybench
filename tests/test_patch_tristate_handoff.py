"""Keep the example calibrated without adding it to the public reference set."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

from tbench_relay.verify import run_test_file_structured, verify_suites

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
    assert all(c["solve_ok"] and c["harness_ok"] and c["score"] < 1 for c in invalid)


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
