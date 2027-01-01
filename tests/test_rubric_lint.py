import json
from pathlib import Path
from tbench_relay.cli import main
from tbench_relay.rubric_lint import lint_suite_dir


def test_lint_suite_on_scaffolded_task_and_broken_task(tmp_path: Path, capsys):
    assert main(["new-task", "sample-lint-task", "--stages", "3", "--out-dir", str(tmp_path)]) == 0
    capsys.readouterr()
    task_dir = tmp_path / "sample-lint-task"
    assert main(["lint-suite", str(task_dir), "--format", "json"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] is True and res["stage_count"] == 3

    bad_dir = tmp_path / "broken"
    (bad_dir / "config").mkdir(parents=True)
    (bad_dir / "config" / "suite_spec.json").write_text(json.dumps({"slug": "", "stages": [{"id": "s1"}, {"id": "s1", "timeout_sec": -5}]}), encoding="utf-8")
    bad = lint_suite_dir(bad_dir)
    codes = {i["code"] for i in bad["issues"]}
    assert bad["ok"] is False
    assert {"STE004", "STE007", "STE008"}.issubset(codes)
