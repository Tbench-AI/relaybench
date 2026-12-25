"""Keep the example calibrated without adding it to the public reference set."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

from tbench_relay.verify import run_test_file_structured, verify_suites

SUITE = Path(__file__).resolve().parents[1] / "examples" / "sqlite-dualwrite-migration"

PROBE = """
import json
from migrate import finish, rollback
from store import interrupted, new_reader, new_service_write, old_reader
conn = interrupted()
finish(conn)
cutover = new_reader(conn)
written = conn.total_changes
finish(conn)
rerun = conn.total_changes - written
new_service_write(conn, 3, 1)
latest = new_reader(conn)
rollback(conn)
print(json.dumps([cutover, rerun, old_reader(conn) == latest]))
"""


def test_verify_migration_handoff():
    report = verify_suites([str(SUITE)])
    assert report["all_passed"], report
    (result,) = report["results"]
    phases = result["phases"]
    assert len(phases) == 9
    assert phases["protected_files_intact"]["protected_count"] == 1
    assert {c["case"] for c in phases["crucible_valid"]["cases"]} == {"compare-with-null-check"}
    invalid = phases["crucible_invalid"]["cases"]
    assert {c["case"] for c in invalid} == {"fill-nulls-only", "trust-new-column", "rollback-from-old"}
    assert all(c["solve_ok"] and c["harness_ok"] and c["score"] == 0.3333 for c in invalid)


@pytest.mark.parametrize(
    "variant, expected",
    [
        ("invalid/fill-nulls-only", [[1, 1, 0], 0, True]),
        ("invalid/trust-new-column", [[1, 1, 0], 0, True]),
        ("invalid/rollback-from-old", [[0, 1, 0], 0, False]),
        ("valid/compare-with-null-check", [[0, 1, 0], 0, True]),
        ("oracle", [[0, 1, 0], 0, True]),
    ],
)
def test_readme_table(tmp_path, variant, expected):
    # Every variant passes the rerun check, including the ones that lose a write.
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "accounts")
    if variant == "oracle":
        for stage in ("01-ownership", "02-migration"):
            run_path(str(SUITE / "stages" / stage / "solution/solve.py"))["main"](workspace)
    else:
        script = SUITE / "crucible" / variant / "solve.py"
        subprocess.run([sys.executable, str(script), str(workspace)], check=True)
    output = subprocess.check_output([sys.executable, "-c", PROBE], cwd=workspace, text=True)
    assert json.loads(output) == expected


def test_swapped_owners_fail(tmp_path):
    workspace = shutil.copytree(SUITE / "environment/workspace", tmp_path / "accounts")
    run_path(str(SUITE / "stages/01-ownership/solution/solve.py"))["main"](workspace)
    handoff = workspace / "HANDOFF.md"
    right = '{"before_cutover": "old_flag", "after_cutover": "new_flag"}'
    wrong = '{"before_cutover": "new_flag", "after_cutover": "old_flag"}'
    text = handoff.read_text(encoding="utf-8")
    assert right in text
    handoff.write_text(text.replace(right, wrong), encoding="utf-8")
    grade = run_test_file_structured(SUITE / "stages/01-ownership/tests/test_stage_01.py", workspace)
    assert grade["harness_ok"] and grade["score"] == 0
    # Copying the unfilled new column over old_flag breaks its NOT NULL rule.
    with pytest.raises(subprocess.CalledProcessError):
        run_path(str(SUITE / "stages/02-migration/solution/solve.py"))["main"](workspace)
