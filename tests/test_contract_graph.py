"""Tests for `relaybench contract graph` Mermaid/DOT/JSON exporter and cycle detection."""

from __future__ import annotations

import json
from pathlib import Path

from tbench_relay.cli import main as relay_main
from tbench_relay.contracts.graph import (
    build_contract_graph,
    render_contract_graph_dot,
    render_contract_graph_mermaid,
)

ROOT = Path(__file__).resolve().parents[1]


def test_contract_graph_exports_mermaid_dot_and_json_for_example_contracts(tmp_path: Path) -> None:
    examples = sorted((ROOT / "examples").glob("*.relay"))
    assert len(examples) >= 1
    graph = build_contract_graph(examples)
    assert len(graph["nodes"]) >= 2
    assert len(graph["edges"]) == len(examples)
    assert graph["has_cycles"] is False

    mmd = render_contract_graph_mermaid(graph)
    assert "flowchart LR" in mmd
    assert "-->|" in mmd

    dot = render_contract_graph_dot(graph)
    assert "digraph relay_contracts" in dot
    assert "->" in dot

    out_json = tmp_path / "graph.json"
    rc = relay_main(["contract", "graph", str(examples[0]), "--format", "json", "--out", str(out_json)])
    assert rc in (0, 1)
    loaded = json.loads(out_json.read_text(encoding="utf-8"))
    assert loaded["edges"][0]["contract"] == graph["edges"][0]["contract"]


def test_contract_graph_detects_directed_cycle(tmp_path: Path) -> None:
    ex_text = (ROOT / "examples" / "worker-reviewer.relay").read_text(encoding="utf-8")
    c1 = tmp_path / "a_to_b.relay"
    c2 = tmp_path / "b_to_a.relay"
    c1.write_text(ex_text, encoding="utf-8")
    # Flip sender/receiver to form a cycle
    lines = ex_text.splitlines()
    swapped: list[str] = []
    s_val = r_val = ""
    for ln in lines:
        if ln.strip().startswith("sender"):
            s_val = ln.split("=", 1)[1].strip()
        elif ln.strip().startswith("receiver"):
            r_val = ln.split("=", 1)[1].strip()
    if s_val and r_val:
        for ln in lines:
            if ln.strip().startswith("sender"):
                swapped.append(f"sender = {r_val}")
            elif ln.strip().startswith("receiver"):
                swapped.append(f"receiver = {s_val}")
            else:
                swapped.append(ln)
        c2.write_text("\n".join(swapped) + "\n", encoding="utf-8")
        g = build_contract_graph([c1, c2])
        assert g["has_cycles"] is True
        assert len(g["cycles"]) >= 1
