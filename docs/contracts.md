# Handoff Contract Predicates

`relaybench contract check` proves that a sender's `ensures` clause implies a recipient's `requires` clause. `relaybench contract verify` then checks both clauses against a run report. The `stdlib` and `z3` engines accept the same predicates and return the same verdicts.

## Predicates

| Form | Example |
|---|---|
| Boolean fact | `tests_passed` |
| Integer fact and constant | `handoff_bytes <= 16384` |
| Two integer facts | `stage_index > prev_stage_index` |
| Two integer facts with an offset | `score_bps >= prev_score_bps - 250` |
| Difference of two integer facts | `elapsed_sec - max_elapsed_sec <= 0` |

Operators are `==`, `>=`, `<=`, `>` and `<`. Join predicates with `and`.

## Budget, ordering and regression facts

These fields are only required in the run report when the contract references the fact.

| Fact | Source in the run report |
|---|---|
| `elapsed_sec` | Stage `duration_ms` rounded up to whole seconds; without it, stage `duration_sec` rounded up |
| `max_elapsed_sec` | `execution.stage_timeout_sec`, rounded down |
| `handoff_bytes` | Stage `handoff_bytes` |
| `cost_millicents` | Stage `cost_millicents` (1/100000 USD); without it, stage `cost_usd` rounded up. Rejected unless `accounting_complete` is true |
| `total_tokens` | Stage `total_tokens`; rejected unless `accounting_complete` is true |
| `score_bps` | Stage `score` in basis points (`0` to `10000`), rounded down |
| `stage_index` | Zero-based position in `legs`, or `stage_index` when the report supplies it |
| `prev_stage_index`, `prev_passed_tests`, `prev_total_tests`, `prev_handoff_doc_score`, `prev_score_bps` | The same values from the stage directly before the selected one |

A contract that references a `prev_*` fact cannot be verified against the first stage.

## Rounding at a cap

`relaybench eval` rounds `cost_usd` to 6 decimals and `duration_sec` to 3 decimals, to nearest, so those two fields can sit below the real measurement. It also writes two whole-number fields that are rounded up from the exact measurement, and the contract facts read these first.

| Stage field | Meaning | Boundary |
|---|---|---|
| `duration_ms` | Stage wall time in milliseconds, rounded up | `300.0004` s is stored as `300001`, so `elapsed_sec` is `301` and `elapsed_sec <= 300` fails. Exactly `300` s is stored as `300000` and passes |
| `cost_millicents` | Stage cost in 1/100000 USD, with each billed attempt rounded up | `$0.0100004` is stored as `1001`, so `cost_millicents <= 1000` fails. Exactly `$0.01` is stored as `1000` and passes |

A stage that was retried sums the rounded-up cost of every billed attempt, so its `cost_millicents` can exceed the exact total by less than one unit per attempt. It is never lower.

A report without these fields falls back to `duration_sec` and `cost_usd`. A fallback value that is a whole number of seconds or of 1/100000 USD, zero included, is rejected as insufficient evidence, because rounding to nearest may have removed a fraction above the cap. Any other fallback value is rounded up. Run the evaluation again to get a report that carries the whole-number fields.

## Token and cost accounting

`total_tokens` and `cost_millicents` are rejected unless the stage reports `accounting_complete: true`. A stage that needed retries is complete only when the final completion and every earlier attempt that returned usage data reported both prompt and completion counts, and its `total_tokens` is the sum over all of those attempts. If any of them left out its total, the stage `total_tokens` is `null`. A retried attempt that returned no usage data at all, such as a bare HTTP 429, is treated as unbilled. The `openai-compat`, `cli` and budget-halted stages always report `accounting_complete: false`, so their token and cost caps cannot be verified.

See [`examples/budget-regression.relay`](../examples/budget-regression.relay) for a complete contract.
