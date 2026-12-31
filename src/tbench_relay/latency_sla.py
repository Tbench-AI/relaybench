"""Percentile latency SLA checker (p50/p95/p99) for relay stages."""
from __future__ import annotations
import math

def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    idx = max(0, min(len(xs) - 1, math.ceil((pct / 100.0) * len(xs)) - 1))
    return float(xs[idx])

def check_latency_sla(samples_s: list[float], *, max_p95_s: float, max_p99_s: float) -> dict[str, object]:
    p50 = percentile(samples_s, 50.0)
    p95 = percentile(samples_s, 95.0)
    p99 = percentile(samples_s, 99.0)
    ok = p95 <= max_p95_s and p99 <= max_p99_s
    return {"ok": ok, "p50_s": p50, "p95_s": p95, "p99_s": p99}
