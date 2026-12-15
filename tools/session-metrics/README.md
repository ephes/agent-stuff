# session-metrics

Weekly key figures of the agent sessions on one host, computed the same way every week, so a
review of "what does not work in the agent sessions" takes minutes and shows whether a change
helped (ops-meta `reviews/session-patterns-20261215.md`, proposal 10; owner 2026-12-15: all data
needed to say "this we can improve" lies in one place next to the session transcripts).

```bash
tools/session-metrics/bin/session-metrics                 # last 7 days as JSON on stdout
tools/session-metrics/bin/session-metrics --days 14 --out-dir ~/.local/state/session-metrics
```

Read-only, stdlib only (Python 3.9 or newer). Sources, each optional (a missing one gives an empty
section):

| Section | Source | Figures |
|---|---|---|
| `reviews` | `~/.cache/review-loop/ledger/*.jsonl` (one file per slice, one line per round) | per reviewer model of a slice's first round (every figure about the slices that model opened, with all their rounds; `rounds_by_another_model` says how many of those another model reviewed): slices whose first round lies in the window, rounds, rounds per slice, Critical+Warning per round index (1 to 5, 6+), share of first rounds without Critical or Warning, share of rounds after the third, slices whose last round still had a Critical or Warning, share of round-4+ findings on files flagged before, `finding_verdicts` (accepted and rejected findings, the last `"kind": "verdicts"` line in the file per finding; such lines are not rounds), `round_gate`: the same window split at `ROUND_GATE_SINCE` (when the round gate of `codex-review-loop` and `pi-review-loop` went live, 2026-12-15 15:48 UTC) by a slice's first round, per side slices, rounds, rounds per slice, slices with a fourth round, and rounds beyond the third by their `continue_after` reason (`continue_after_procedural` for `rebase delta`/`red gate repair`/`pre-action check`, `continue_after_other` for any other stated reason, which the gate checks against the ledger only since its reason check of 2026-12-15, `rounds_beyond_third_without_reason`) |
| `agent_run` | `~/.local/state/agent-run/<run>/<attempt>/` (`attempt.json`, `result.json`, `brief.md`, `logs/problems.jsonl`) | attempts started in the window by pool, end states, median minutes per provider, harness problems by class (first matching pattern, the classes of the report) and runs with any, briefs: count, median length of the coordinator's part, `brief-kind` headers (`invalid` for an unknown value or two different headers, as agent-run refuses them), hand-copied `Arbeitsweise:` blocks, stale review rules ("bis sauber", "until clean", "nach zwei Runden parken"; negated mentions do not count) |
| `heavy_slot` | `~/.cache/heavy-slot/log/*.jsonl` | admissions, give-ups, admissions older than two hours without an end line, median wait, waits over five minutes, slot hours, commands one run started three times or more |

Only the coordinator's part of a brief is judged: the text agent-run appends (runner note,
closings, working rules, Codex rules) quotes old rules on purpose. The output holds counts and
ratios only: no brief, report or command text, no paths. Files over 8 MB, unreadable files, symlinked run or attempt folders and files that resolve outside
their source are skipped and counted under `skipped_files`.

With `--out-dir` it writes `<day>.json` and `latest.json` (mode 600, atomic). The chezmoi
LaunchAgent `de.wersdoerfer.session-metrics` runs it every Monday at 07:15 on studio and atlas
into `~/.local/state/session-metrics`, and Daybook Sessions ships that folder with the other
telemetry to `s3://agent-sessions` (ops-control `docs/DAYBOOK_SESSIONS.md`).

Tests: `cd tools/session-metrics && python3 -m unittest discover -s tests -t .`
