---
name: claude-review-loop
description: Run a progress-driven, fail-closed Claude Code review gate over the current git worktree with a configurable Claude model, working in a sandboxed throwaway copy of the repository. The default reviewer for every implementer, Claude included (owner 2026-12-28). Use for fresh-context reviews before commit, including requests for Opus, Fable, Sonnet, or an explicitly selected Claude model; drive fix and re-review rounds under cross-agent-review-cycle only until returns diminish (no park, no owner question about rounds).
---

# Claude Review Loop

The harness hands the current worktree delta to a Claude Code model as a
fresh-context reviewer and returns a structured verdict. It owns Claude's whole
lifecycle (spawn, observe, kill and reap), so you never poll a process or guess
whether it is stuck. Default reviewer: `claude-opus-5-6` (Opus 5.6) at `high`;
another model with `--model` or the calling workflow's `REVIEWER_MODEL`.

This skill also holds the **shared mechanics** of all three review harnesses
(repository copy, bundle and redaction, baselines, slice ledger, slot pool,
receipts): `codex-review-loop` and `pi-review-loop` use this implementation and
describe only their differences. Details and edge cases: [reference.md](reference.md).

Invoke as `python3 <skill>/bin/claude-review-loop`, even with a system Python
3.9: the launcher re-execs the newest working `python3.1x` on PATH (3.19 down
to 3.10) or exits with a one-line prerequisite error. The unit suites need
Python 3.11+ (`python3.14 -m unittest discover -s tests` from the skill directory).

## The loop around the harness

`cross-agent-review-cycle` owns the loop: review only until returns diminish,
when another round is due, what clean means, a confirmed exit `4`, raising
effort and simplifying from round 4, scope containment, disputed findings and
the commit gate. Do not restate it or replace it with a rule of your own. In
short: plan for at most two rounds. A third requires an accepted behaviour issue
from round 2 or a repair that introduces behaviour needing review. Never park
a slice or ask the owner about rounds.

Tests: your own checks between rounds and before the merge are the static
checks and the affected tests (agent-stuff `coordination/rules/common.md`,
"Test budget"; a whole suite only when the brief names it or the effect cannot
be narrowed); a suite run is no part of a round. The reviewer's instruction: the reviewer reads and runs no tests, linters, builds or installs (the review sandbox refused most such runs), at most a stdlib-only reproduction under `timeout -k 10 110`, with paths relative to its copy (shared `REVIEWER_GUIDANCE`, since 2026-12-15); when only a run could settle a question it says so in the finding. Testing the change stays the
caller's job.

## Run one review

1. Put the change in the working tree (staged, unstaged, untracked). An empty
   change is refused rather than reported clean. You do not paste code.
2. In Claude Code, start Bash with `run_in_background` and a timeout of at
   least 3600000 ms. The foreground limit is ten minutes. Wait for the
   completion notification without polling. From a terminal, run the harness
   in the foreground. Independent reviews may run concurrently with separate
   run directories.

   ```bash
   slice_id="${SLICE_ID:-$(basename "$(dirname "$PWD")")-$(basename "$PWD")-$(git rev-parse --short HEAD 2>/dev/null || echo no-head)}"  # stable per slice
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/claude-review" \
     --slice-id "$slice_id" --record-baseline
   ```

   Optional: `--context-file <path>`, `--model <model>` (default Opus 5.6),
   and on a re-review `--baseline-ref "$baseline_commit"` (below).

   - `--run-dir` must be new or empty (enforced with an atomic claim marker);
     use a fresh one for every attempt, including retries after exits `1`-`3`,
     and never mistake a stale `result.json` there for the current attempt.
   - `--context-file <path>` (repeatable) carries your intent, scope,
     requirements, non-goals, spec paths, verification summaries and prior
     findings restated as verification goals. It lands, redacted, in the
     bundle's trusted `Review context:` section before the `Repository-derived
     evidence` boundary, so write it yourself: no raw diffs, repository output
     or verbatim reviewer output, and no severity/tool/format directives (the
     harness owns those). An unreadable, non-regular, oversized, binary,
     non-UTF-8 or secret-named context file fails the run (exit `2`). For a
     delta round, state the unchanged invariants and guards around the repair
     there: a reviewer shown only a delta infers bypasses that the code above
     it prevents.
   - The model id is passed through and recorded in every result; keep the
     default unless the user or workflow asks for another reviewer.
3. Re-review: pass the previous round's `baseline_commit` as
   `--baseline-ref "$baseline_commit"` with `--record-baseline` again. The
   bundle then holds only the repair delta and the prompt says it is a
   re-review. Round 1 stays a whole-slice review. Without this every round
   re-sends the whole slice and the reviewer keeps finding unrelated concerns
   in code it already passed. `--baseline-ref` cannot be combined with
   `--staged-only`.
4. `--slice-id <id>` (a stable name, the same every round; key it on the
   slice's starting commit, e.g. `<worktree>-<short HEAD>`, not on the branch,
   or the next slice on that branch inherits the old rounds and can hit exit
   `4` in its first round; name it with `SLICE_ID` when a slice spans commits) appends one
   summary-safe line per completed round to
   `~/.cache/review-loop/ledger/<slice>.jsonl` (`--ledger-dir`), shared by all
   three harnesses, and reports `LOOP: <status> - <reason>` and
   `convergence` in `result.json`. It exists because convergence is a question
   about all rounds, which a fresh or compacted session no longer holds.

## Exit codes

- `0` CLEAN, or `SUGGESTIONS_ONLY` (the reviewer answered ISSUES with only
  Suggestions; `structured_output.verdict` stays `ISSUES`, it is never
  relabeled `CLEAN`). `(scoped)` means files were skipped, truncated or
  redacted: clean within that scope; read `skipped_files`, `truncations` and
  `redactions` in `result.json` (the bundle may have dropped a large skip
  manifest) and decide whether they matter. `scoped_pass` is true for either
  passing state, `scoped_clean` only for CLEAN. Record Suggestion
  dispositions. A Suggestion-only round opens no further round.
- `1` ISSUES: at least one Critical or Warning (`[Severity] path: message`).
  Adjudicate and fix. Follow `cross-agent-review-cycle`,
  **Review Until Diminishing Returns**, for another round.
- `2` failed review (`INVALID`, `CRASHED`, `STALLED`, `STALLED_RETRY`,
  `PROVIDER_ERROR`); never a pass. Read `error`, `stderr.log`, `events.jsonl`.
  Usual causes: a transient provider stall, an unresolved merge (`diff --cc`),
  residual ANSI diff data, a `git diff` without `--default-prefix`, or a
  change (or Diffstat plus context) larger than `--max-bundle-bytes`: review
  smaller slices or raise the limit. A `PROVIDER_ERROR`
  `error` starts with the provider status and message (e.g. `401: Failed to
  authenticate: OAuth token revoked`: log in again in that environment). Fix
  the cause and rerun with a fresh run directory.
- `3` every review slot is busy; no result. Read the held slots' `meta.json`
  under `--lock-dir` (a holder with a low `--max-concurrent` caps the pool),
  report the contention and its holder, retry later with a fresh run
  directory; no sleep-and-retry wrapper.
- `4` the review completed and the slice ledger says the loop is not
  converging (a required finding survived two repairs, or the Critical/Warning
  count has not fallen across two consecutive rounds); `--slice-id` runs
  only. Read `convergence.reason` and treat the findings like `1`; whether it
  is confirmed and what follows is `cross-agent-review-cycle`'s. It never
  means the findings are resolved.

A clean harness result is exit `0`, the review direct, the `(scoped)` gaps
judged irrelevant and, for `SUGGESTIONS_ONLY`, the dispositions recorded.
Exits `1`/`4` pass the commit gate only through the driver's adjudication
(`cross-agent-review-cycle`); exits `2`/`3` never pass. Failed rounds are not
recorded in the ledger.

## Claude-specific boundary

The harness runs `claude -p` with the prompt on stdin (never as an argument, so
context stays out of argv), `--safe-mode`, no setting sources, a strict empty
MCP configuration, `--permission-mode dontAsk`, `--no-session-persistence`,
`--json-schema` structured output and only `Read`, `Grep`, `Glob`, `Bash`,
`Edit`, `Write` (plus Claude Code's internal `StructuredOutput` event), in the
throwaway repository copy. Bash runs in Claude Code's OS sandbox
(`failIfUnavailable`, no unsandboxed retry) with its own temporary root
`/private/tmp/crl-XXXXXXXX`; the home directory, `/private/var/folders` and
`/private/tmp` (including other Claude sessions' `/private/tmp/claude-<uid>`)
are unreadable; writes go only to `<run-dir>/workspace` and that root; the
network is open, so anything the reviewer reads could leave the machine (the
copy is the user's code, deliberately; the bundle stays redacted). File-tool
calls are allowed only under `<run-dir>/workspace`.

- Delegation (`Agent`/`Task`, subagents, fanout), skills, web, notebook,
  background-monitor and MCP tools are forbidden; any forbidden tool use turns
  the result `INVALID`. Separate harness invocations may run concurrently.
- A file-tool call outside the workspace that Claude answers with exactly its
  `dontAsk` denial is recorded in `denied_tool_uses` (`denied:` line) and the
  review continues; any other answer, or a verdict before the answer, makes
  the result `INVALID`. Bash returns to the copy's root after every command
  (`CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR=1`), so relative paths mean the
  same to Claude and to this check, also after a `cd`.
- Bash errors land in `bash_failures` (`kind` `sandbox`, `permission` or
  `failed`). A sandbox refusal sets `bash_unavailable` and prints `BASH
  UNAVAILABLE:`: the verdict then rests on reading the source, so do not
  report reviewer tests as run and check in `tool_uses` that it read the
  touched code.
- Do not add `--max-budget-usd`, permission bypasses or other launch flags;
  the harness owns limits and safety settings.

Accounts: the reviewer inherits the caller's environment and Claude login. In
an agent-run worker on a host with the long-lived token file, `claude` on PATH
is the runner's token shim (`<run dir>/shim/claude`), which loads the worker's
own token for every call: the review runs on the worker's account and the
switch below does not apply. Switch accounts only from a session without that
shim. There, to
review on another account (by default the second account `~/.claude-katharina`
as long as the Lage, `tools/lage`, allows it), set `CLAUDE_CONFIG_DIR=<dir>` (kept
under the home directory, so the sandbox's home read-deny covers it) and clear
`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` with
`env -u`, because each replaces that directory's login. A directory without a
valid login ends as exit `2` (`PROVIDER_ERROR`, "Not logged in"), never as a
review on another account. `result.json` does not record the account; name it
in the cycle summary.

## Timing and retries

- `--stall-timeout` 300 s (keep it: Claude can stay silent for minutes before a
  valid review; shorter values produce false `STALLED`), `--review-deadline`
  1500 s, `--retry-grace` 30 s.
- `STALLED` with only startup events in `events.jsonl`: rerun with the
  default or a longer stall timeout and a fresh run directory. Like every
  provider failure or stall this follows `cross-agent-review-cycle`,
  "Provider and stall failures": one second attempt, then the driver uses the
  fallback reviewer (GPT-6.3 Astra high through `codex-review-loop`), recorded;
  the harness itself never substitutes.
- Ctrl-C, SIGTERM and SIGHUP kill and reap the reviewer's process group, write
  a `CRASHED` result and exit `2`; check the result before retrying.

## Flags

`--model` (default `claude-opus-5-6`), `--effort` (default `medium` for Opus
5.5, `high` for every other model including the `opus` alias, `xhigh` only for
the Opus 4.x generation; asking for a stronger model never silently raises
effort), `--review-deadline`, `--stall-timeout`, `--retry-grace`,
`--staged-only`, `--slice-id`, `--ledger-dir`, `--record-baseline`,
`--baseline-ref`, `--context-file` (repeatable; `[1]`, `[2]` … in bundle
headings and redaction entries are their one-based positions),
`--max-context-file-size` (256 KB), `--max-bundle-bytes` (2 MB),
`--max-file-size` (256 KB; larger untracked files are skipped),
`--max-diff-bytes-per-file` (256 KB; a longer diff is truncated), `--lock-dir`,
`--max-concurrent` (10, or `CLAUDE_REVIEW_MAX_CONCURRENT`),
`--slot-selection-timeout` (5 s, 0-60; `0` means immediate contention).

## Artifacts (in `--run-dir`)

`.claude-review-loop.claim/`, `result.json` (`state`, `items`, `model`,
`effort`, `cost`, `started_at`, `ended_at`, `duration_s`,
`structured_output`, `tool_uses`, `forbidden_tool_uses`, `denied_tool_uses`,
`bash_failures`, `skipped_files`, `truncations`, `redactions`, `baseline_ref`,
`baseline_commit`, `slice_id`, `round`, `convergence`, `error`, `review_copy`
(`head`, `tree`, `excluded`, `notes`, `removed`), `scoped_clean`,
`scoped_pass`, `bash_unavailable`), `events.jsonl`, `stdout.raw.log`,
`stderr.log`, `review-prompt.txt`, `review-bundle.md` (the redacted starting
point). The copy itself is deleted after the run.

## Verification

Run the subscription-backed isolation canary when changing Claude flags,
sandbox or permission settings, or the copy builder (the normal suite skips it):

```bash
cd ~/projects/agent-stuff/codex/skills/claude-review-loop
CLAUDE_REVIEW_RUN_CLAUDE_CANARY=1 CLAUDE_REVIEW_CANARY_MODEL=haiku \
  python3 -m unittest \
  tests.test_cli.TestClaudeCmd.test_installed_claude_confines_the_reviewer_to_its_copy -v
```

What it requires inside and outside the copy, and the versions it last
passed on, are in [reference.md](reference.md).
