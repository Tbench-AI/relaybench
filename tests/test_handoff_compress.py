import json
from pathlib import Path
from tbench_relay.cli import main
from tbench_relay.handoff import HANDOFF_TEMPLATE
from tbench_relay.handoff_compress import compact_handoff_text


def test_compact_handoff_enforces_budget_and_preserves_refs():
    bloated = HANDOFF_TEMPLATE + "\n" + ("Extra verbose commentary about intermediate debug logs.\n" * 120)
    res = compact_handoff_text(bloated, max_bytes=1200)
    assert res["within_budget"] is True
    assert res["compacted_bytes"] <= 1200
    assert res["bytes_saved"] > 2000
    assert "## " in res["text"]


def test_compact_handoff_cli_json_and_inplace(tmp_path: Path, capsys):
    p = tmp_path / "HANDOFF.md"
    p.write_text(HANDOFF_TEMPLATE + "\n" + ("Verbose prose line without code refs.\n" * 80), encoding="utf-8")
    rc = main(["compact-handoff", str(p), "--max-bytes", "1024", "--in-place", "--format", "json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["within_budget"] is True
    assert len(p.read_bytes()) <= 1024
