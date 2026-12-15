---
name: codex-review-loop
description: "Use when a change needs a fresh-context review by GPT-6.2 Sol before committing — runs `gpt-6.2-sol` at high (or, on request, medium) reasoning through the Codex CLI as a supervised, fail-closed gate over the current git diff (a dedicated, explicitly requested security review may run OpenAI's Daybreak Blue program with `--cyber-access-program daybreak_blue`). Never falls back to another model, provider, or a self-review: a different model, a reroute, a capacity error, a crash, or a hang is a structured failure, never a verdict. Drives review → fix → re-review under cross-agent-review-cycle only until returns diminish (no park, no owner question about rounds). Triggers: \"have sol review this\", \"gpt-6.2-sol review\", \"codex review before commit\", \"run the codex review loop\"."
---

# Codex Review Loop

The harness hands the current diff to `gpt-6.2-sol` through the Codex CLI as a
fresh-context reviewer and returns a structured verdict. It owns Codex's whole
lifecycle (own process group, observe, kill and reap), so you never poll a tmux
pane or grep a log. It shares the repository copy, redacted bundle, baselines,
slice ledger, slot pool and receipts with `claude-review-loop`; those are
described there (`codex/skills/claude-review-loop/SKILL.md` and
`reference.md`). This skill covers what differs. Details of the sandbox, the
session audit and lifecycle: [reference.md](reference.md).

Invoke as `python3 <skill>/bin/codex-review-loop`, even with a system Python
3.9 (the launcher re-execs the newest working `python3.1x`, 3.19 down to 3.10,
or exits with a one-line prerequisite error). Unit suites need Python 3.11+.

## When to use

The default reviewer for a Claude-family implementer, and the only model this
harness runs. `pi-review-loop` runs the same model through Pi; use it only when
asked for Pi. The harness never substitutes Pi, Claude, another model or your
own verdict. When the gate is blocked, the driver uses the alternative the
brief or `multi-agent-coordination` (**Quota pacing**, rule 5) names, recorded
as a same-family exception; with none it reports the gate as blocked and
resumes when the reviewer is back (`cross-agent-review-cycle`).

## The loop around the harness

`cross-agent-review-cycle` owns the loop (review only until returns diminish,
when another round is due, the clean definition, confirmed exit `4`, effort and
simplification from round 4, scope containment, disputed findings, the commit
gate). Never park a slice and never
ask the owner about rounds. Your own checks follow agent-stuff
`coordination/rules/common.md`, "Test budget" (static checks and affected
tests; a whole suite only when the brief names it or the effect cannot be
narrowed). The reviewer's instruction: the reviewer reads and runs no tests, linters, builds or installs (the review sandbox refused most such runs), at most a stdlib-only reproduction under `timeout -k 10 110`, with paths relative to its copy (shared `REVIEWER_GUIDANCE`, since 2026-12-15); when only a run could settle a question it says so in the finding.
Testing the change stays the caller's job.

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
python3 ~/projects/agent-stuff/claude/skills/codex-review-loop/bin/codex-review-loop \
  --repo "$PWD" --run-dir "$(mktemp -d /tmp/codex-review.XXXXXX)/run" \
  --slice-id "$slice_id" --record-baseline
```

Keep the slice id of a review that has begun (`SLICE_ID`) for all its rounds,
also one opened under the earlier default without the parent directory's name:
a new id starts again at round 1 with an empty ledger.

On a re-review add `--baseline-ref "$baseline_commit"` from the previous
round (below).

- Keep the run directory under `/tmp` as shown: a plain macOS `mktemp -d`
  lands in the per-user temporary directory, which drops the PyPowSyBl
  carve-out (reference.md).
- `--context-file <path>` (repeatable): your intent, scope and verification
  evidence, copied redacted into the trusted `Review context:` section. Write
  it yourself; never paste repository text or earlier reviewer output. State
  the unchanged invariants around a repair: a reviewer shown only a delta
  infers bypasses the guard above it prevents.
- `--evidence-file <path>` (repeatable): a file from outside the repository the
  reviewer needs (e.g. the backend rule a client mirrors), copied redacted into
  the review root under `evidence/` and labelled untrusted. A secret-looking
  name, a non-regular, binary, non-UTF-8 or oversized
  (`--max-evidence-file-size`, 512 KB) file fails the run before Codex starts;
  evidence is strict UTF-8 without NUL (CRLF and Unicode kept, except recorded
  redactions), ordinal names prevent collisions, the destination `evidence/`
  must not exist, and a failed batch removes its copies without starting the
  reviewer.
- Re-review: `--baseline-ref "$baseline_commit"` from the previous round, with
  `--record-baseline` again; the bundle holds the repair delta and the prompt
  names the previous tree so `git diff <tree>` in the copy shows it.
- Cumulative review of a commit series: check out the tip with a clean tree and
  pass the commit before the series as `--baseline-ref` with `--cumulative`;
  the bundle is the whole series framed as one change. Raise
  `--max-bundle-bytes` if the Diffstat reports dropped sections, and read
  `truncations`.

## Exit codes

- `0` CLEAN. `(scoped)`: files were skipped, truncated or redacted; clean
  within that scope, judge whether the gaps matter.
- `1` ISSUES. Verify each finding at its source; another round follows only
  after a behaviour finding (`cross-agent-review-cycle`, **Review Until
  Diminishing Returns**). If every finding is a
  Suggestion, the round is Suggestion-only (no separate `SUGGESTIONS_ONLY`
  state here): record dispositions; it is clean when no accepted Critical or
  Warning of the gate is still unverified.
- `2` failed review (`INVALID`, `CRASHED`, `STALLED`, `PROVIDER_ERROR`), never a
  pass, refined by `failure_kind`:
  - `quota`: the Codex quota guard refused before Codex started (see below);
    the driver switches to `claude-review-loop --model claude-opus-5-5
    --effort high`, recorded as the same-family exception.
  - `cyber_policy`: the provider's cyber filter refused the review; a blocked
    review, not a verdict (see **Security reviews**).
  - `ledger`: the review ran but its round could not be recorded under
    `--slice-id`; the findings stay in `items`, but a round missing from the
    history cannot close a cycle.
  - `provider`, `stall`: retried in a fresh `--run-dir` after 5, 15 and 45
    minutes while the clock allows, then the documented fallback
    (`cross-agent-review-cycle`, "Provider and stall failures").
  - `approval_policy`: a turn ran under an approval policy other than
    `never`, so `codex exec` rejected the reviewer's commands ("approval
    request failed") and its verdict rests on nothing it read. A retry does
    not help; the gate is blocked until the harness matches the installed
    Codex (`codex --version`, reference.md).
  - `model_mismatch`, `model_unproven`, `forbidden_tool`, `provider`, `stall`,
    `deadline`, `crash`, `verdict`, `preflight`, `interrupted`: see
    reference.md.
  An invalid invocation (rejected `--model`, a model that does not match
  `--cyber-access-program`, `--cumulative` without a baseline) also writes an
  `INVALID` result into a new or empty run directory; a used one is never
  written to. Retry once with a fresh `--run-dir` (a `provider` or `stall`
  failure: the waited retries above); if it fails again the gate is blocked
  and the driver continues as above.
- `3` every slot is busy (default ten, its own per-user pool). Check the slot
  metadata under `--lock-dir` and report the contention and its holder rather
  than looping; retry later with a fresh run directory.
- `4` the review completed and the slice ledger says the loop is not
  converging. Treat the findings like `1`; whether it is confirmed and what
  follows is `cross-agent-review-cycle`'s. It never means the findings are
  resolved.

A clean harness result is exit `0` plus your judgement that `(scoped)` gaps do
not matter. Exits `1`/`4` pass the commit gate only through the driver's
adjudication; `2`/`3` never pass; nothing is relabeled `CLEAN`.

## Codex quota guard

With paid credits Codex does not refuse when the subscription window is used
up; it spends credits. Before preparing anything the harness asks
`tools/codex-quota-guard` for the account's windows: live from `codex
app-server` with the Codex home the review uses (`CODEX_REVIEW_HOME` or
`~/.codex`; no model call, at most 10 s), else from that home's session
records, the two sources of `work usage collect-codex`. It fails closed while a
window is at 100 % and has not reset (`PROVIDER_ERROR`, `failure_kind` `quota`,
exit `2`). No reading at all (a fresh machine) does not block. `CODEX_QUOTA_ALLOW_CREDITS=1` allows a
credit-funded run (owner decision only); `CODEX_QUOTA_MAX_PERCENT` lowers the
threshold.

## Model, effort and proof

- `gpt-6.2-sol` only; `--model` accepts nothing else except the Daybreak model
  (Daybreak: `gpt-6-sol`) of an explicit Daybreak `--cyber-access-program`. Effort `high` by default, `--effort
  medium` only when the user asked; nothing higher is offered (none is proven
  for `gpt-6.2-sol` in the session record), and effort escalation raises the
  implementer, not this reviewer.
- A verdict counts only when the process succeeded, the final message is
  exactly the `{"verdict", "findings"}` schema (CLEAN ⇔ no findings;
  Critical/Warning/Suggestion), Codex's own session record proves every turn
  ran the pinned model at the requested effort (and program) with no reroute
  and under approval policy `never`, and only the allowed tools appear (`exec`, `wait`, `exec_command`,
  `write_stdin`, `shell`, `update_plan`). Otherwise the result is `INVALID`.
- `CODEX_HOME` is pinned for the subprocess (`CODEX_REVIEW_HOME` overrides it
  deliberately; an inherited `CODEX_HOME` is ignored), so the account that
  reviews is the one audited. The launcher runs the native binary behind the
  `codex` on `PATH`, and no variable replaces it.
- The approval policy is set inside `exec` (`-c approval_policy="never"`):
  since Codex 0.176.0 the global `codex -a never exec` no longer reaches
  `exec`.
- Do not add `--dangerously-bypass-approvals-and-sandbox`, `--sandbox`,
  `--approve-for-me` or a wider permission profile to get a review through, and do not point the
  reviewer at the real worktree instead of its copy.

## Boundary in short

The reviewer works in the throwaway copy under a named Codex permission
profile: it can read, write and run anything in `<run-dir>/workspace` (commit,
install dependencies, run tests), read the review root and the source object
store, read system and toolchain paths, and reach the network (so it could send
what it reads anywhere; the copy is the user's code, deliberately). It cannot
read the source worktree (incl. ignored files such as `.env`) or the rest of
the home (`~/.ssh`, `~/.codex`, other projects), cannot read `/tmp`,
`/private/tmp` or the rest of `$TMPDIR` (except PowSyBl's `itools_*`), cannot
read the caller's environment (allowlist only), and cannot delegate. The user's
global `~/.codex/AGENTS.md` still reaches its context: keep secrets out of it.
The user's Codex configuration is not written, and the reviewed repository's
own `.codex/config.toml` is never loaded. Codex keeps the review's session
transcript (`~/.codex/sessions`); its working directory is the copy, so the
developer instructions end with a line naming the reviewed checkout
(`--source-path`, default: the worktree root of `--repo`), by which daybook keeps reviews of excluded
project folders out of its session store. Re-run the canary after a Codex
upgrade or a change to `command.py` or the copy builder:

```bash
cd ~/projects/agent-stuff/claude/skills/codex-review-loop
CODEX_REVIEW_RUN_CANARY=1 python3 -m unittest tests.test_canary -v
CODEX_REVIEW_RUN_SANDBOX=1 python3.14 -m unittest tests.test_sandbox_powsybl -v
```

The boundary canary passed against `gpt-6.2-sol` on Codex 0.176.0 (atlas,
2026-12-11). Its signal check fails there: 0.176.0 exits `1` on SIGTERM, so a
reviewer the harness kills after a completed turn ends `CRASHED` instead of
being judged (fail-closed; reference.md, **Lifecycle**).

## Security reviews (Daybreak)

Only when the user or coordinator explicitly asks for a dedicated security
review of security-critical code (authentication, sandboxing, cryptography,
permission boundaries, exploit-relevant parsing), add
`--cyber-access-program daybreak_blue` and use a separate `--slice-id
"<slice>-security"`. The program decides the model: OpenAI retired the
Daybreak model aliases on 2026-12-18 and `gpt-6.2-sol` cannot serve Daybreak,
so Daybreak runs `gpt-6-sol` with `-c daybreak=true` (an explicit
`--model gpt-6-sol` under a Daybreak program is the same run) at the same
`--effort`. It is the one exception to the GPT-6.2 floor and runs only under a
Daybreak program: `gpt-6.2-sol` under a Daybreak program, or the Daybreak
model without one, is refused before Codex starts. The Daybreak model also
runs without Daybreak, so the program is the proof: the session record must
show every turn on that model, effort and `cyber_access_program`, else
`model_mismatch`. `standard` keeps `gpt-6.2-sol` and proves the program;
without the flag the server's default program is recorded, not judged.
`daybreak_red` runs the same model and command, but no model serves Daybreak
Red for this account: expect `PROVIDER_ERROR` ("requires a different Daybreak
access program"). Daybreak is never a
default, never for ordinary reviews, and never a fallback when `gpt-6.2-sol`
is unavailable. On a `cyber_policy` refusal, rerun with `daybreak_blue` only
when the review is an explicitly requested security review; otherwise, and on
a refusal under Daybreak itself, the review is blocked and reported.

## Timing

`--startup-timeout` 120 s (no `thread.started` → `STALLED`/`stall`),
`--stall-timeout` 600 s (no event and no session-record growth),
`--review-deadline` 2700 s, `--exit-grace` 30 s after `turn.completed`. Every
stall and deadline result carries a one-line `error` naming the likeliest
cause, printed after `failure:`. A quarantined, never-approved Codex binary
(macOS Gatekeeper) is refused up front as `CRASHED`/`preflight`; the way out is
in `error`: run `codex --version` once in a Terminal on the logged-in screen
and confirm the dialog, or `xattr -d com.apple.quarantine <binary>`.

## Round gate and verdicts

The harness enforces the round rule of `coordination/rules/common.md` ("Review
rounds") for every `--slice-id` run; without `--slice-id` there is no history
and no gate.

- `5` round gate: the slice already has three recorded rounds (any reviewer;
  the ledger is shared) and the call gave no `--continue-after`. Nothing ran:
  no quota check, bundle or Codex; `result.json` is `INVALID` with
  `failure_kind` `round_gate` and the refused `round`. Never retry it as a
  harness failure. The loop ends: regression tests for the repairs made after
  the last round, static checks and affected tests, merge, and report after
  which round and why the loop ended. Never park, never ask the owner.
- `--continue-after "#<n>: <one line>"`: run round 4 or later because of a
  Critical you accepted as real in the previous round or a behaviour finding
  that survived a repair; nothing else qualifies. Raise the effort and
  simplify the design first. The harness checks the claim against the ledger
  (since 2026-12-15): the reason must name a finding of the previous round as
  `#N` (the printed number; `#N-M` for a range of at most 50) or by its
  12-character fingerprint (one that two findings share names neither: use
  `#N`), and at least one named finding must be a Critical, or a
  Warning on a file an earlier round of the slice already flagged with a
  Critical or Warning ("survived a repair"; fingerprints rarely match across
  rounds, the path does), and not recorded as `rejected` (the latest verdict
  counts; `--verdicts` in the same call are recorded first). A reason that
  names nothing, a Suggestion, a new Warning or a rejected finding exits `5`
  like a missing one, with the eligible findings of that round in the
  message. The commit gate's re-reviews are required whatever the round and
  need no finding: a reason that starts with `rebase delta` (a delta a rebase
  changed), `red gate repair` (a repair after a red gate) or `pre-action
  check` (a changed plan of a B-class live step, whose bar does not rise after
  round 3; never for a code slice).
  The reason goes into the round's ledger line as `continue_after`; through
  the relay it is `agent-run review --continue-after`.
- Verdicts: findings print numbered (`- #1 [Warning] ...`). Record your
  judgement of each with the next round, `--verdicts accepted:1,rejected:2`
  (recorded before the gate, so also on a refused round), or after the last
  round with
  `python3 <skill>/bin/codex-review-loop verdict --slice-id "$slice_id" accepted:1,rejected:2`
  (`--round N` for an earlier round; ids are the printed numbers or ledger
  fingerprints; a fingerprint two findings share is refused). An unknown round
  or finding records nothing and exits `2`.

## Flags

`--model`, `--effort` (`high`, `medium`), `--cyber-access-program`
(`standard`, `daybreak_blue`, `daybreak_red`; security reviews only),
`--context-file`, `--evidence-file`, `--record-baseline`, `--baseline-ref`,
`--cumulative`, `--slice-id`, `--ledger-dir` (shared ledger), `--continue-after`,
`--verdicts` (round gate and verdicts, above), `--source-path` (the checkout
recorded in the session transcript; default: the worktree root of `--repo`), `--staged-only`,
`--max-bundle-bytes` (2 MB), `--max-file-size`, `--max-diff-bytes-per-file`,
`--max-context-file-size`, `--max-evidence-file-size`, `--stall-timeout`,
`--startup-timeout`, `--review-deadline`, `--exit-grace`, `--lock-dir`,
`--max-concurrent` (10, or `CODEX_REVIEW_MAX_CONCURRENT`).

## Artifacts (in `--run-dir`)

`result.json` (the shared fields `state`, `items`, `model`, `effort`,
`skipped_files`, `truncations`, `redactions`, `baseline_ref`,
`baseline_commit`, `slice_id`, `round`, `convergence`, `error`,
`scoped_clean`, plus `failure_kind`, `access_program` (requested; `null`
without the flag), `thread_id`, `session_record`, `observed_models`,
`observed_efforts`, `observed_access_programs`, `observed_approval_policies`,
`tool_uses`,
`forbidden_tool_uses`, `evidence_files`, `review_copy` (`head`, `tree`,
`excluded`, `notes`, `removed`), `structured_output`), `review-root/` (bundle
and evidence), `review-prompt.txt` (stdin), `output-schema.json`,
`last-message.json`, `events.jsonl`, `stdout.raw.log`, `stderr.log`,
`session.jsonl` (the copied session record).

## Tests

`cd ~/projects/agent-stuff/claude/skills/codex-review-loop && python3 -m unittest discover -s tests`
(no live model). What the fake reviewer plays and what the suite proves:
reference.md.
