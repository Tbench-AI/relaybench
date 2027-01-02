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
7. **Dual scoring for long-horizon stumped handoffs (`relay-0.2`):**
   - `strict_all_legs_pass` (`passed`): `true` only when every leg and the final cumulative suite pass with intact protected files and zero infrastructure errors.
   - `chain_recovery_pass` (`RECOVERED_PASS`): `true` when the final cumulative workspace passes `100%` with intact protected files even after an intermediate stage timed out or yielded a stumped handoff (`stumped_handoff: true`, `recovered_from_stump: true`). Protected-file tampering or workspace safety violations fail **both** metrics unconditionally.
   - `PAUSED_QUOTA` (exit code `42` with `--checkpoint-dir`): pauses a trial cleanly on structured quota/rate-limit errors without counting as a candidate failure or losing completed upstream stages, enabling exact-budget `--resume`.

## Timeout Profiles (`standard` vs. `long_horizon`)

| Profile | `chain_timeout_sec` | Stage Cap | `handoff_grace_sec` | `allow_stage_recovery` |
|---|---:|---:|---:|:---:|
| `standard` | `18000` (5h) | `3600s` (1h) | `0s` | `false` |
| `long_horizon` | `57600` (16h) | `3600s-14400s` (1h-4h) | `300s` (5m) | `true` |

During `long_horizon` runs, `RELAYBENCH_HANDOFF_DEADLINE_FILE` signals the active harness when the soft grace window begins so a stumped stage can flush `HANDOFF.md` (`RELAY_STUMP_YIELD`) before handoff. On `--resume`, previously elapsed chain time is subtracted from `chain_timeout_sec` so pausing never extends the shared horizon budget.

## Swarm worktree merges

Each fan-out leg of a `--topology swarm_worktree` run has a `swarm` object:

| Field | Meaning |
|---|---|
| `text_merge_clean` | `true` only when every worker branch merged without a text conflict. It is `false` when a worker was excluded. |
| `merge_conflicts` | Number of worker branches that `git merge` could not merge. Each is rolled back, and later branches are still tried. |
| `conflicted_files` | Sorted POSIX paths with conflicts. |
| `semantic_merge_score` | Cumulative stage score of the merged workspace in `[0.0, 1.0]`. It is `0.0` when `text_merge_clean` is `false`, and `null` when the grader itself failed. |
| `worker_concurrency` | How many workers ran at once: the worker count, or `1` for a paid stage under `--max-budget-usd`. |
| `worktrees_spawned`, `worktrees_removed`, `branches_created`, `branches_deleted` | Cleanup counts. |
| `remaining_worker_worktrees`, `remaining_worker_branches`, `cleanup_deterministic` | What `git` still lists after cleanup, and whether nothing was left. |
| `workers` | Branch, commit, changed files, merge status, identity, cost and error of each worker. |

A worker is excluded from the merge when it raises an exception, changes a protected file, leaves an unsafe workspace such as one with symlinks or Windows junctions, or changes its checkout's `.git` pointer or worktree registration (`WORKTREE_METADATA_VIOLATION`). The leg then fails with that worker's error code. A worker whose driver reported an error keeps its edits, as in a sequential stage, and the leg still fails.

The trial repository is kept beside the workspace, never inside it. The tree handed to the grader is the workspace itself, with no `.git` entry in local or Docker mode, and protected files are hashed on that same tree. Only worker checkouts hold a `.git` pointer file. It is left out of protected-file hashes, so a glob as broad as `*` does not flag an unchanged worker. Git metadata that a stage leaves in the workspace fails the leg with `WORKSPACE_SAFETY_VIOLATION`.

A leg fails with `WORKTREE_CLEANUP_FAILED` when `cleanup_deterministic` is `false`, and with `MERGE_ROLLBACK_FAILED` when a failed merge could not be rolled back. Neither leg is graded. See [provenance.md](provenance.md#fan-out-infrastructure-errors).
