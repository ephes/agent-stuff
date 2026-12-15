# session-metrics changelog

## Unreleased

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
