# RelayBench Execution Provenance & Model Identity Contract

## Honest Model Identity

RelayBench prohibits silent cross-version model aliasing. Every canonical model identifier in `relaybench models` maps 1:1 to a verifiable `provider/model` slug, and every evaluated leg records:

```json
{
  "requested_model": "anthropic/claude-sonnet-4-6",
  "resolved_model": "anthropic/claude-sonnet-4-6",
  "returned_model": "anthropic/claude-sonnet-4-6",
  "driver": "openrouter",
  "identity_verified": true
}
```

For `openai-compat`, IDs are case-sensitive and server-defined. The requested ID must appear in the catalog and match the completion's `model` field exactly. This checks the server's claim only. It cannot attest to the weights loaded by the server. Runs remain `unverified_local` with incomplete billing information. Both `--skip-preflight` and `--max-budget-usd` are rejected.

The native CLI presets use the installed Codex, Aider, OpenHands CLI, and Goose executables. Pass exact harness-native IDs with `--chain`. RelayBench compares the ID reported by the harness with the ID it passed to the harness. An absent, ambiguous, or different ID leaves `identity_verified` false. A match records the harness's claim.

CLI presets run on the host with `unverified_local` provenance and are ineligible for the leaderboard. Credentials can come from the harness's own configuration or its allowlisted provider environment variables. OpenHands CLI uses `LLM_API_KEY` with an optional `LLM_BASE_URL`. Goose uses the configured provider or `GOOSE_PROVIDER`. Custom executable paths use `RELAYBENCH_<DRIVER>_BIN`, with uppercase driver names and underscores in place of hyphens. Use a native executable on Windows.

Each preset leg records its exit code, timeout state, sanitized excerpts, workspace changes, and any reported accounting under `harness`. Missing usage and price fields are null. With `--out-dir`, `run_report.json` links to each leg's log and bounded workspace diff. The spending cap applies to live OpenRouter runs.

## Execution Coverage & Eligibility

Every `relaybench eval` output records an explicit execution contract:

- `tasks_expected` / `tasks_executed`
- `trials_expected` / `trials_executed`
- `coverage`: `"full"` only when every expected task and trial ran; otherwise `"partial"`.
- `driver_actual`: `"oracle" | "nop" | "openrouter" | "openai-compat" | "cli" | "codex" | "aider" | "openhands" | "goose"`
- `worker_sandbox`: `"local" | "docker" | "host" | "openrouter_api" | "openai_compat_api"` (`host` for CLI harnesses, `openrouter_api` for remote API driver)
- `grader_sandbox`: `"local" | "docker"`
- `topology_actual`: `"sequential" | "swarm_worktree" | "multi_repo"`, the topology requested for the run. In `swarm_worktree` runs, `swarm_fanout_stages` counts the stages that really fanned out, and `merge_conflicts_total`, `semantic_merge_scores` and `cleanup_deterministic` are recorded next to it. In `multi_repo` runs, each repository declared under `repos` maintains its own SHA-256 protected-file baseline verified before and after grading.
- `status`: `"COMPLETED"` or `"PAUSED_QUOTA"` (with `paused_quota: true` and CLI exit code `42`) when `--checkpoint-dir` pauses cleanly on a structured quota/rate-limit error; `resumed_from_checkpoint` records whether prior stages were restored from a POSIX tar checkpoint.
- `provenance`: `"calibration"` for oracle/nop runs, `"live_verified"` ONLY for full-coverage Docker-isolated live API runs with 100% verified model identities, and `"unverified_local"` otherwise.
- `leaderboard_eligible`: `true` strictly when `provenance == "live_verified"`.
- `hard_context_reset`: `true` (every stage runs with a fresh context and only `/workspace` + `HANDOFF.md` survive between shifts).
- `profile`, `chain_timeout_sec`, `stage_timeout_sec`, `handoff_grace_sec`, `allow_stage_recovery`: active timeout profile and recovery policy (`standard` = `18000s` pool / `3600s` stage; `long_horizon` = `57600s` pool / `3600s-14400s` stage + `300s` handoff grace turn).

A fan-out leg's `accounting_complete` and `identity_verified` are `true` only when they are true for every worker.

### Budget cap on a fan-out stage

OpenRouter has no per-request spend ceiling, so two paid requests in flight at once could pass a cap that each one fits under alone. With `--max-budget-usd`, a paid fan-out stage therefore sends one request at a time, in worker order:

- Each worker's ceiling is an equal share of the budget that remained when the stage started. Its `max_tokens` is set from that share and the catalog prices, and retries draw on the same share.
- The relay reads each bill before it sends the next request. If a bill is above the worker's share, or the provider returned no cost, no further request is sent. The remaining workers fail with `BUDGET_EXCEEDED`, the leg fails, and `budget_exhausted` is `true`.
- One request can still be billed above its share, because the bill only arrives with the response. That overshoot is limited to a single request. A second request is never added on top of it.

Without `--max-budget-usd` the workers run at the same time. The `swarm` object records which happened in `worker_concurrency`: `1` for a capped paid stage, otherwise the worker count.

### Fan-out infrastructure errors

A merge that does not complete is rolled back to the last merged commit before anything is graded. If the rollback cannot be verified the leg fails with `MERGE_ROLLBACK_FAILED`. If a worker checkout, its git registration or its branch is still there after cleanup the leg fails with `WORKTREE_CLEANUP_FAILED`. In both cases the leg is not graded, its status is `INFRASTRUCTURE_ERROR`, the trial ends, and the run is never `live_verified`.

## Clean-Room Transcript Auditing

Run `relaybench audit <transcript.jsonl> [--container <name>] [--protected-glob config/suite_spec.json]` to inspect raw agent JSONL logs for:

- `container_escape`: shell commands executed outside the declared target container name.
- `network_attempt`: outbound fetch/install commands (`curl`, `wget`, `pip install`, `uv pip`, `apt-get install`, `http://`, `https://`).
- `hidden_artifact_access`: attempts to inspect `tests/stage_tests`, `test_full_chain.py`, `/solution/solve.py`, or `/crucible/`.
- `protected_file_tamper`: mutating shell commands referencing any protected file glob.

The command exits `0` when `clean_room` is `true` and `1` when any violation is found, reporting `models_seen` and token usage totals (`input_tokens`, `cache_read_tokens`, `output_tokens`, `reasoning_tokens`).
