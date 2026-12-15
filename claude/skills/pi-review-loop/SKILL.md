---
name: pi-review-loop
description: "Use when you want a fresh-context code-review gate before committing — runs Pi only with the approved OpenAI Codex GPT-6.2 Sol model (`gpt-6.2-sol`) at medium (or, on request, high) reasoning over the current git diff in a bounded, observable loop. Never falls back to Claude/Anthropic, local models, OpenRouter, or another provider. Drives review → fix → re-review under cross-agent-review-cycle only until returns diminish (no park, no owner question about rounds). Triggers: \"have pi review this\", \"pi review before commit\", \"run the pi review loop\"."
---

# Pi Review Loop

The harness hands the current diff to Pi as a fresh-context reviewer and
returns a structured verdict. It owns Pi's whole lifecycle (spawn, observe,
kill and reap), so a hung or blocked Pi is detected and killed and you always
get a structured result. It uses the shared implementation of
`claude-review-loop` for the repository copy, the redacted bundle, baselines
(`--record-baseline`, `--baseline-ref`), the slice ledger (`--slice-id`), the
slot pool and receipts; read `codex/skills/claude-review-loop/SKILL.md` and
`reference.md` for those. A Pi-only deployment must install that sibling skill
at the same relative path; without it the harness fails loudly rather than
build an unredacted bundle. This skill covers what differs.

Invoke as `python3 <skill>/bin/pi-review-loop`, even with a system Python 3.9
(the launcher re-execs the newest working `python3.1x`, 3.19 down to 3.10, or
exits with a one-line prerequisite error). Unit suites need Python 3.11+.

## When to use

When the user asks for a Pi review. The default for a different family is
`codex-review-loop` (Claude implementers) or `claude-review-loop` (Codex and Pi
implementers); record a same-family Pi review as such. You implement and fix;
Pi reviews with fresh context.

`cross-agent-review-cycle` owns the loop (review only until returns diminish,
when another round is due, clean definition, confirmed exit `4`, effort and
simplification from round 4, scope containment, disputed findings, commit
gate); never park a slice or ask the owner about
rounds. Your own checks follow agent-stuff `coordination/rules/common.md`,
"Test budget". Pi's instruction: the reviewer reads and runs no tests, linters, builds or installs (the review sandbox refused most such runs), at most a stdlib-only reproduction under `timeout -k 10 110`, with paths relative to its copy (shared `REVIEWER_GUIDANCE`, since 2026-12-15); when only a run could settle a question it says so in the finding. Testing the change stays the caller's job.

## Run one review

Claude Code: start the command with the Bash tool's `run_in_background` and a
`timeout` of at least 3600000 ms (one hour), then wait for its completion
notification; do not poll it with `sleep` and do not end the turn while it
runs. A foreground call ends at the tool's 10-minute limit, which cuts off a
review that waits for a slot or reviews a large slice (owner 2026-12-15,
ops-meta `reviews/session-patterns-20261215.md`: 507 of 1 752 review calls ran
with no timeout or one of at most 10 minutes). The harness itself supervises
the reviewer (own process group, stall and deadline limits); never run it
under tmux or a polling loop.

```bash
slice_id="${SLICE_ID:-$(basename "$(dirname "$PWD")")-$(basename "$PWD")-$(git rev-parse --short HEAD 2>/dev/null || echo no-head)}"  # stable per slice
python3 ~/projects/agent-stuff/claude/skills/pi-review-loop/bin/pi-review-loop \
  --repo "$PWD" --run-dir "$(mktemp -d)/pi-review" \
  --slice-id "$slice_id" --record-baseline
```

On a re-review add `--baseline-ref "$baseline_commit"` from the previous
round (below).

Pi takes no `--context-file`: nothing in a Pi bundle is caller-authored (the
harness passes `--no-context-files`), so there is no trusted region for
repository content to impersonate. An empty change is refused.

## Exit codes

- `0` CLEAN; `(scoped)` means files were skipped, truncated or redacted: clean
  within that scope, judge whether the gaps matter.
- `1` ISSUES (`[Severity] path: message`); adjudicate and fix; a fresh review
  only after a behaviour finding (`cross-agent-review-cycle`, **Review Until
  Diminishing Returns**). If every
  finding is a Suggestion the round is Suggestion-only (no separate
  `SUGGESTIONS_ONLY` state here): record dispositions; it is clean when no
  accepted Critical or Warning of the gate is still unverified.
- `2` failed review (`INVALID`, `CRASHED`, `STALLED`, `STALLED_RETRY`,
  `PROVIDER_ERROR`), never a pass. Read `error`, `stderr.log`, `events.jsonl`;
  usual causes are a transient provider stall or an oversized bundle. Classify
  by the actual cause (next section). A provider failure or a stall
  (`PROVIDER_ERROR` other than the quota guard, `STALLED`, `STALLED_RETRY`) is
  retried in a fresh run directory after 5, 15 and 45 minutes while the clock
  allows, then the documented fallback (`cross-agent-review-cycle`, "Provider
  and stall failures"); any other cause: fix it, retry once in a fresh run
  directory when the cause changed.
- `3` every slot is busy (default ten). Not a clean review, not "queued"
  unless you run a wait wrapper yourself; retry later with a fresh run
  directory, or inspect stale slot metadata and report the holder.
- `4` the review completed and the slice ledger says the loop is not
  converging (`--slice-id` runs only). Treat findings like `1`; whether it is
  confirmed and what follows is `cross-agent-review-cycle`'s; it never means
  the findings are resolved.

A clean harness result is exit `0` plus your judgement that `(scoped)` gaps do
not matter. Exits `1`/`4` pass the commit gate only through the driver's
adjudication; `2`/`3` never pass; nothing is relabeled `CLEAN`.

## Failures and what to do

- **Codex quota guard**: an `error` starting with `Codex quota guard: ` means
  the guard refused before Pi started (`PROVIDER_ERROR`: the openai-codex
  window is used up, and that subscription would spend paid credits instead of
  refusing; `INVALID`: a bad `CODEX_QUOTA_MAX_PERCENT`; see
  `tools/codex-quota-guard`). The harness never substitutes; the driver uses
  the alternative the brief or `multi-agent-coordination` (**Quota pacing**,
  rule 5) names (`claude-review-loop --model claude-opus-5-5 --effort high`),
  recorded, or reports the gate as blocked. `CODEX_QUOTA_ALLOW_CREDITS=1` is an
  owner decision only.
- **`pi unavailable`** is a wrapper diagnosis, not proof of missing
  credentials; read the underlying error.
- **`EPERM`/`EACCES` on `auth.json.lock` or `settings.json.lock`**: local state
  access is blocked before model or auth validation; authentication and model
  availability are untested. Do not call the account logged out or prescribe
  a login. Pi needs its normal state access (locks, possible credential
  refresh) even though the reviewer is confined to the copy.
- **Provider DNS or connection failure**: a network failure, not a code finding.
- **A completed model listing without the approved model**: model
  availability. Refresh the catalog with `pi update --models`; a Pi that lists
  only older Sol models leaves the gate blocked, never routed to them.
- **An actual authentication failure** is the only case for repairing the
  login (Pi's OpenAI Codex subscription login, `/login` → OpenAI Codex; a
  ChatGPT sign-in on the `openai` provider is a different provider).
- Fix in-scope invocation errors. When execution permissions are the barrier,
  escalate only where the tool policy permits; with approvals disabled, give
  the exact prepared command and the access it needs. Do not copy
  credentials to scratch storage, disable locks, repeat an unchanged denied
  call, or switch to a direct `pi -p`, sentinel polling or another provider.

## Model and environment

- `openai-codex/gpt-6.2-sol` only: `--model` accepts nothing else, and without
  it the harness requires that model in Pi's authenticated listing. Ids below
  GPT-6.2 (owner, 2026-11-18; any older Sol, Astra, Terra or Luna generation)
  are refused with "older than GPT-6.2" before Pi starts.
- Claude models (Opus, Sonnet, Fable, any Anthropic model) run only through
  Claude Code, and Claude reviews only through `claude-review-loop`, never
  through Pi. No OpenRouter or local model (Qwen, Ollama, LM Studio) for a
  mandatory gate. If the approved model or its authentication is unavailable,
  the gate fails closed with no model, provider or transport substitution.
- `--effort` sets Pi's thinking level: `medium` by default, `high` only when
  the user asked.
- Every Pi subprocess (model preflight and reviewer) runs with
  `PI_CODING_AGENT_DIR` pinned (default `~/.pi/agent`) and an inherited
  `CODEX_HOME` stripped; an ambient `PI_CODING_AGENT_DIR` is ignored.
  `PI_REVIEW_AGENT_DIR` deliberately selects another existing Pi profile.

## Boundary

Pi runs with its working directory in the copy, `TMPDIR` at
`<run-dir>/workspace/tmp`, only the built-in tools `read`, `bash`, `edit`,
`write`, `grep`, `find`, `ls` (`--tools`), and `--no-extensions`,
`--no-skills`, `--no-prompt-templates`, `--no-context-files`, `--no-approve`.

**Pi has no sandbox, and the harness adds none.** Its tools run with the
user's permissions: it could read the rest of the home (`~/.ssh`, `~/.pi`),
write anywhere the user can, reach the network, and in principle write into or
push from the source repository by path. What keeps it in the copy is the
instruction and the harness's event-stream checks:

- a tool outside the list voids the review (`INVALID`);
- a `bash` command that starts another agent CLI (`pi`, `claude`, `codex`,
  `opencode`, `gemini`, `aider`) in command position voids it as delegation
  (best effort on the command's words; a script that runs one is not caught).

Every tool call is in `tool_uses`. Do not point Pi at the real repository by
another route to get a review through. When the review must not reach the rest
of the machine, use `codex-review-loop`, whose boundary Codex's sandbox
enforces. Whatever Pi reads from the copy reaches the provider unredacted (the
copy is the user's code, deliberately); the bundle is redacted. The trust
boundary in the bundle is instruction-level, not enforcement; the verdict is
parsed only from the final assistant message, so a `REVIEW: CLEAN` line in a
diff is never a verdict.

## Round gate and verdicts

Same as `codex-review-loop` (its SKILL.md, "Round gate and verdicts"), with the
shared ledger code: with `--slice-id`, a round beyond the third of the slice
exits `5` before anything runs (`INVALID` result naming the refused `round`)
unless `--continue-after "#<n>: <one line>"` names a Critical accepted as
real in the previous round or a behaviour finding that survived a repair; the
harness checks the named finding against the ledger (a Critical, or a Warning
on a file an earlier round already flagged, not recorded as rejected) and
records the reason. The commit gate's re-reviews
run whatever the round: `--continue-after "rebase delta"` or `"red gate
repair"`; so does the check of a changed B-class plan, `"pre-action check"`. Otherwise, after exit `5` the loop ends (merge, report); never park,
never ask. Findings print numbered; record
verdicts with `--verdicts accepted:1,rejected:2` on the next round or
`pi-review-loop verdict --slice-id <id> accepted:1,rejected:2` after the last.

## Flags

`--model`, `--effort` (`medium`, `high`), `--review-deadline` (1500 s),
`--stall-timeout` (180 s), `--retry-grace` (30 s), `--staged-only`,
`--max-bundle-bytes` (2 MB), `--max-file-size` (256 KB),
`--max-diff-bytes-per-file` (256 KB), `--lock-dir`, `--max-concurrent` (10, or
`PI_REVIEW_MAX_CONCURRENT`; lower only when provider stalls make serialization
deliberate), `--record-baseline`, `--baseline-ref` (not with `--staged-only`),
`--slice-id`, `--ledger-dir` (shared ledger), `--continue-after`, `--verdicts`.

## Artifacts (in `--run-dir`)

`result.json` (verdict, items, state, model, error, scoped_clean,
skipped_files, truncations, redactions, baseline_ref, baseline_commit,
slice_id, round, convergence, tool_uses, forbidden_tool_uses, review_copy:
`head`, `tree`, `excluded`, `notes`, `removed`), `events.jsonl`,
`stdout.raw.log`, `stderr.log`, `review-bundle.md`. The copy is deleted after
the run. Why some rules here exist: `docs/archive/rule-history/pi-review-loop.md`.
