"""Deterministic replay diff builder comparing baseline vs candidate relay rewards."""
from __future__ import annotations

def diff_replay_rewards(baseline: dict[str, float], candidate: dict[str, float], *, tol: float = 1e-6) -> dict[str, object]:
    all_ids = sorted(set(baseline.keys()) | set(candidate.keys()))
    improved: list[str] = []
    regressed: list[str] = []
    unchanged: list[str] = []
    for tid in all_ids:
        b = baseline.get(tid, 0.0)
        c = candidate.get(tid, 0.0)
        if c > b + tol:
            improved.append(tid)
        elif c < b - tol:
            regressed.append(tid)
        else:
            unchanged.append(tid)
    return {"improved": improved, "regressed": regressed, "unchanged": unchanged, "ok": len(regressed) == 0}
