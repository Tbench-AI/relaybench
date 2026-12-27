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

## Execution Coverage & Eligibility

Every `relaybench eval` output records an explicit execution contract:

- `tasks_expected` / `tasks_executed`
- `trials_expected` / `trials_executed`
- `coverage`: `"full"` only when every expected task and trial ran; otherwise `"partial"`.
- `driver_actual`: `"oracle" | "nop" | "openrouter" | "openai-compat" | "cli"`
- `worker_sandbox`: `"local" | "docker" | "host" | "openrouter_api" | "openai_compat_api"` (`host` for CLI harnesses, `openrouter_api` for remote API driver)
- `grader_sandbox`: `"local" | "docker"`
- `provenance`: `"calibration"` for oracle/nop runs, `"live_verified"` ONLY for full-coverage Docker-isolated live API runs with 100% verified model identities, and `"unverified_local"` otherwise.
- `leaderboard_eligible`: `true` strictly when `provenance == "live_verified"`.
