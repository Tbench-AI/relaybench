# RelayBench Scoring & Metrics Contract

RelayBench enforces a single unambiguous numeric contract across CLI, JSON exports, and reports:

1. **Internal & JSON scores are fractions in `[0.0, 1.0]`.** UI/Markdown/HTML formatters multiply by `100` once at display time (preventing unit-confusion bugs).
2. **Partial credit vs. reliability are NEVER conflated:**
   - `mean_partial_credit`: arithmetic mean of continuous trial scores in `[0.0, 1.0]`.
   - `pass_at_1_rate`: fraction of executed trials achieving `score >= 1.0`.
   - `combinatorial_pass_pow_k`: exact tau-bench unbiased estimator `C(passes, k) / C(n, k)` when `n >= k`.
   - `empirical_p_pow_k`: plug-in `(passes / n) ** k`.
   - `wilson_95`: exact 95% Wilson score confidence interval on binary passes.
3. **Zero trial-0 borrowing:** Every trial's cost, duration, and per-stage score is preserved and aggregated explicitly across all `k` trials.
4. **Static `HANDOFF.md` score vs. downstream retention:** `relaybench handoff score` measures *static document quality* (`0–100`: byte budget, required sections, file existence under `--root`, verification command evidence, anti-smuggling, and prompt-injection hygiene). Measuring downstream retention requires running paired multi-leg evaluations with `relaybench eval`.
5. **Per-leg handoff byte telemetry:** Every evaluated leg records `handoff_bytes` alongside `handoff_doc_score` so downstream consumers can correlate handoff compactness and transfer rate.
6. **Crucible oracle independence:** Phase 8 of `relaybench verify` computes `oracle_token_jaccard` (normalized Python lexical token overlap between combined stage oracle scripts and each `crucible/valid` solution). Passing `--max-crucible-jaccard 0.35` (or setting `max_crucible_jaccard` in `task.toml`) enforces strict implementation independence.
