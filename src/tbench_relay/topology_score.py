"""DAG fan-in, fan-out, and critical-path depth scorer for multi-stage suites."""
from __future__ import annotations

def score_dag_topology(edges: list[tuple[str, str]]) -> dict[str, object]:
    nodes: set[str] = set()
    adj: dict[str, list[str]] = {}
    in_deg: dict[str, int] = {}
    out_deg: dict[str, int] = {}
    for src, dst in edges:
        nodes.add(src)
        nodes.add(dst)
        adj.setdefault(src, []).append(dst)
        out_deg[src] = out_deg.get(src, 0) + 1
        in_deg[dst] = in_deg.get(dst, 0) + 1
    memo: dict[str, int] = {}

    def depth(u: str, visiting: set[str]) -> int:
        if u in visiting:
            raise ValueError(f"Cycle detected at node {u}")
        if u in memo:
            return memo[u]
        visiting.add(u)
        d = 1 + max((depth(v, visiting) for v in adj.get(u, [])), default=0)
        visiting.remove(u)
        memo[u] = d
        return d

    max_depth = max((depth(n, set()) for n in nodes), default=0)
    return {
        "nodes": len(nodes),
        "edges": len(edges),
        "critical_path_depth": max_depth,
        "max_fan_in": max(in_deg.values(), default=0),
        "max_fan_out": max(out_deg.values(), default=0),
    }
