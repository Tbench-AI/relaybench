import json
from pathlib import Path
from tbench_relay.cli import main
from tbench_relay.crucible_check import check_crucible_separation


def test_crucible_separation_passes_distinct_and_fails_identical(tmp_path: Path, capsys):
    o = tmp_path / "oracle.py"
    s = tmp_path / "saboteur.py"
    o.write_text("def compute_checksum(payload):\n    return sum(ord(c) for c in payload) % 997\n", encoding="utf-8")
    s.write_text("def dummy_stub():\n    return 0\n", encoding="utf-8")
    assert main(["check-crucible", str(o), str(s), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["ok"] is True and data["token_jaccard"] < 0.85

    same = check_crucible_separation("x = 1", "x = 1")
    assert same["ok"] is False and same["identical"] is True
