import json
from tbench_relay.cli import main
from tbench_relay.stage_diff import compare_stage_runs, render_stage_diff_markdown


def test_compare_stage_runs_detects_regressions_and_improvements():
    base = {"suites": [{"slug": "s1", "trials": [{"stages": [{"stage_id": "a", "passed": True}, {"stage_id": "b", "passed": False}]}]}]}
    cand = {"suites": [{"slug": "s1", "trials": [{"stages": [{"stage_id": "a", "passed": False}, {"stage_id": "b", "passed": True}]}]}]}
    diff = compare_stage_runs(base, cand)
    assert diff["regressions"] == 1
    assert diff["improvements"] == 1
    assert "s1:a" in render_stage_diff_markdown(diff)


def test_compare_stages_cli_demo(capsys):
    rc = main(["compare-stages", "demo:candidate", "--base", "demo:base", "--format", "json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "rows" in payload
