# Semantic Intent Coordination & Post-Edit AST Scope Guard (`relaybench intent`)

`relaybench intent` is a clean-room Apache 2.0-NC coordination protocol (pure Python 3.11+ stdlib, zero external dependencies) designed for multi-agent coding relays, parallel `git worktree` swarms, and cross-machine CI runners.

## 1. Why Pre-Edit Intents + Post-Edit AST Verification?

Textual `git merge` detects line overlaps only *after* agents have burned tokens writing incompatible implementations. Pre-edit intent ledgers flag semantic symbol collisions (`destructive_vs_additive`, `concurrent_destructive`, `concurrent_modify`, `handoff_section_collision`) *before* edits happen.

Pre-edit plan declarations are advisory by design: if an agent widens scope and modifies an undeclared symbol, a plan-only check cannot see it. `relaybench intent verify-scope` closes that gap deterministically at handoff or merge time by diffing Python AST symbol hashes against the agent's declared `IntentPlan`.

## 2. Single-Machine & Multi-Machine Storage

- **Local (single machine):** WAL-mode SQLite ledger at `.git/relay-intent.db` (or `--store <path>`). Zero network access, zero account required.
- **Cross-machine / CI:** `relaybench intent sync --export bundle.json` emits a SHA-256 content-addressed typed JSON bundle (`relaybench.intent.v1`) containing **only** plan metadata, file paths, symbol names, and op verbs (`source_code_included: false`). Remote runners merge bundles idempotently via `--import`.

## 3. CLI Reference

```bash
# Declare intended edits before starting a shift or worktree worker
relaybench intent declare \
  --agent astra-s1 --stage 01-core --machine laptop \
  --target src/payment.py::PaymentService=replace \
  --summary "Replace legacy PaymentService interface"

# Check for semantic collisions across active agents
relaybench intent check --fail-on critical --json

# Close the undeclared-edit blind spot after editing (before handoff/merge)
relaybench intent verify-scope --agent astra-s1 --root . --base-ref HEAD --json

# Sync typed coordination metadata across machines or CI (zero source code)
relaybench intent sync --export intent_bundle.json
relaybench intent sync --import intent_bundle.json

# Inspect or clean up active plans
relaybench intent list
relaybench intent clear --agent astra-s1
```

## 4. Integration with `relay-0.2` 5-Stage Cross-Model Relays

Every `relay-0.2` benchmark suite enforces:
- **5 sequential stages with full context wipes:** `gpt-6.3-astra (max) -> gpt-6.2-sol (max) -> Gemini Neon (XHigh) -> Gemini Carbon (High) -> Gemini Hydrogen (XHigh)` (`3600s` budget per stage).
- **Ephemeral stage-boundary inputs:** stage-specific calibration contracts are deleted once downstream shifts begin, forcing cryptographic retention through `/workspace/HANDOFF.md`.
- **Load-bearing `HANDOFF.md` proof:** deleting `HANDOFF.md` (`neg-handoff-ablated`) deterministically drops verifier reward to `0`.
- **Independent alternative solution check:** `crucible/valid/alt-solution` must pass `reward = 1` with token Jaccard similarity `< 0.35` against the reference oracle.
