# Contributing to Tbench RelayBench

We welcome new public multi-stage benchmark suites, `HANDOFF.md` lint rules, CLI harness adapters, and router policies.

## Quick Local Setup

```bash
git clone https://github.com/Tbench-AI/relaybench.git
cd relaybench
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows:       .venv\Scripts\activate
pip install -e ".[dev]"
pytest
```

## Authoring a New Benchmark Suite in 5 Minutes (Best First PR)

Use the built-in scaffolding wizard to generate a complete runnable multi-stage suite:

```bash
relaybench new-task my-service-relay --stages 3 --out-dir .
relaybench verify --suite ./my-service-relay --max-crucible-jaccard 0.35
```

Every contributed suite MUST satisfy all verification gates:
1. `NOP = 0.0` (starter workspace fails stage verifiers cleanly).
2. `Oracle = 1.0` across all stages `1..K` plus `tests/test_full_chain.py`.
3. `ablation_drop >= min_stage_ablation_drop` (proving genuine cross-stage dependency).
4. Protected-file SHA-256 locks hold (e.g., `config/suite_spec.json` unchanged).
5. Crucible positive passes (`1.0`), saboteur control fails (`< 1.0`), and Crucible lexical independence holds (`oracle_token_jaccard < 0.35`, proving the alternative solution is genuinely independent rather than copied from the oracle).
6. Regrade determinism (`regrade_diff == 0.0`).
7. Zero leaked tests, solutions, real secrets, or proprietary third-party code in `environment/workspace/`.

## Submitting a Benchmark Run

Package your evaluation artifact into a SHA-256 sealed leaderboard submission bundle and open a PR under `submissions/<org>-<target>/submission.json`:

```bash
relaybench eval --suite ledger-settlement-relay --driver openrouter --chain "anthropic/claude-sonnet-4.6,deepseek/deepseek-v3.2,openai/gpt-5.4" --trials 3 --sandbox docker --stage-timeout 3600 --out run.json
relaybench audit agent_transcript.jsonl --container <name> --protected-glob config/suite_spec.json
relaybench submit-pack --org "Your Org" --target "Your Model Chain" --input run.json --out submissions/your-org-your-chain/submission.json
relaybench verify-submission submissions/your-org-your-chain/submission.json
```

`--stage-timeout 3600` enables 1-hour hard-context-reset shifts with per-leg `handoff_bytes` telemetry. `relaybench audit` checks raw JSONL agent transcripts for container escapes, network egress, hidden-artifact peeks, and protected-file tampering. Local endpoints are also supported via `--driver openai-compat` for offline testing (`leaderboard_eligible: false`).

See [submissions/README.md](submissions/README.md) for full instructions.

## Pull Request Checklist

- Pure Python 3.11+ stdlib in `src/tbench_relay/` (zero external runtime dependencies).
- Honest model identities (no cross-version aliasing) and explicit provenance fields.
- `pytest` and `relaybench verify --all` pass cleanly on both Linux and Windows.
- Zero held-out suites, real secrets, or proprietary third-party code leaked.
