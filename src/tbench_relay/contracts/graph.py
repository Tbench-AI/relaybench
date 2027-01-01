"""Multi-agent `.relay` contract dependency graph analyzer and Mermaid / Graphviz DOT exporter."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import check_contract_static, parse_contract_file


def _safe_node_id(label: str) -> str:
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in label)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"n_{cleaned}"
    return cleaned


def build_contract_graph(
    contract_paths: Sequence[Path],
    *,
    engine: str = "stdlib",
) -> dict[str, Any]:
    """Parse one or more `.relay` contracts, verify edges statically, and detect cycles."""
    nodes: set[str] = set()
    edges: list[dict[str, Any]] = []
    adj: dict[str, list[str]] = {}

    for path in contract_paths:
        spec = parse_contract_file(path)
        res = check_contract_static(spec, engine=engine)
        sender = str(spec.sender)
        receiver = str(spec.receiver)
        nodes.add(sender)
        nodes.add(receiver)
        adj.setdefault(sender, []).append(receiver)
        edges.append(
            {
                "contract": str(spec.name),
                "path": str(path),
                "sender": sender,
                "receiver": receiver,
                "ok": bool(res["ok"]),
                "failure_count": len(res.get("failures") or []),
            }
        )

    # Detect directed cycles via DFS 3-color marking
    color: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    cycles: list[list[str]] = []

    def _dfs(u: str, stack: list[str]) -> None:
        color[u] = 1
        stack.append(u)
        for v in adj.get(u, ()):
            st = color.get(v, 0)
            if st == 1:
                idx = stack.index(v)
                cycles.append([*stack[idx:], v])
            elif st == 0:
                _dfs(v, stack)
        stack.pop()
        color[u] = 2

    for n in sorted(nodes):
        if color.get(n, 0) == 0:
            _dfs(n, [])

    return {
        "nodes": sorted(nodes),
        "edges": edges,
        "has_cycles": len(cycles) > 0,
        "cycles": cycles,
        "all_contracts_ok": all(e["ok"] for e in edges),
    }


def render_contract_graph_mermaid(graph: dict[str, Any]) -> str:
    """Render a contract dependency graph as a Mermaid `flowchart LR` diagram."""
    lines = ["flowchart LR"]
    for n in graph["nodes"]:
        nid = _safe_node_id(n)
        lines.append(f'    {nid}["{n}"]')
    for e in graph["edges"]:
        s = _safe_node_id(e["sender"])
        r = _safe_node_id(e["receiver"])
        status = "OK" if e["ok"] else "FAIL"
        lines.append(f'    {s} -->|"{e["contract"]} ({status})"| {r}')
    return "\n".join(lines) + "\n"


def render_contract_graph_dot(graph: dict[str, Any]) -> str:
    """Render a contract dependency graph as Graphviz DOT."""
    lines = ["digraph relay_contracts {", "    rankdir=LR;"]
    for n in graph["nodes"]:
        nid = _safe_node_id(n)
        lines.append(f'    {nid} [label="{n}"];')
    for e in graph["edges"]:
        s = _safe_node_id(e["sender"])
        r = _safe_node_id(e["receiver"])
        color = "darkgreen" if e["ok"] else "crimson"
        lines.append(f'    {s} -> {r} [label="{e["contract"]}", color="{color}"];')
    lines.append("}")
    return "\n".join(lines) + "\n"
