# Stage 03 - Merger / Incident Closer (`incident`)

Read `HANDOFF.md` and `burst_trace.json`. Add `route_with_burst_mitigation` to `moe_router.py` without breaking Stage 01 `route_tokens` or Stage 02 `dispatch_all_to_all` / `combine_expert_outputs`:

1. `sanitize_logits(raw_logits, nonfinite_clamp=None)`:
   - Convert `"NaN"`/`float("nan")` -> `-1000.0`, `"Inf"`/`float("inf")` -> `50.0`, `"-Inf"`/`float("-inf")` -> `-1000.0` (or overrides in `nonfinite_clamp`).
2. `route_with_burst_mitigation(raw_logits, ep_config, top_k=2, capacity_factor=1.25, overflow_policy="auxiliary_expert", nonfinite_clamp=None)`:
   - Sanitize `raw_logits` using `sanitize_logits(raw_logits, nonfinite_clamp=nonfinite_clamp)`, then run `route_tokens(clean_logits, top_k=top_k, capacity_factor=capacity_factor)`.
   - When `overflow_policy == "drop"`, return `{**base_plan, "rerouted_count": 0, "dispatch": dispatch_all_to_all(base_plan, ep_config)}`.
   - When `overflow_policy == "auxiliary_expert"`, reroute each dropped `(token_idx, dropped_eid)` in token order to the lowest-loaded expert not already selected by that token that still has spare capacity (`load < capacity`), breaking load ties by lowest `expert_id`; renormalize that token's weights equally across its final selected experts if rerouted, update `expert_loads`, `dropped_count`, and return `"rerouted_count"` + `"dispatch": dispatch_all_to_all(...)`.
