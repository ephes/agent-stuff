# session-metrics changelog

## Unreleased

- `pre-action check` counts as a procedural `--continue-after` reason, as in the round gate,
  and `late_findings_on_flagged_files` ignores line numbers after a path like it.

- `reviews.<model>.round_gate`: review rounds per slice of the slices opened since the round gate
  went live (`ROUND_GATE_SINCE`, 2026-12-15 15:48 UTC) beside those of the same window opened
  before it, slices with a fourth round, and their rounds beyond the third by reason
  (`rebase delta`/`red gate repair`, another stated reason, none). First run on studio (7 days): Sol 2.88 rounds per slice
  before (675 slices), 2.25 after (8 slices, first hours).
- Review ledger verdict lines (`"kind": "verdicts"`, written by `codex-review-loop` and
  `pi-review-loop` since their round gate) are not counted as rounds; `finding_verdicts` reports
  accepted and rejected findings per reviewer model, the verdict of the last line per finding.
- New: weekly key figures of review rounds, agent-run attempts, harness problems, brief working
  rules and heavy-slot admissions on one host, as JSON (ops-meta
  `reviews/session-patterns-20261215.md`, proposal 10).
  Review figures are grouped by the model of a slice's first round: every figure of a model is
  about the slices it opened, with all their rounds; `rounds_by_another_model` counts the rounds
  of those slices another model reviewed. Brief headers are judged as agent-run judges them, from
  the saved run when the runner refused the start before writing `brief.md`.
