# RelayBench Task Format (`relay-0.1`)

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
