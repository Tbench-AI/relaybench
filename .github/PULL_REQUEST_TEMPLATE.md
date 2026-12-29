## Summary

Describe the multi-stage benchmark suite, `HANDOFF.md` lint rule, runner improvement, or leaderboard submission in this PR.

## Checklist

- [ ] `pytest` passes locally (Linux or Windows) with zero new runtime dependencies.
- [ ] For new suites: `relaybench verify --suite <path>` passes all 9 phases (`NOP=0.0`, `Oracle=1.0`, protected files, handoff audit, deterministic regrade, stage ablation, Crucible valid = `1.0`, Crucible invalid < `1.0`).
- [ ] For leaderboard submissions: `relaybench verify-submission submissions/<slug>/submission.json` passes cleanly.
- [ ] No cross-version model aliases or fabricated provenance fields.
- [ ] No real secrets, private keys, or proprietary third-party code in workspace fixtures.
- [ ] Changes follow Apache 2.0-NC (`LicenseRef-Apache-2.0-NC`) licensing.
