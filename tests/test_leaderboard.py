import json
from pathlib import Path
from tbench_relay.cli import main
from tbench_relay.leaderboard import collect_leaderboard_rows, render_leaderboard_csv, render_leaderboard_markdown


def test_leaderboard_ranks_verified_submissions(tmp_path: Path, capsys):
    out1 = tmp_path / "run_a" / "submission.json"
    out2 = tmp_path / "run_b" / "submission.json"
    assert main(["submit-pack", "--org", "OrgA", "--target", "chain-a", "--input", "demo:base", "--out", str(out1)]) == 0
    assert main(["submit-pack", "--org", "OrgB", "--target", "chain-b", "--input", "demo:candidate", "--out", str(out2)]) == 0
    capsys.readouterr()
    rows = collect_leaderboard_rows(tmp_path, verified_only=True)
    assert len(rows) == 2
    assert rows[0]["rank"] == 1 and rows[1]["rank"] == 2
    md = render_leaderboard_markdown(rows)
    assert "| Rank |" in md and "chain-b" in md
    csv_txt = render_leaderboard_csv(rows)
    assert "rank,org,target" in csv_txt

    assert main(["leaderboard", "--dir", str(tmp_path), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["rows"]) == 2
