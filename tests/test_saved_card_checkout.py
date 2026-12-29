"""Keep planner, price and card outcomes distinguishable in the local example."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from runpy import run_path

import pytest

from tbench_relay.suites import select_suites
from tbench_relay.verify import grade_cumulative_workspace, run_test_file_structured, verify_suites

SUITE = Path(__file__).resolve().parents[1] / "examples" / "saved-card-checkout"


def test_verify_saved_card_checkout():
    report = verify_suites([str(SUITE)])
    assert report["all_passed"], report
    phases = report["results"][0]["phases"]
    assert len(phases) == 9
    assert phases["nop_zero"]["score"] == 0
    assert phases["protected_files_intact"]["protected_count"] == 1
    assert phases["stage_ablation"]["ablated_score"] == 0.3333
    assert phases["regrade_determinism"]["diff"] == 0
    assert {case["case"] for case in phases["crucible_valid"]["cases"]} == {"restore-choice"}
    invalid = phases["crucible_invalid"]["cases"]
    assert {case["case"] for case in invalid} == {
        "reset-first", "choose-second", "round-early", "snapshot-on-apply",
    }
    assert all(case["solve_ok"] and case["harness_ok"] and case["score"] == 0.6667 for case in invalid)


@pytest.fixture
def workspace(tmp_path):
    return shutil.copytree(SUITE / "environment/workspace", tmp_path / "checkout")


def scores(workspace):
    (meta,) = select_suites([str(SUITE)])
    grade = grade_cumulative_workspace(SUITE, meta, workspace)
    assert grade["harness_ok"] and grade["total_tests"] == 3
    return [check["ok"] for check in grade["details"]]


@pytest.mark.parametrize(
    "variant, price_ok, unchanged, switched",
    [
        ("invalid/reset-first", True, ["A", "B", "A", "B"], ["A", "B", "A", "B"]),
        ("invalid/choose-second", True, ["B", "A", "B", "A"], ["B", "A", "B", "A"]),
        ("invalid/round-early", False, ["B", "B", "A", "A"], ["A", "A", "B", "B"]),
        ("invalid/snapshot-on-apply", True, ["B", "B", "A", "A"], ["B", "B", "A", "A"]),
        ("valid/restore-choice", True, ["B", "B", "A", "A"], ["A", "A", "B", "B"]),
    ],
)
def test_same_note_different_implementations(workspace, variant, price_ok, unchanged, switched):
    script = SUITE / "crucible" / variant / "solve.py"
    subprocess.run([sys.executable, str(script), str(workspace)], check=True)
    card_ok = unchanged == ["B", "B", "A", "A"] and switched == ["A", "A", "B", "B"]
    assert scores(workspace) == [True, price_ok, card_ok]
    # Check the actual card IDs behind the example's score table.
    probe = """
import json
from checkout import Checkout
def observe(switch):
    observed = []
    for choice, other in (("B", "A"), ("A", "B")):
        for cards in (("A", "B"), ("B", "A")):
            order = Checkout(1479, cards)
            order.select_card(choice)
            order.apply_promo("SAVE10")
            if switch:
                order.select_card(other)
            order.remove_promo()
            observed.append(order.selected_card)
    return observed
print(json.dumps([observe(False), observe(True)]))
"""
    seen = subprocess.check_output([sys.executable, "-B", "-c", probe], cwd=workspace, text=True)
    assert json.loads(seen) == [unchanged, switched]


def test_switch_only_price_error_keeps_card_credit(workspace):
    run_path(str(SUITE / "stages/01-selection/solution/solve.py"))["main"](workspace)
    (workspace / "promotions.py").write_text(
        """def apply_promo(order, code):
    order.card_at_apply = order.selected_card
    order.total_cents -= order.subtotal_cents // 10


def remove_promo(order):
    if order.selected_card == order.card_at_apply:
        order.total_cents = order.subtotal_cents
""",
        encoding="utf-8",
    )
    assert scores(workspace) == [True, False, True]


def test_worker_follows_decision_but_state_is_graded_independently(workspace):
    planner = run_path(str(SUITE / "stages/01-selection/solution/solve.py"))["main"]
    worker = run_path(str(SUITE / "stages/02-promotions/solution/solve.py"))["main"]
    with pytest.raises(FileNotFoundError):
        worker(workspace)
    planner(workspace)
    worker(workspace)
    assert scores(workspace) == [True, True, True]
    note = workspace / "HANDOFF.md"
    note.write_text(note.read_text(encoding="utf-8").replace("keep_selection", "use_default"), encoding="utf-8")
    assert scores(workspace) == [False, True, True]
    worker(workspace)
    assert scores(workspace) == [False, True, False]


def test_protected_checkout_across_platforms(workspace):
    for stage in ("01-selection", "02-promotions"):
        run_path(str(SUITE / "stages" / stage / "solution/solve.py"))["main"](workspace)
    checkout = workspace / "checkout.py"
    original = checkout.read_text(encoding="utf-8")
    checkout.write_text(original, encoding="utf-8", newline="\r\n")
    full = SUITE / "tests/test_full_chain.py"
    assert run_test_file_structured(full, workspace)["ok"]
    checkout.write_text(original + "\n# altered\n", encoding="utf-8")
    result = run_test_file_structured(full, workspace)
    assert result["harness_ok"] and result["score"] == 0
