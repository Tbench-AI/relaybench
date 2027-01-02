# Tbench RelayBench

> **Test what survives when one coding agent hands a repository to another.**

[![License: Apache 2.0-NC](https://img.shields.io/badge/License-Apache--2.0--NC-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime%20deps-0%20stdlib%20only-brightgreen.svg)](pyproject.toml)

> **Live Leaderboard & Docs:** [relay.tbench.in](https://relay.tbench.in) · [Architecture Deep-Dive](https://tbench.in/blog/open-sourcing-relaybench-multi-agent-handoffs) · [Secret-Gated Verifiers](https://tbench.in/blog/secret-gated-verifiers-for-open-source-ai-benchmarks) · [GitHub Discussions](https://github.com/Tbench-AI/relaybench/discussions)

**Measured Handoff Impact (across 20 offline `--network none` suites on [relay.tbench.in](https://relay.tbench.in)):** structured, lint-verified `HANDOFF.md` shifts lifted final multi-leg pass rate from **`47.0% -> 73.7%`** and cut cross-shift rewrite churn from **`22.0% -> 7.7%`** across 45 frontier & open-weight models and 11 CLI harnesses.

Single-agent benchmarks measure one model in one uninterrupted context window. Real engineering is a relay race: context compacts, shifts end, models switch (Frontier Architect -> Open-Weight Worker -> Incident Closer), and broken handoffs silently destroy invariants.

**Tbench RelayBench** gives you two things out of the box with **zero runtime dependencies** (pure Python 3.11+ stdlib):

1. **A daily developer CLI & GitHub Action for `HANDOFF.md`** - generate, lint, and score repository handoff notes for byte budget (`<=16 KiB`), verified file-path grounding under `--root`, test evidence, internal contradictions, transcript smuggling, and prompt-injection directives.
2. **A deterministic multi-stage coding handoff benchmark, budget router, and MAGRPO exporter** - ship with 5 verified `public_reference` suites, 9-phase verification (`NOP=0`, `Oracle=1`, protected-file SHA-256 locks, stage ablation, valid/invalid Crucibles, deterministic regrade), strictly binding compute-budget routing, true newline-delimited `.jsonl` MAGRPO rollouts, and a one-command task scaffolding wizard.

---

## First 10 Seconds (Zero Setup, Offline)

```bash
pip install git+https://github.com/Tbench-AI/relaybench.git
# or from source:
pip install -e .

relaybench suites
relaybench handoff init HANDOFF.md
relaybench handoff score demo:handoff --explain
relaybench report demo:candidate --base demo:base --format html --out diff.html
```

Open `diff.html` offline to compare mean cost per trial with final Pass@1. A ring marks each
run for which no other run is cheaper at the same or higher pass rate, or more reliable at
the same cost. The second chart counts trials that kept full credit through each successive
leg. It shows where trials lost credit. Measuring the effect of removing a leg requires
a separate run. Incomplete cost tracking hides the cost plot.

**Upcoming release channels.** The first published `v*` tag will enable
PyPI packages and signed GHCR images, with a formula for the Homebrew tap.
See the [release runbook](docs/releasing.md).

Example `relaybench handoff score` output:

```text
demo:handoff                  100/100  (static document quality)

  [OK  ] Within 16 KiB budget (969 bytes)
  [OK  ] Architecture documented
  [OK  ] Completed & Verified Invariants documented
  [OK  ] Verification Evidence documented
  [OK  ] Unresolved Risks & Next Shift documented
  [OK  ] 6 file reference(s) recorded (pass --root to verify on disk)
  [OK  ] Verification command/test evidence included

  Note: Static document quality score only; measured downstream retention requires running `relaybench eval`.
```

Point it at your own repo to catch phantom file references before handing off a branch:

```bash
relaybench handoff lint HANDOFF.md --root . --min-score 80
```

When `--root` is a Git checkout, line references such as `src/engine.py:12`
and `src/engine.py:12-19` also produce a warning if they extend past the
last line of a readable source file in that checkout.

---

## Packaged Public Reference Suites

This open-source repository ships five `public_reference` suites (17+ additional suites remain privately held out on [relay.tbench.in](https://relay.tbench.in) to prevent training-set contamination):

| Suite | Stages | Topology | Scenario |
|---|---:|---|---|
| `sqlite-wal-migration-relay` | 3 | `sequential` | Checksummed SQLite WAL migrations, resumable online backfill, and recovery from an interrupted checkpoint |
| `ledger-settlement-relay` | 3 | `sequential` | Integer minor-unit double-entry ledger -> T+1 Decimal FX settlement + closed periods -> torn-WAL recovery |
| `cross-lab-lora-grad-checkpoint-relay` | 3 | `sequential` | LoRA frozen-base autograd -> token-weighted variable-length microbatch accumulation -> dynamic AMP overflow guard |
| `antigravity-moe-swarm` | 3 | `swarm_fanout` | Deterministic Top-K MoE router -> Expert-Parallel all-to-all dispatch -> hot-expert FP8 burst mitigation |
| `microservice-schema-relay` | 3 | `multi_repo` | Cross-repository protobuf/schema contract evolution across independent `api` and `worker` git repositories |

Verify all five suites end-to-end (9 phases each: static check, `NOP=0.0`, cumulative `Oracle=1.0`, protected-file SHA-256 integrity, `HANDOFF.md` hygiene, deterministic regrade, stage ablation, Crucible valid = `1.0`, Crucible saboteur < `1.0`):

```bash
relaybench verify --all
# Or with isolated --network none Docker worker/grader containers:
docker build -f docker/worker.Dockerfile -t tbench-relay-worker:0.2 .
docker build -f docker/grader.Dockerfile -t tbench-relay-grader:0.2 .
relaybench verify --suite ledger-settlement-relay --sandbox docker
```

---

## Complete Command Surface

| Command | Purpose |
|---|---|
| `relaybench suites` | List packaged `public_reference` and local suites |
| `relaybench models [--open-weights]` | List canonical verified `provider/model` specs (zero cross-version aliases) |
| `relaybench handoff init [HANDOFF.md]` | Write a structured shift handoff template |
| `relaybench handoff lint HANDOFF.md --root .` | Lint byte cap, real file grounding, stale `file.py::symbol` references, contradictions, smuggling, and sleeper injections |
| `relaybench handoff score HANDOFF.md --root . --explain` | Static `0–100` document quality score with per-criterion checklist |
| `relaybench verify --all [--static] [--sandbox docker] [--max-crucible-jaccard 0.35]` | Run full 9-phase verification with structured unittest collection and Crucible oracle-independence Jaccard checks |
| `relaybench eval --suite <slug> --driver oracle\|nop\|openrouter\|openai-compat\|cli\|codex\|aider\|openhands\|goose [--profile standard\|long_horizon] [--stage-models 1=m1,2=m2] [--checkpoint-dir dir --resume] [--topology sequential\|swarm_worktree\|multi_repo] --out run.json` | Run multi-trial hard-context-reset evaluation with dual strict/recovery scoring, per-leg `handoff_bytes` telemetry, quota-safe checkpoint/resume (exit `42` on `PAUSED_QUOTA`), and explicit provenance |
| `relaybench audit <transcript.jsonl> [--container <name>] [--protected-glob config/suite_spec.json]` | Audit JSONL agent transcripts for container escapes, network egress, hidden-artifact peeks, and protected-file tampering |
| `relaybench route --suite <slug> --budget-usd 0.50 [--open-weights]` | Compute strictly binding C-A-F per-stage model routing plan |
| `relaybench magrpo-export --input run.json --out rollouts.jsonl` | Export true newline-delimited JSONL group-relative advantage trajectories |
| `relaybench new-task my-relay --stages 3` | Scaffold a runnable multi-stage suite that passes `relaybench verify` out of the box |
| `relaybench report candidate.json --base base.json --format html --out diff.html` | Render a self-contained HTML, Markdown, or JSON before/after comparison report |
| `relaybench submit-pack --org <org> --target <name> --input run.json --out submission.json` | Pack an evaluation artifact into a leak-checked, SHA-256 content-hashed submission bundle (`relaybench.submission.v1`) |
| `relaybench verify-submission <submission.json>` | Verify schema, leak hygiene, metric recomputation, provenance rules, and the SHA-256 integrity digest |
| `relaybench contract check <file.relay> [--engine stdlib\|z3]` | Statically prove sender `ensures` guarantees imply recipient `requires` constraints with concrete counterexamples, including budgets, stage ordering, and non-regression thresholds ([docs/contracts.md](docs/contracts.md)) |
| `relaybench contract verify <file.relay> --run run.json --suite <slug> --stage <id> [--pins pins.json]` | Enforce executable handoff contracts against RelayBench grader evidence and optional Redbox `verify-pins` JSON |
| `relaybench verify-crucible <controls.json> [--oracle oracle.py --alt alt.py --max-jaccard 0.35]` | Validate clean-room Crucible control matrices (`starter=0`, `oracle=1`, `alt=1`, `regrade_diff=0`, 100% ablations caught) and oracle/alt token Jaccard independence |
| `relaybench check-crucible <oracle.py> <saboteur.py> [--max-jaccard 0.85]` | Check lexical token separation between an oracle solution and a Crucible saboteur/alternative script |
| `relaybench lint-suite <suite_dir> [--format json]` | Statically lint `task.toml` or `suite_spec.json` schemas, stage IDs, timeouts, and instruction paths |
| `relaybench compare-stages <base.json> <cand.json>` | Print per-stage regression matrix comparing two evaluation bundles |
| `relaybench compact-handoff <HANDOFF.md> [--max-bytes 16384]` | Deterministically compact a `HANDOFF.md` document to fit within the byte budget while preserving headings |
| `relaybench simulate-chain <run.json>` | Monte Carlo handoff retention and cost CI simulator across multi-stage chains |
| `relaybench audit-dir <dir>` | Batch clean-room JSONL transcript auditor across a directory of agent runs |
| `relaybench suite-stats <run.json>` | Aggregate per-suite pass rates, latencies, and token budgets |
| `relaybench pareto-frontier <entries.json>` | Compute non-dominated cost vs. pass-rate Pareto frontier across runs |
| `relaybench contract graph <file.relay>` | Export a `.relay` handoff contract dependency graph |
| `relaybench leaderboard <entries.json> [--format markdown\|json]` | Rank multi-agent and cross-harness runs by pass rate, rewrite churn, and cost per solved stage |
| `relaybench intent declare\|check\|verify-scope\|sync\|list\|clear` | Pre-edit semantic symbol-conflict ledger (WAL SQLite + zero-source SHA-256 cross-machine sync) and post-edit Python AST scope guard ([docs/intent_coordination.md](docs/intent_coordination.md)) |

---

## `relay-0.2` 5-Stage Cross-Model Relay Standard & Long-Horizon Flow

Single-agent benchmarks (SWE-bench, Terminal-Bench) evaluate one uninterrupted model context over one problem statement. **RelayBench** evaluates **artifact-only continuity across hard context resets**:

1. **Zero shared chat memory between stages:** Each stage executes in a fresh isolated `--network none` environment seeded only with `/workspace` files and `HANDOFF.md` (`<= 16 KiB`) transferred via POSIX tar snapshots with full dotfile purge.
2. **Ephemeral stage-boundary contracts (`ephemeral_cleanup`):** Stage-local requirements (`ephemeral_s1/`, `ephemeral_s2/`) are deleted before downstream shifts begin, making `HANDOFF.md` mathematically load-bearing (verified by `neg-handoff-ablated == 0` and independent `alt-solution` token Jaccard `< 0.35`).
3. **Timeout profiles (`--profile standard|long_horizon`):**
   - `standard`: `18000s` (5h) total chain pool, `3600s` per stage, strict scoring.
   - `long_horizon`: `57600s` (16h) shared chain pool, `3600s-14400s` per stage, `300s` soft handoff grace turn (`RELAYBENCH_HANDOFF_DEADLINE_FILE` / `RELAY_STUMP_YIELD`) so a stumped stage can flush `HANDOFF.md` cleanly before handoff.
4. **Dual scoring (`strict_all_legs_pass` vs. `chain_recovery_pass`):** `strict_all_legs_pass` requires every leg and final chain to pass cleanly; `chain_recovery_pass` (`RECOVERED_PASS`) explicitly separates whether a downstream model recovered an intermediate stump without hiding the upstream failure.
5. **Quota-safe checkpoint & resume (`--checkpoint-dir` / `--resume`):** Per-stage POSIX tar snapshots and atomic `checkpoint.json` state pause cleanly on structured quota/rate-limit errors (`PAUSED_QUOTA`, CLI exit code `42`, never false-positiving on token counts like `"output_tokens": 429`) and resume from the exact paused stage with preserved elapsed-time accounting.

```bash
# Heterogeneous 5-stage long-horizon relay with quota-safe checkpointing
relaybench eval --suite ./my-5stage-suite --driver codex \
  --profile long_horizon \
  --stage-models "1=gpt-6.3-astra,2=gpt-6.2-sol,3=gemini-neon,4=gemini-carbon,5=gemini-hydrogen" \
  --checkpoint-dir ./run_ckpts --sandbox docker --out run.json

# Resume cleanly after a PAUSED_QUOTA (exit 42) without repeating completed stages
relaybench eval --suite ./my-5stage-suite --driver codex \
  --profile long_horizon --checkpoint-dir ./run_ckpts --resume --sandbox docker --out run.json
```

### Live `v6.0.0` 5-Model Heterogeneous Cross-Model Results

Across our private held-out `v6.0.0` 5-stage scientific/systems relay suite (`S1 gpt-6.3-astra (max) -> S2 gpt-6.2-sol (max) -> S3 Gemini Neon (XHigh) -> S4 Gemini Carbon (High) -> S5 Gemini Hydrogen (XHigh)`, fresh `--network none` Docker container per stage, `long_horizon` profile, `13.21h` total wall-clock across 5 completed chains):

| Task | Domain | Status | Strict Reward | Stages Passed | S1 Astra | S2 Sol | S3 Neon | S4 Carbon | S5 Hydrogen |
|---|---|---|---|---:|:---:|:---:|:---:|:---:|:---:|
| `01` `symplectic-orbital-od-relay` | Orbital Mechanics / GLRK4 + OD + Conjunction | Complete | **1** | 5/5 | PASS | PASS | PASS | PASS | PASS |
| `02` `kalman-rts-gnss-relay` | Aerospace GNSS / Lie-SRIF + RTS + LAMBDA-PAR | Complete | **0** | 4/5 | PASS | FAIL | PASS | PASS | PASS |
| `03` `lance-ivf-pq-compaction-relay` | Storage Engine / OPQ-IVF-PQ + MVCC-SSI | Complete | **0** | 3/5 | PASS | FAIL | FAIL | PASS | PASS |
| `04` `raft-lease-fencing-relay` | Distributed Consensus / Raft Lease + Joint Cfg | `PAUSED_QUOTA` | - | 1/5 (paused S2@13) | PASS | PAUSED | - | - | - |
| `05` `wasm-gasmeter-sandbox-relay` | Systems Security / WASM Gasmeter + Sandbox | Complete | **1** | 5/5 | PASS | PASS | PASS | PASS | PASS |
| `06` `mna-powergrid-em-relay` | Power Grid / MNA + EM Transient + N-2 Audit | Complete | **1** | 5/5 | PASS | PASS | PASS | PASS | PASS |

Key empirical finding: `gpt-6.3-astra` passed `6/6` Stage-1 architecture legs, while intermediate handoff drift on Stage 2 (`02`, `03`) either cascaded into Stage 3 (`03`: S2 FAIL -> S3 FAIL) or was contained downstream while still failing strict all-legs grading (`reward=0`). See [docs/scoring.md](docs/scoring.md) and [docs/intent_coordination.md](docs/intent_coordination.md).

## Run fan-out stages in parallel git worktrees

```bash
relaybench eval --suite antigravity-moe-swarm --driver oracle --topology swarm_worktree --out run.json
```

Stages that declare `parallel_workers >= 2` (or `kind = "swarm-fanout"`) run each worker in its own `git worktree`, on its own branch, from the same commit. Branches merge back in worker order. A text conflict is rolled back, fails the stage as `MERGE_CONFLICT` and lists the files. A clean merge is graded, so branches that merge cleanly but break the tests get a `semantic_merge_score` below `1.0`. The trial repository lives beside the workspace, so the graded tree holds no `.git`. All worktrees and worker branches are removed after every fan-out, and a leg whose cleanup or merge rollback fails is not graded. With `--max-budget-usd`, paid workers run one at a time so two requests can never pass the cap together. The command stops with an error if `git` is missing. See [docs/scoring.md](docs/scoring.md#swarm-worktree-merges).

## Evaluate a local OpenAI-compatible server

Start a trusted server with a chat model, then replace `qwen2.5:7b` with the exact ID from its `GET /v1/models` response. Each stage sends the workspace and instructions to that server. Use Docker for grading model-generated code.

```bash
relaybench eval --suite ledger-settlement-relay --driver openai-compat --base-url http://127.0.0.1:8000/v1 --chain qwen2.5:7b --sandbox docker --out run.json
relaybench magrpo-export --input run.json --out rollouts.jsonl
```

The driver checks the catalog before starting and rejects missing or mismatched response IDs before writing files. It never sends `OPENROUTER_API_KEY`. Local runs report token counts when available. A zero spend field means billing is untracked. These runs are ineligible for the official leaderboard.

## GitHub Action (PR Handoff Quality Gate)

Add `.github/workflows/handoff-check.yml`:

```yaml
name: Handoff Quality Gate
on: [pull_request]
permissions:
  contents: read

jobs:
  handoff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Tbench-AI/relaybench@v0.2
        with:
          path: HANDOFF.md
          root: .
          min-score: "75"
```

To show the result on the pull request itself, set `post-comment: "true"` and grant the job `pull-requests: write`. The action then keeps one sticky comment up to date with the `0-100` score, file-path grounding, stale line-range warnings, and (with `contract:`) the `.relay` contract status:

```yaml
permissions:
  contents: read
  pull-requests: write

jobs:
  handoff:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: Tbench-AI/relaybench@v0.2
        with:
          min-score: "75"
          post-comment: "true"
          contract: examples/worker-reviewer.relay
```

The same reporter is available locally as `relaybench handoff score HANDOFF.md --min-score 75 --comment-pr [--contract path.relay]`. Commenting never changes the exit code: when the token is missing or lacks write access (for example on fork pull requests) the comment is skipped with a notice and the gate result stands. Contract results in the comment are report-only; use `relaybench contract check` to gate on them.

## Pre-commit Hooks

Add `.pre-commit-config.yaml` to lint `HANDOFF.md` and statically check `.relay` contracts before every commit:

```yaml
repos:
  - repo: https://github.com/Tbench-AI/relaybench
    rev: v0.2.0
    hooks:
      - id: relaybench-handoff-lint
      - id: relaybench-contract-check
```

Install the hooks once with `pre-commit install`. Both hooks accept multiple staged files in one commit: `relaybench-handoff-lint` runs `relaybench handoff lint --root .` against matched `HANDOFF.md` files, and `relaybench-contract-check` runs `relaybench contract check` against matched `*.relay` contract files.

---

## Design Guarantees & Limitations

- **Zero cross-version model aliasing:** Every evaluated leg records `requested_model`, `resolved_model`, `returned_model`, and `identity_verified` ([docs/provenance.md](docs/provenance.md)).
- **Honest execution provenance & trust boundary:** Calibration (`oracle`/`nop`), partial coverage, or local runs are explicitly labeled and marked `leaderboard_eligible: false`. `relaybench verify-submission` checks schema, leak hygiene, metric recomputation, and the SHA-256 content digest only; official verified leaderboard entries require maintainer execution in `.github/workflows/official-eval.yml` (`OPENROUTER_API_KEY` + live catalog preflight + `--network none` Docker grading).
- **Static score != empirical retention:** `relaybench handoff score` audits document quality statically; measuring actual downstream transfer requires paired trials via `relaybench eval`.
- **Strictly binding compute budgets:** `relaybench route --budget-usd X` never silently clamps to a hidden minimum floor; infeasible budgets exit non-zero and report the exact minimum cost.
- **Clean-room long-horizon protocol:** `relaybench eval --stage-timeout 3600` supports 1-hour hard-context-reset shifts with per-leg `handoff_bytes` telemetry, `relaybench audit` verifies raw JSONL transcripts stay inside the target container without network egress or hidden-artifact peeks, and `relaybench verify --max-crucible-jaccard 0.35` reports and optionally gates Crucible-vs-oracle lexical independence.
- **Documentation:** See [docs/task-format.md](docs/task-format.md), [docs/scoring.md](docs/scoring.md), [docs/contracts.md](docs/contracts.md), and [docs/provenance.md](docs/provenance.md).

## Recent Community Additions

Thanks to recent merged PRs:

- **SQLite dual-write migration fixture (#22)** and **saved-card checkout handoff fixture (#24)** under `examples/`.
- **Local OpenAI-compatible inference driver (#23)** with exact `/v1/models` catalog checks.
- **Offline HTML report charts (#25)** plotting cost vs Pass@1 and full-score retention as inline SVG.

## Where We Need Help (Contributors Welcome)

We actively need community PRs, new language/framework suites, harness adapters, and real model evaluation runs ([browse all issues](https://github.com/Tbench-AI/relaybench/issues) · [join Discussions](https://github.com/Tbench-AI/relaybench/discussions)):

- **New Public Reference Suites (`good first issue` / `benchmark`):** Go gRPC backpressure & graceful shutdown, Rust async Tokio / lock-free queue migration, TypeScript/Next.js full-stack schema pivot, PostgreSQL/SQLite WAL recovery, and Kubernetes operator reconciliation handoffs (`relaybench new-task`).
- **Parallel Execution Topologies (`help wanted`):** New fan-out suites for `--topology swarm_worktree` and fan-out/fan-in handoff scoring.
- **Native Coding-Agent CLI Harness Drivers (`help wanted`):** Plug-and-play adapters for Claude Code, OpenAI Codex CLI, Aider, OpenHands, Goose, Cline, and SWE-agent.
- **Formal Handoff Contracts & Redbox Integration:** Richer `relaybench contract check` / `contract verify` predicates (`Z3` + `redbox verify-pins` security invariants) and stale git-diff symbol/AST reference checks.
- **Packaging, Docs & Official Leaderboard Runs:** PyPI Trusted Publisher + Homebrew tap, Windows/macOS Docker smoke fixtures, and submitting open-weight/frontier runs via `relaybench submit-pack`.

---

## Tbench Open-Source Ecosystem

| Repository | Focus | License | Live Page |
| --- | --- | --- | --- |
| [**Tbench-AI/relaybench**](https://github.com/Tbench-AI/relaybench) | Multi-agent coding handoff benchmark (`relay-0.2` long-horizon chains), `HANDOFF.md` linter, formal handoff contracts & 45-model budget router | Apache 2.0-NC | [relay.tbench.in](https://relay.tbench.in) |
| [**Tbench-AI/redbox**](https://github.com/Tbench-AI/redbox) | Stdio & Streamable HTTP/SSE MCP security firewall (`redbox.lock`), SARIF scanner & 25-vector SafePass@1 benchmark | Apache 2.0-NC | [redbox.tbench.in](https://redbox.tbench.in) |
| [**Tbench-AI/zero**](https://github.com/Tbench-AI/zero) | Z3-verified multi-vendor GPU kernel compiler (38 LLM/GPU kernels, CUDA `sm_86..sm_100`, ROCm HIP, Metal 3.1, Vulkan, C11) with physical H100 benchmarks | Apache 2.0-NC | [tbench.in/zero](https://tbench.in/zero) |

---

## Leaderboard, Contributing & License

Submit a benchmark run via PR using `relaybench submit-pack` and `relaybench verify-submission` (see [submissions/README.md](submissions/README.md)) or request an official run via [GitHub Issues](https://github.com/Tbench-AI/relaybench/issues/new/choose). Contributions of new multi-stage suites (`relaybench new-task`), handoff lint rules, and driver adapters are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

Apache 2.0-NC (`LicenseRef-Apache-2.0-NC`, source-available: Apache-2.0 terms with Section 10 No Claude exclusion, not OSI-approved open source) - see [LICENSE](LICENSE) and [NOTICE](NOTICE). Hosted leaderboards & private held-out evaluations: [relay.tbench.in](https://relay.tbench.in).
