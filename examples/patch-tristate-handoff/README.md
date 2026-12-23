# Still Pip? A two-stage PATCH handoff

A user moves from Lima to Oslo. The city changes and the nickname
disappears. Both original checks pass because each looks at only the
field being edited.

The first stage infers the edit contract and records a decision table in
`HANDOFF.md`. The second stage fixes the JSON encoder. The server overlays
every received field, so omitting a key keeps its value, sending `null`
clears it, and sending `""` replaces it with an empty string.

Run from the checkout after [installing RelayBench](../../CONTRIBUTING.md).

```sh
relaybench verify --suite ./examples/patch-tristate-handoff
python -m pytest tests/test_patch_tristate_handoff.py
```

| Client | Correct saved profiles | What breaks |
| --- | ---: | --- |
| Starter using `dict.get` | 1/6 | An omitted field becomes null |
| Drop nulls | 5/6 | Explicit clear |
| Drop falsy values | 4/6 | Explicit clear and empty string |
| Select present editable keys | 6/6 | — |
| Iterate over submitted items and filter by field | 6/6 | — |

The six edits are diagnostics within one full-chain test. That test also
checks the protected server and the read-only ID from the handoff example.
RelayBench scores three tests, one each for the decision table, the wire payload
and the complete saved profiles. The untouched workspace scores 0/3.
Each invalid control passes only the handoff test. Both valid solutions
pass all three. Skipping the encoder leaves only the handoff test passing.

This is a local example. It leaves the packaged reference suites unchanged.
