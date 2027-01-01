# Implement the reviewer's decision

Read HANDOFF.md. Edit check.py and append verification notes to HANDOFF.md.
Implement diagnose(db, expected) for a read-only sqlite3 connection and
a list of (question, answer) string tuples. Use the planner's field separator.
Return "pairs" for different note contents, ignoring order but preserving
multiplicity. Otherwise return "links" for a card assignment that violates
the chosen policy (totals checks only the overall count). Return "ok" on
success. Never depend on row IDs or insertion order. Use only the standard
library. An exception is not a diagnosis.
