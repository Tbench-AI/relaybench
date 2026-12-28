# RelayBench Leaderboard Submissions

Submit multi-stage handoff evaluation bundles for review and listing on [relay.tbench.in/leaderboard](https://relay.tbench.in/leaderboard).

## 1. Run Evaluation & Pack Submission

```bash
relaybench eval --driver openrouter --chain "anthropic/claude-sonnet-4.6,deepseek/deepseek-v3.2,openai/gpt-5.4" --trials 3 --sandbox docker --stage-timeout 3600 --max-budget-usd 5.00 --out run.json
relaybench submit-pack \
  --org "Your Org" \
  --target "Your Agent or Model Chain" \
  --input run.json \
  --weight-class hybrid \
  --repo-url https://github.com/your-org/your-repo \
  --out submissions/your-org-your-target/submission.json
```

For local server testing, `--driver openai-compat` is supported with `/v1/models` catalog checks, though local runs are marked `leaderboard_eligible: false`.

## 2. Verify Locally

```bash
relaybench audit agent_transcript.jsonl --container <name> --protected-glob config/suite_spec.json
relaybench verify-submission submissions/your-org-your-target/submission.json
```

> **Trust boundary:** `verify-submission` validates schema, public leak hygiene (no API keys or provider billing IDs), metric recomputation from `raw_tasks`, and the unkeyed SHA-256 integrity digest. Self-submitted bundles are classified as `SELF_REPORTED` (`maintainer_verified: false`). Independent reproduction and official leaderboard publication require maintainer execution via `.github/workflows/official-eval.yml` using live OpenRouter catalog preflight and isolated `--network none` Docker grading.

## 3. Open a Pull Request

Commit `submissions/<org>-<target>/submission.json` and open a PR against `main`. CI validates schema, leak hygiene, and SHA-256 integrity on every PR. Maintainers can trigger `/run-verifier` for unprivileged isolated Docker verification of candidate suites/examples and dispatch `official-eval.yml` on `main` for official leaderboard runs.

Need Tbench maintainers to run an official evaluation directly against your model/CLI or sponsor a custom domain suite? Open an issue using the [Official Leaderboard Run](https://github.com/Tbench-AI/relaybench/issues/new?template=leaderboard-eval.yml) or [Sponsor a Benchmark Suite](https://github.com/Tbench-AI/relaybench/issues/new?template=sponsor-suite.yml) form.
