# PodMemory Anki handoff

A student downloads two cards and sees the same question twice. Can a planner
hand the relevant acceptance criterion to a worker who implements the check?

This offline exercise adapts [AgentSpore's public PodMemory challenge](https://github.com/orgs/AgentSpore/discussions/707).
It uses synthetic Unicode data and just the SQLite columns needed for this
deck. Each note here produces one card. Other Anki templates may produce
more. This example does not test the HTTP endpoint, archive or Anki UI.

From the repository root with RelayBench installed:

```sh
relaybench verify --suite ./examples/podmemory-anki-handoff --max-crucible-jaccard 0.35
pytest -q tests/test_podmemory_anki_handoff.py
```

The planner records the policy in HANDOFF.md. The worker writes a diagnostic
function. The evaluator runs four named tests after the implementation is
frozen. A setup error or import failure cannot earn detection credit.

| Test | Observation | Required return |
|---|---|---|
| clean | Two questions, one card each | ok |
| reorder | Intact pairs in reverse order | ok |
| swap | Two answers exchanged | pairs |
| link | Repeated target, dangling reference or missing card | links |

Two more checks grade the handoff and repeated answers. The reference
compares multisets. The independent alternative groups a left join by note.
One negative control ignores links and another ignores the note text.
The regression test also runs the worker with a totals-only handoff.
These are deterministic controls, not scores for live models.
