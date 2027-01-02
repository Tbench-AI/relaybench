# RelayBench Task Format (`relay-0.1` / `relay-0.2`)

A RelayBench suite is a self-contained directory containing:

```text
<suite-slug>/
├── task.toml
├── environment/workspace/      # Initial starter code + protected config files
├── stages/
│   ├── 01-<name>/
│   │   ├── instruction.md      # Clean-context prompt for Shift 1
│   │   ├── solution/solve.py   # Reference oracle for Shift 1
│   │   └── tests/test_stage_01.py
│   ├── 02-<name>/
│   │   ├── instruction.md      # Requirement change / pivot for Shift 2
│   │   ├── inject/             # New files injected right before Shift 2 starts
│   │   ├── solution/solve.py
│   │   └── tests/test_stage_02.py
│   └── 03-<name>/
│       ├── instruction.md      # Incident / regression closer for Shift 3
│       ├── inject/
│       ├── solution/solve.py
│       └── tests/test_stage_03.py
├── tests/test_full_chain.py    # Cross-stage invariant & protected-config verifier
└── crucible/
    ├── valid/<case>/solve.py   # Independent full-chain solution (must score 1.0)
    └── invalid/<case>/solve.py # Saboteur regression control (must score < 1.0)
```

A stage becomes a parallel fan-out under `relaybench eval --topology swarm_worktree` when it sets `parallel_workers` to 2 or more (up to 32), or `kind = "swarm-fanout"`:

```toml
[[relay.stages]]
id = "02-parallel-workers"
kind = "swarm-fanout"
parallel_workers = 2
```

With the default `sequential` topology the same stage runs once in the shared workspace. Workers start from a git commit, so empty directories are not copied to them.

## `relay-0.2` Long-Horizon Profiles & Ephemeral Cleanup

A `relay-0.2` `task.toml` can declare named timeout profiles (`standard` and `long_horizon`) and per-stage `ephemeral_cleanup` paths that are deleted before the next shift begins so `HANDOFF.md` remains strictly load-bearing:

```toml
[relay]
schema_version = "relay-0.2"

[relay.profiles.standard]
chain_timeout_sec = 18000
stage_timeout_sec = 3600
handoff_grace_sec = 0
allow_stage_recovery = false

[relay.profiles.long_horizon]
chain_timeout_sec = 57600
stage_timeout_min_sec = 3600
stage_timeout_max_sec = 14400
handoff_grace_sec = 300
allow_stage_recovery = true

[[relay.stages]]
id = "02-downstream-shift"
ephemeral_cleanup = ["ephemeral_s1"]
inject_dir = "stages/02-downstream-shift/inject"
```

Run with heterogeneous per-stage models and quota-safe checkpoint/resume:

```bash
relaybench eval --suite ./my-relay-suite --driver codex --profile long_horizon \
  --stage-models "1=gpt-6.3-astra,2=gpt-6.2-sol,3=gemini-neon" \
  --checkpoint-dir ./ckpts --sandbox docker --out run.json
```

Generate a passing starter suite in one command:

```bash
relaybench new-task my-relay-suite --stages 3
relaybench verify --suite ./my-relay-suite
# Enforce strict Crucible oracle-independence (token Jaccard <= 0.35):
relaybench verify --suite ./my-relay-suite --max-crucible-jaccard 0.35
```

For long-horizon multi-leg evaluations with fresh context resets (`3600s` per shift) and clean-room JSONL transcript auditing:

```bash
relaybench eval --suite ./my-relay-suite --driver cli --cli-template "..." --stage-timeout 3600 --sandbox docker --out run.json
relaybench audit agent_transcript.jsonl --container my-eval-container --protected-glob config/suite_spec.json
```

`--cli-template` is split into arguments first, and `{model}`, `{workspace}` and `{instruction}` are then filled in inside each argument. A substituted path is always one argument, even when it has spaces or backslashes, so the placeholders need no quotes. Quote any path you type into the template yourself, with POSIX shell quoting on Linux and macOS and with double quotes on Windows:

```bash
relaybench eval --suite ./my-relay-suite --driver cli --cli-template "'/opt/my tools/agent' --model {model} --cwd {workspace} {instruction}"
```

```bat
relaybench eval --suite .\my-relay-suite --driver cli --cli-template "\"C:\Program Files\Agent\agent.exe\" --model {model} --cwd {workspace} {instruction}"
```

Write `{{` and `}}` for literal braces. An unknown placeholder or an unclosed quote stops the run before any trial starts.
