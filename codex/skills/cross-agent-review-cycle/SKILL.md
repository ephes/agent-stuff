---
name: cross-agent-review-cycle
description: Use before committing an implementation slice when a configurable different-family reviewer should inspect the slice, or when coordinating fix/re-review cycles with Claude, Codex, or Pi that run until the last round is clean (no park, no owner question about rounds). Claude and Pi reviews use their supervised review harnesses.
---

# Cross-Agent Review Cycle

## Purpose

Run an independent review loop before committing an implementation slice:
fix and re-review until the last round is clean (**Review Until Clean**).
Default to a different model family from the implementer. An explicit user
choice overrides this default; record same-family reviews accurately.

## Reviewer Selection

- Default to a different model family; honor an explicit user-selected reviewer.
- `REVIEWER_AGENT` may override the default reviewer. Supported values:
  `auto`, `claude`, `codex`, and `pi`. The legacy values `claude-plan` and
  `claude-no-tools` are accepted only as aliases for `claude`; they no longer
  select separate Claude execution paths.
- `REVIEWER_MODEL` may override the default model for the selected reviewer.
- If `REVIEWER_AGENT` is unset or `auto`:
  - Claude-family implementer: use `codex` through the supervised
    `codex-review-loop` harness, which runs `gpt-6.2-sol` at `high` reasoning.
  - Codex/GPT-family implementer, including Pi: use `claude` with
    `REVIEWER_MODEL="${REVIEWER_MODEL:-claude-opus-5-5}"` (Opus 5.5) at
    `medium` effort, the harness default for that model.
- A Daybreak model (`gpt-daybreak-blue-latest`, through
  `codex-review-loop --cyber-access-program daybreak_blue`) is allowed only
  for a security review the user or coordinator explicitly requested, of
  security-critical code. It is never a default, never a reviewer for an
  ordinary slice, and never a fallback when `gpt-6.2-sol` is unavailable or a
  normal review hits the provider's cyber filter (`failure_kind`
  `cyber_policy`): that review is blocked and reported.
- Every Claude-family review must use `claude-review-loop`. Do not invoke direct
  Claude plan mode, tool-disabled mode, tmux wrappers, or Bash-pattern
  allowlists. The dedicated harness owns isolation, exact context, structured
  output, lifecycle supervision, and fail-closed verdicts.
- Every Pi review must use `openai-codex/gpt-6.2-sol`, the model
  `pi-review-loop` pins. It needs Pi's OpenAI Codex subscription login
  (`/login` → OpenAI Codex); a ChatGPT sign-in on the `openai` provider is a
  different provider and does not satisfy it. If that login or model is
  unavailable, this gate is blocked. Never ask Pi to run a
  Claude/Anthropic model, a local model such as Qwen/Ollama/LM Studio, an
  OpenRouter model, or any other provider. Claude models run only through
  Claude Code, and Claude reviews only through `claude-review-loop`.

Do not silently substitute a same-family reviewer. Honor an explicit user
choice without asking again. If the requested reviewer
command or model is unavailable, report the blocker. For Pi, fail closed if
the approved model or authentication is unavailable; never make an automatic
model, provider, or transport fallback.

Inside the Codex sandbox no review harness runs: each one confines its
reviewer with an OS sandbox of its own, and the Codex sandbox refuses a nested
one (`sandbox-exec: sandbox_apply: Operation not permitted`) however many paths
it may write, and a `claude` call from there revokes the owner's Claude login.
A Codex worker that `agent-run` started reviews through the runner instead:
it commits, then `~/projects/agent-stuff/tools/agent-run/bin/agent-run review
--repo <clone> --base <start commit> --slice-id <id> [--baseline-ref
<previous baseline_commit>]` runs `claude-review-loop` (Opus 5.5, high) outside
the sandbox on a runner-owned snapshot of those commits, prints its output and
exits with its status; `--reviewer codex` (`codex-review-loop`, GPT-6.2 Sol,
high) is the documented same-family exception for when the Claude reviewer
cannot run. Model, effort and run directory are the runner's; the worker
cannot pick others, and only committed work is reviewed. Every other rule here
(rounds, baselines, until clean) applies unchanged. A Codex session without that runner has no in-sandbox
reviewer: its coordinator or clerk reviews outside the sandbox.

Do not add `--max-budget-usd`, `--dangerously-skip-permissions`, or equivalent
ad hoc permission/budget flags to Claude review commands. Subscription usage
should not be represented as a per-run budget cap. Do not use write-capable
permission bypass for review.

## Model Roles And Cost

Choose a model per role, not per session. Spend where a wrong answer compounds -
the plan, and the first review verdict that gates the commit - and stay cheap
where the work is mechanical.

| Role | Default | Escalate a tier when |
|------|---------|----------------------|
| Orchestrator / plan | the session's own model | the design is genuinely open and a wrong shape costs a rewrite |
| Implementer | mid tier: `gpt-6.2-sol` at `medium`, `sonnet`, or `opus` | two consecutive rounds produced no working repair and the failure is reasoning, not missing context (raise effort first: **Effort escalation**) |
| Reviewer, first round of a slice | `claude-opus-5-5` (Claude) / `gpt-6.2-sol` (Codex, Pi) | not by default; this verdict already runs on the primary reviewer |
| Reviewer, delta re-review rounds | one tier below the primary reviewer is allowed | the round verifies a Critical repair, or the cheaper tier returns findings you cannot adjudicate |
| Escalation model | not used; on a **Hard-case escalation** trigger `claude-fable-5-2` at `high` on the second Claude account | never; it is the last step |
| Hard-problem implementer (Codex) | not used; `gpt-6.2-astra` at `high` for design or architecture work, a component that keeps producing new Criticals after the effort step, or a defect whose cause a real attempt did not find | never; the next step is **Hard-case escalation** |

`REVIEWER_MODEL` is read by this skill. `ORCHESTRATOR_MODEL`,
`IMPLEMENTER_MODEL`, and `REVIEWER_MODEL_DELTA` are conventions for the driving
agent to apply when it builds those commands; nothing reads them automatically.

Never default to the top tier. Claude Fable and GPT-6.2 Astra
(`gpt-6.2-astra`) are opt-in per run, chosen deliberately and recorded - not
the resting default for any role. Select Astra for a Codex implementer with
`codex exec -m gpt-6.2-astra -c model_reasoning_effort=high` (in the
coordination runner: a `codex-model: gpt-6.2-astra` line in the job brief).
Astra never reviews: both review harnesses pin `gpt-6.2-sol` and refuse every
other id, and the tmux branch below refuses Astra and every id older than
GPT-6.2.

OpenAI model floor (owner, 2026-11-18): no OpenAI model older than GPT-6.2
runs in any role. The review harnesses refuse such ids before anything runs,
and `tools/model-floor` reports any that is left in active configuration.

Reasoning effort is a separate axis from model choice, and it follows the model
generation rather than the price. The default Codex reviewer, `gpt-6.2-sol`,
reviews at `high` (the `codex-review-loop` default; `medium` only when the user
asks for it); Codex implementers run `gpt-6.2-sol` at `medium`. The default
Claude reviewer, Opus 5.5, reviews at `medium`. Raise a `medium` default to
`high` only when the user asks for it. Do not raise effort merely because a
model is expensive, and do not let a request for a stronger model silently
change effort as well.

A cheaper delta re-review is only safe on a round that is actually scoped -
`--baseline-ref` for Claude/Pi, an explicit delta prompt for Codex. Keep the
primary reviewer for any unscoped whole-slice round.

Record the model each role actually used, taken from the invocation. A
reviewer's self-reported identity inside its own report is not evidence of which
model ran.

### Effort escalation

Implementer effort may rise mid-slice when the work proves harder than the
dispatch assumed. Escalate when any of these holds for one component of the
slice:

- a second round is not clean and its required findings sit in the same
  component as the first round's;
- successive rounds find *new* Critical or Warning defects there instead of
  narrowing on the old ones;
- a Critical survived one repair; or
- the implementer could not reproduce an accepted finding, or its repair did
  not make the reproduction pass; or
- round 4 of the slice, or a later round, is still not clean (**Review Until
  Clean**, step 4).

Do not escalate for a small repair delta (docs, tests, a local fix) that one
re-review can close, or because the model is expensive.

Action: re-dispatch (or resume) the implementer one step up - Claude
implementers `high` -> `max`, Codex implementers (`gpt-6.2-sol`) `medium` ->
`high` - with the explicit instruction to find the root cause and treat the
design as the finding: replace or simplify the mechanism (an existing tool, a
narrower accepted input, refusing the unsupported case before any side effect)
rather than patch the next hole, and switch to a simpler design itself if new
holes appear again. Record the escalation, its trigger and both effort levels in
the slice's review summary, and on the work item in a campaign. A Codex
implementer already at `gpt-6.2-sol` `high` has one model step left: when its
component still produces new Criticals, or the failure turns out to be a
design or architecture question, re-dispatch it on `gpt-6.2-astra` at `high`
(`codex exec -m gpt-6.2-astra -c model_reasoning_effort=high`) and record the
switch like an effort step. An implementer with no step left simplifies the
design itself (**Judging the evidence a repair offers**); a **Hard-case
escalation** call may help when one of its triggers holds. The design choice
never goes to the owner. Any other model-tier
escalation from the table above stays a deliberate, recorded choice.

De-escalate at the slice boundary: the next slice starts at the role's default
effort again.

Escalation keeps the loop going. Rounds at the higher effort belong to the same
slice, and the review continues until its last round is clean (**Review Until
Clean**). When the redesign replaces the mechanism, the worker may start a fresh
`--slice-id` so the ledger measures the new design; it records that in the
review summary, and on the work item in a campaign. A coordinator may also
re-dispatch the slice at the escalated effort with a changed design. None of
this is an owner ask, and no slice is parked.

Reviewer effort does not escalate. `codex-review-loop` already runs at `high`,
the highest effort its session-record check proves for `gpt-6.2-sol`; no higher
level is offered because none has been proven. `claude-review-loop` and
`pi-review-loop` stay at their defaults or the campaign's configured value. For
a Critical repair the reviewer lever is keeping the primary reviewer on the
delta round, not more effort.

### Hard-case escalation

The **escalation model** is a third role beside implementer and reviewer:
`claude-fable-5-2` at `high` by default, run on the owner's second Claude
account (`CLAUDE_CONFIG_DIR=~/.claude-katharina`). It is the exception for
tricky cases, not a second reviewer and not a faster way to end a loop. The
top-tier rule above still holds: this section is the opt-in, and every call is
recorded.

Call it only when one of these holds:

- **Dispute**: implementer and reviewer still disagree on a Critical or
  Warning after one exchange. One exchange means the implementer rejected the
  finding with evidence (**Judging a finding**), the next round stated that
  evidence as a verification goal, and the reviewer raised the finding again.
- **Not converging**: round 4 or later still not clean, or a confirmed exit
  `4` from a `--slice-id` round (**Review Until Clean**; ledger status
  `escalate`); it is a trigger for this optional call, not the call.
- **Hard problem**: two consecutive repairs of one finding failed and the
  failure is reasoning, not missing context; or a design question has no clear
  answer in the code, the specs and the brief; or a defect is reproduced and
  its cause is still not found after a real attempt.

Without one of these triggers there is no call: not for an accepted finding
that has a workable repair, a Suggestion, a style or wording dispute, a first
failed repair, a failed review (exit `2`), missing context, tooling or access,
or anything one more ordinary round would settle. For a hard problem, take the
**Effort escalation** step first when one is left.

Write one escalation file, caller-authored, without secrets or raw transcripts:

- the mode (arbitrate a dispute, or solve a problem) and the question;
- the reviewer's finding verbatim and the implementer's position;
- `file:line` excerpts of the code in question;
- what was tried and how it failed; after exit `4` also the findings that
  survived and `convergence.reason`.

Ask for evidence with `file:line` and for no edits. For a dispute the last
line of the answer must be `VERDICT: implementer`, `VERDICT: reviewer` or
`VERDICT: alternative`. For a problem ask for a concrete repair plan: cause,
files, the change, and the check that proves it.

Run it from the worktree, in the foreground, with read-only tools and no
customizations:

```bash
escalation_model="${ESCALATION_MODEL:-claude-fable-5-2}"
env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u CLAUDE_CODE_OAUTH_TOKEN \
  CLAUDE_CONFIG_DIR="${ESCALATION_CONFIG_DIR:-$HOME/.claude-katharina}" \
  timeout 1800 claude -p --model "$escalation_model" --effort high \
  --tools "Read,Grep,Glob" --safe-mode --setting-sources "" \
  --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
  --disable-slash-commands --no-session-persistence \
  < "$escalation_file" > "$answer_file"
```

`ESCALATION_MODEL` and `ESCALATION_CONFIG_DIR` are conventions like the
variables above; a campaign brief may set them. The flags are the review
harness's: no hooks, MCP servers, skills or settings files, and only the three
read tools. The model can read the worktree, as any worker session there can,
and cannot edit or run anything. `env -u` removes the variables that would
replace the account's login. `timeout` is the coreutils command (Homebrew on
macOS).

Follow the answer:

- `implementer`: reject the finding and record the answer's evidence. The
  finding no longer blocks the commit gate.
- `reviewer`: the finding stands. Repair it.
- `alternative`, or a repair plan: the implementer applies it.

A repair that follows gets the usual one re-review of its delta by the primary
reviewer. Read the cited lines before following the answer. An answer whose
evidence is missing or does not hold, or a dispute answer without the verdict
line, is a failed call, not a verdict: retry once, then treat the model as
unavailable.

How it fits the other rules:

- The call is not a review. It adds no round to the ledger, cannot return
  `CLEAN`, and does not replace the valid review the commit gate needs. Every
  Claude-family review still runs through `claude-review-loop`.
- One call per dispute or problem. The answer advises; the worker decides
  (**Review Until Clean**, step 5). It never decides a C-class matter
  (`multi-agent-coordination`, **Decision classes**).
- No fallback. If the model or the account is unavailable or out of quota,
  proceed as if this section did not exist: the worker decides the dispute or
  simplifies the design itself and the loop goes on.
- The call never ends or pauses the loop. After it, the review continues until
  the last round is clean, also after exit `4`.
- Record the call in the slice's review summary, and on the work item in a
  campaign: trigger, model and effort from the invocation, account, verdict,
  and what followed.

## Review Until Clean

Owner rule 2026-12-09 ("Ich werde bitte nie gefragt und es wird bitte nie
geparkt. Das mit dem parken ist eine Unsitte."): a slice is fixed and
re-reviewed until its last round is clean. This holds for every review these
skills drive, in a coordinated campaign and outside one, and it replaces the
older value-driven stopping rule, the 2-round park and every "ask before another
round" rule.

A valid review is one that completed with a parseable verdict from the selected
reviewer; harness, tooling, or lifecycle failures do not count. Retry an invalid
review with a fresh run directory. If the selected reviewer stays unavailable,
use the alternative the brief or `multi-agent-coordination` (**Quota pacing**,
rule 5) names; with none, report the gate as blocked and resume it as soon as
the reviewer is back. A blocked gate is a pause on tooling, never a reason to
park the slice or ask the owner, and a failed attempt's missing findings are
never a clean result.

The loop:

1. After every valid review, adjudicate each finding (**Judging a finding**):
   fix it, reject it with evidence that disproves it (an executed check, a
   cited line, a reproduction that does not fail - an opinion is not evidence),
   or - only for a pre-existing finding outside
   the repair gate (**Re-review scope containment**) - record it as a follow-up
   item. Every rejection and deferral carries a written rationale in the review
   summary. A Critical the worker accepts as real is always fixed in the slice,
   never deferred.
2. After any fix, run the static checks and the affected tests of the repair
   (agent-stuff `coordination/rules/common.md`, "Test budget"), then a fresh
   re-review of the repair delta, each round in its own new `mktemp -d` run
   directory. The commit gate cannot be satisfied without it.
3. Repeat until the last round is clean. There is no round cap; a round count
   never ends the loop.
4. When the loop does not converge - round 4 or a later round is still not
   clean, or, in any round, a **confirmed exit `4`** (below) - take the
   **Effort escalation** step and simplify the design instead of patching the
   next hole - replace the mechanism with an existing tool, accept a narrower
   input, refuse the unsupported case before any side effect, or move a part
   that can be delivered on its own into a follow-up item. The slice must still meet its
   acceptance criteria; a simplification never drops required behavior
   silently. Anything cut is named in the report as not delivered and carried
   forward as a follow-up item, and the slice is not reported as complete for
   it. Then continue the loop.
5. Disputed findings are the worker's call. When the reviewer raises a
   rejected Critical or Warning again, the worker weighs the evidence once more
   and decides; a **Hard-case escalation** call may supply an independent
   opinion when one of its triggers holds, but it is optional. The decision and
   its reasoning go into the review summary and the final report, and the next
   round's context states the rejected finding with its evidence as a settled
   point for the reviewer to check, not to re-argue. A finding rejected this
   way no longer makes a round not clean.
6. Merge (or commit) only after a clean last round.
7. Never park a slice because of its review rounds, and never ask the owner
   whether to run another round, to accept or defer a finding, or to settle a
   dispute. The coordinator and the owner learn the outcome from the report.

Suggestions stay value-driven: fix the ones that are cheap and aligned or point
at a plausible defect or missing regression; decline the rest with a short
rationale. A Suggestion never keeps the loop open on its own and never blocks
the merge, but a code change made for one is a repair delta like any other and
gets its re-review before the merge.

An accepted Critical or Warning from an earlier round stays open until its fix
is verified; it does not disappear because a narrower re-review is `CLEAN`.
After each round, record briefly why another round follows or that the last
round was clean.

For Claude, Pi and Codex reviews, `--slice-id` computes two non-convergence
signals from the recorded rounds - a required finding that survived two repairs,
and a Critical/Warning count that has not fallen across two consecutive rounds -
and returns exit `4` when either fires. The ledger counts raw findings, so an
exit `4` is **confirmed** only when, leaving out findings rejected with
evidence (step 5), an accepted Critical or Warning is still open and either
an accepted finding has survived two repairs or the accepted Critical/Warning
count has not fallen across two consecutive rounds. A confirmed exit `4`
triggers step 4; any other exit `4` is handled like exit `1`. Whether a round
is clean is judged on the whole gate, never on that round's report alone: the
round is clean only when no Critical or Warning of the gate is unresolved -
neither the ones it reports nor an accepted one from an earlier round whose
repair no round has verified yet. Exit `4` never means the findings are resolved, and it
never ends the loop.

The same harnesses run the B-class pre-action check in
`multi-agent-coordination` (**Decision classes**): before a new deploy path,
migration, shared-service change or retirement, a different-family reviewer
with fresh context gets the plan, the evidence and the recovery path as context
files and answers "why could this be wrong even if implemented correctly?".
The loop above applies unchanged: a finding changes the plan, the changed plan
is checked again, and the live step runs only after a clean round. From round 4
the plan gets simpler (a smaller live step, an existing mechanism), not another
patch.

A round is **not clean** when it leaves an unresolved Critical or Warning:
one the worker has neither fixed and verified by a re-review, nor rejected
with evidence that disproves it, nor (only when pre-existing and outside the
repair gate) deferred as a follow-up item with a rationale (**Review Until
Clean**, steps 1 and 5) - counting the whole gate, including accepted
findings of earlier rounds whose repair no round has verified yet (a repair
verified in an earlier round stays verified). A round is
**clean** otherwise. A Suggestion-only round, or an exit `0`, is clean only on
the same condition: once its Suggestion dispositions are recorded (fixed,
deferred or rejected with rationale) and no Critical or Warning of the gate is
unresolved, it has converged, and the worker proceeds to the commit gate; an
earlier accepted finding whose repair no round has verified yet keeps the loop
going. `claude-review-loop` reports such a round as `SUGGESTIONS_ONLY` (exit
`0`); `codex-review-loop` and `pi-review-loop` report it as `ISSUES` (exit `1`)
whose findings are all Suggestions - read the severities, not only the exit
code. A failed review (exit `2`) is neither: it reviewed nothing, so retry it
or report the blocker. This one definition applies wherever these skills say
"clean" or "not clean" about a round.

### Re-review scope containment

The first valid review may inspect the complete implementation slice. After
that review, freeze its accepted findings as the repair baseline.

For a Claude/Pi re-review, scope the bundle itself with `--baseline-ref` (see the
reviewer procedure above) rather than relying on the prompt alone. For Codex,
say the scope in the prompt and quote only the accepted findings.

For every re-review:

- ask the reviewer to verify the accepted prior findings and the repair delta,
  not to restart an unrestricted whole-slice audit, unless the repair itself had
  broad, cross-cutting impact and the driver recorded why reopening the whole
  slice is necessary;
- classify each new finding as caused by the repair, directly coupled to the
  repaired path, or pre-existing/unrelated to that delta;
- expand the current gate for every Critical, for every Critical or Warning
  caused by or directly coupled to the repair, or when the finding directly
  invalidates the original acceptance criteria, safety boundary, persisted
  evidence, or claimed fix;
- record other pre-existing or unrelated findings as follow-up items with a
  rationale instead of repairing them recursively in the current loop. The
  worker decides this itself; no owner acceptance is asked. A Critical cannot
  be deferred this way; and
- stop broad re-review if successive rounds keep discovering unrelated concerns
  rather than regressions from the latest repair.

A targeted loop has converged when every item in the current gate — the frozen
baseline plus any permitted expansions — is resolved and the repair delta
introduces no Critical or Warning regression. It does not need to eliminate
every concern that a fresh whole-slice audit could discover.

## Commit Gate

Commit only when:

- at least one valid review from the selected reviewer completed and its findings were
  adjudicated, and
- the last round is clean (**Review Until Clean**): every Critical and
  Warning is fixed and verified by a re-review, rejected with evidence that
  disproves it, or - pre-existing and outside the repair gate - deferred as a
  follow-up item with a rationale, and
- every code change since that round's review, including Suggestion fixes and
  a rebase that changed the reviewed code, has had its own re-review, and
- Suggestions are fixed, explicitly deferred with rationale, or rejected with
  rationale, and
- required checks and docs are complete.

There is no other way through the gate: no owner acceptance, no park. While
the last round is not clean, the loop continues. A Critical the worker accepts
as real is fixed before the merge, never shipped deferred.

## Supervising A Noninteractive Implementer

The review harnesses supervise the reviewer. Nothing supervises an implementer
driven noninteractively in the same loop, so it needs its own guard.

- Wrap every noninteractive implementer invocation in `timeout` with a hard cap.
  Never rely on a foreground command cap as the stall detector: moving the call
  to a background job silently removes it.
- Supervise progress by observed work — new or modified files — not by process
  liveness. A wedged agent keeps its process, so `pgrep` succeeding is not
  evidence of progress. An observed hang produced an empty log and zero file
  writes for about eight hours while liveness checks kept passing.
- Treat "no output and no file writes" as failure, and say so, rather than
  reporting the slice as still in flight.
- This is the same failure family as the empty-log wrapper hangs already
  recorded for the Pi review branch below; both paths need a bounded wait.

`pi --print` sometimes never exits, and its wrapper outlives it. Because Pi
buffers its summary until the end, the log stays empty either way — so an empty
log distinguishes nothing on its own. Observed three times: once before any work
was done, and once after the implementation, tests, and docs were all written
correctly and it hung only at exit.

- The working tree is the evidence, not the report. Adjudicate a missing report
  by inspecting what is actually on disk.
- A missing report means the slice is unverified, not that it is finished and
  not that it is empty. Read the diff yourself and run the static checks and
  the affected tests before the review gate, then use a fresh bounded session
  only for whatever is genuinely missing.
- Independently re-run the implementer's claimed verification even when a report
  does arrive. Reports of green suites have proven wrong in practice. That
  re-run is the gate of the integrated state (the static checks and the
  affected tests of the whole change), not a suite and not once per round.
- Verify a claimed edit in the code, not in the report. A worker reported making
  a parameter required while the saved signature still had it optional, and the
  claim survived into the review prompt.
- With several workers on one slice, stop them all and let their edits settle
  before collecting the check you will quote as evidence. Edits landing during
  collection produced stale assertions describing neither the old tree nor the
  new one.
- When a worker edits tests, compare what each assertion can still detect rather
  than whether the suite still passes. A whole-map emptiness check replaced by a
  single-key absence check is strictly weaker and reads as an ordinary refactor
  in the diff.
- Kill the orphan before starting anything else.

## Reviewer Procedure

1. Resolve the reviewer branch first. For Pi, use its harness in step 3; no
   sentinel or hand-written prompt is needed. For Codex, generate the run's nonce
   before anything else, because the prompt and the poll loop must both use this
   one value:

   ```bash
   nonce="$(openssl rand -hex 8)"
   ```

   Then build the matching prompt described in
   **Review Prompt Contents** below, asking for `=== REVIEW COMPLETE $nonce ===`
   as its final line. For Claude, `$review_prompt` must contain
   only the narrow trusted-context subset. For Codex, it must contain the full
   review directives and output contract. Only then write that branch-specific
   body to a temp file:

   ```bash
   prompt_file="$(mktemp -t review-prompt.XXXXXX)"
   printf '%s' "$review_prompt" > "$prompt_file"
   ```

2. For `claude` (including both legacy aliases), run the dedicated harness in
   the foreground. Do not wrap it in tmux or poll it. The review context is
   copied into the exact, redacted bundle artifact:

   ```bash
   reviewer_model="${REVIEWER_MODEL:-claude-opus-5-5}"
   run_dir="$(mktemp -d -t claude-review.XXXXXX)"
   slice_id="${SLICE_ID:-$(basename "$PWD")-$(git rev-parse --short HEAD 2>/dev/null || echo no-head)}"
   python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
     --repo "$PWD" \
     --run-dir "$run_dir" \
     --model "$reviewer_model" \
     --context-file "$prompt_file" \
     --slice-id "$slice_id" \
     --record-baseline
   ```

   `--slice-id` is any stable name for this slice, reused for every round. The
   default keys on the current commit rather than the branch: review rounds do
   not commit, so it holds across a slice, and it changes once you commit and
   start the next one. A branch name would not - every slice on a long-lived
   branch would inherit the previous slice's rounds and could hit exit `4` on
   its first round. Name the slice explicitly with `SLICE_ID` when a slice does
   span commits. The
   harness then keeps a cross-round ledger and reports whether the loop is
   converging, so the stopping conditions below are computed from the actual
   round history rather than from what this session still remembers of it.

   For a delta round you may drop one reviewer tier with
   `reviewer_model="${REVIEWER_MODEL_DELTA:-$reviewer_model}"` - see
   **Model Roles And Cost**, and keep the primary reviewer when the round
   verifies a Critical repair.

   `--record-baseline` reports a `baseline_commit` in `result.json`. Pass it to
   the next round as `--baseline-ref "$baseline_commit"` — with
   `--record-baseline` again — so the re-review bundle holds only the repair
   delta. This is how **Re-review scope containment** below is actually
   enforced: without it every round re-sends the whole slice and the reviewer
   keeps finding new unrelated concerns in code it already passed.

   Interpret exit `0` as a clean harness result (or, for `claude-review-loop`,
   `SUGGESTIONS_ONLY`: Suggestions to dispose of); the round is clean only when
   no Critical or Warning of the whole gate is unresolved (**Review Until
   Clean**), `1` as findings, `2` as a
   failed/invalid review,
   `3` as lock contention, and `4` as findings plus a ledger signal that the
   loop is not converging - take the effort step, simplify the design (**Review
   Until Clean**, step 4) and continue. Exit `4` never means the findings are
   resolved. Read
   `$run_dir/result.json` when it exists; a
   scoped clean result still requires explicit judgment about skips, truncations,
   or redactions. A non-empty-run-directory rejection (exit `2`) and lock
   contention (exit `3`) happen before the reviewer runs and do not create a new
   result; do not mistake a pre-existing stale result in that directory for the
   current attempt. Create a fresh `run_dir` for every attempt, including retries
   after exits `1`, `2`, or `3`; never retry the same command with a populated
   artifact directory.
   Every harness admits ten concurrent reviews per user by default, so exit `3`
   should be rare. When it happens, read the `meta.json` of the held slots under
   the harness's `--lock-dir` before waiting: a holder started with a lower
   `--max-concurrent` caps the whole pool until it ends. Do not wrap the harness
   in a sleep-and-retry loop; report the contention and its holder instead.
   Preserve the harness defaults unless the user requested a model/effort change.

3. For `pi`, use the existing [pi-review-loop](../../../claude/skills/pi-review-loop/SKILL.md)
   harness in the foreground. Resolve this relative link against the real skill
   source directory when this skill is installed through a symlink. Read that
   skill before invoking its harness; do not recreate its preflight or lifecycle
   in a tmux script.

   ```bash
   python3 ~/projects/agent-stuff/claude/skills/pi-review-loop/bin/pi-review-loop \
     --repo "$PWD" --run-dir "$(mktemp -d)/pi-review" \
     --model openai-codex/gpt-6.2-sol
   ```

   Pi uses the shared redacted bundle as its starting point and works in a
   throwaway copy of the repository with read, bash and edit tools; Pi has no
   sandbox, so that copy is a convention, not an enforced boundary (see the
   harness's "Repository copy and boundary"). Results are structured. Use its `--record-baseline`, `--baseline-ref`, `--slice-id`, and
   manifest checks for the same repair containment as Claude. Baseline snapshots
   are optional when Git object storage is read-only; a first full review does
   not require them. For subsequent repair reviews, prepare a scoped reviewable
   checkout in a writable workspace if needed and preserve the reviewed state.
   The harness owns timeouts, model preflight, retries, and child cleanup. Do not
   use direct `pi -p`, sentinel polling, or an alternative provider as a fallback.

   Both authentication and model discovery need Pi's normal local state access,
   even though the reviewer has no tools. The default state directory is
   `~/.pi/agent`; the harness supports a deliberate `PI_REVIEW_AGENT_DIR` override
   and ignores ambient `PI_CODING_AGENT_DIR`. Use an override only for an existing,
   deliberately selected Pi profile. Do not copy credentials to scratch storage
   or disable authentication locks to work around a sandbox denial.

   Classify failures from their actual cause:

   - `EPERM`/`EACCES` creating `auth.json.lock` or `settings.json.lock` means local
     state access is blocked. Authentication and model availability are still
     untested; do not describe the account as logged out or recommend login.
   - A provider DNS/connection failure is a network failure, not a code finding.
   - A completed listing without the approved model is a model-availability
     failure. Only an actual authentication failure warrants authentication repair.

   Fix in-scope invocation errors and retry once in a fresh directory when the
   cause has changed. If execution permissions are the barrier, use an escalation
   only when the active tool policy permits it. With approvals disabled, give the
   exact prepared command and required access for a later permitted run; do not
   invent a permission question or repeat an unchanged failing call. A failed
   invocation is not a review result. These environment limitations are not
   caused by the skill's review gate.

   For a `gpt-6.2-sol` review driven from Claude - the default for a
   Claude-family implementer - use the supervised
   [codex-review-loop](../../../claude/skills/codex-review-loop/SKILL.md)
   harness instead of the tmux branch below. It pins the model and proves it
   from Codex's session record, confines the reviewer to a sandboxed throwaway
   copy of the repository at the reviewed state (plus the review bundle), owns
   the lifecycle, and returns the same structured result and
   exit codes as the Claude and Pi harnesses. An explicitly requested security
   review on Daybreak Blue uses the same harness with
   `--cyber-access-program daybreak_blue`, never the tmux branch. The tmux
   branch remains only for an explicitly chosen other Codex review model at
   GPT-6.2 or newer; it refuses Astra and every older id.

   For `codex` only, use tmux with a read-only review command. Generate the nonce
   and full prompt from step 1. Write a runner using a quoted heredoc:

   ```bash
   session="review-$(basename "$PWD")-$(date +%Y%m%d%H%M%S)"
   log_file="/tmp/${session}.out"
   runner_file="$(mktemp -t review-run.XXXXXX.fish)"
   reviewer_model="${REVIEWER_MODEL:-gpt-6.2-sol}"
   cat > "$runner_file" <<'FISH'
   set prompt_file $argv[1]
   set log_file $argv[2]
   set reviewer_model $argv[3]
   # OpenAI model floor: only a numbered GPT id at 6.2 or newer reviews;
   # older, unnumbered (o-series) and provider-prefixed ids are refused, and
   # Astra never reviews.
   if not string match -q -r '^gpt-(6\.([2-9]|[1-9][0-9])|([7-9]|[1-9][0-9]+)(\.[0-9]+)?)([^.0-9]|$)' -- "$reviewer_model"
       or string match -q -r -i 'astra' -- "$reviewer_model"
       echo "refused: $reviewer_model is not a GPT-6.2 or newer review model" | tee "$log_file"
       exit 2
   end
   set reasoning_effort high
   codex -a never exec --sandbox read-only -m "$reviewer_model" \
     -c "model_reasoning_effort=\"$reasoning_effort\"" - < "$prompt_file" 2>&1 | tee "$log_file"
   set statuses $pipestatus
   printf "\n[review pipeline statuses: %s]\n" "$statuses" | tee -a "$log_file"
   read -P "review finished; press Enter to close tmux pane"
   FISH
   tmux new-session -d -s "$session" -c "$PWD" \
     "fish \"$runner_file\" \"$prompt_file\" \"$log_file\" \"$reviewer_model\""
   ```

4. For the Codex tmux branch only, poll the log file until the reviewer
   prints the required completion sentinel. `codex exec` echoes the full prompt
   into the log before running, so the sentinel appears once as prompt text.
   Require at least two matches; a prompt echo is not a completed review.

   Counting a fixed sentinel is only safe while the reviewed code cannot contain
   it. Reviewing these skills breaks that: their own docs quote the sentinel and
   the runner, the reviewer echoes the files it reads, and the count reaches the
   threshold mid-review. Generate a per-run nonce instead - `nonce=$(openssl
   rand -hex 8)`, ask for `=== REVIEW COMPLETE $nonce ===`, and poll for that;
   nothing already in the repository can contain it. Falling back on the tmux
   session ending does not help either when the runner deliberately holds the
   pane open; wait on the reviewer process when in doubt.

   The nonce makes the count
   trustworthy; without it the threshold is guesswork. Use the `$nonce` from
   step 1 - the one already embedded in the prompt. Generating a fresh one here
   would grep for a sentinel the reviewer was never asked to print, and the loop
   would time out on a review that had finished.

   ```bash
   # $nonce is the value generated before the prompt was written, and the
   # prompt asked for `=== REVIEW COMPLETE $nonce ===` as its final line.
   completed=0
   for _ in $(seq 1 180); do
       if [ -f "$log_file" ] && [ "$(grep -Fc "=== REVIEW COMPLETE $nonce ===" "$log_file")" -ge 2 ]; then
           tail -200 "$log_file"
           completed=1
           break
       fi
       if ! tmux has-session -t "$session" 2>/dev/null; then
           echo "Review tmux session ended before emitting completion sentinel." >&2
           [ -f "$log_file" ] && tail -200 "$log_file"
           exit 1
       fi
       sleep 10
   done
   if [ "$completed" -ne 1 ]; then
       echo "Review did not emit completion sentinel; inspect the tmux session and $log_file." >&2
       exit 1
   fi
   ```

5. When the review is complete, keep the session available until the cycle is
   resolved. Kill only when the report has been captured or summarized:

   ```bash
   tmux kill-session -t "$session"
   ```

   After any manual stop or tmux kill, verify that no Codex reviewer child
   remains. Tmux can exit while its child process continues; terminate the
   surviving reviewer process group before starting another cycle.

   Claude/Pi lifecycle cleanup belongs to their respective harnesses; do not
   recreate it with tmux polling.

## Wrapper Shell Hazards

Both of these have recurred after being recorded once, so treat them as rules
rather than trivia.

- Never name a wrapper variable `status`. It is read-only in zsh and the
  assignment fails. Use `review_exit`.
- Quote literal search patterns in single quotes. A pattern copied from
  Markdown carries backticks, and inside double quotes the shell runs them as
  command substitution — this started a full iOS test suite twice during
  closeout checks and destroyed an in-progress result bundle both times. The
  same applies to heredocs used to build prompts: quote the delimiter
  (`<<'EOF'`) whenever the body contains a backtick **at all**, not merely a
  code fence. One backticked identifier is enough, and that is the likeliest
  form in a review prompt — naming the function under review. An unquoted
  delimiter runs it, silently corrupting the prompt, and the review then starts
  against text you did not write. When the body must also interpolate a path,
  write the file from a quoted heredoc using a placeholder and substitute it
  afterwards rather than reaching for an unquoted delimiter.

Build prompts and runners as files with arguments passed positionally. Nested
quoting inside a single `tmux new-session` string has repeatedly expanded in the
outer shell before tmux started, producing a pane that exits before the reviewer
launches.

## Review Prompt Contents

For Claude, `--context-file` is a trusted caller-authored region. Include only:

- review round label
- your own implementation intent, scope, requirements, and non-goals
- paths to relevant caller-selected specs or docs
- your own verification-command/result summaries
- prior findings restated as concise caller-authored verification goals

Never paste raw diffs, repository text/status output, or verbatim prior reviewer
output into Claude context. Do not add severity, read-only, tool, or output-format
directives; the harness system instruction and JSON schema own those policies.
The harness supplies repository evidence separately after the untrusted boundary.

For Codex tmux prompts, say this is review rather than implementation and
include:

- review round number and whether it is a first review or re-review
- implementation intent and scope
- relevant project instructions, specs, docs, or backlog item paths
- touched files and what changed, including untracked files from
  `git status --short --untracked-files=all`
- verification commands already run and results
- known trade-offs or explicit non-goals
- prior findings and how they were addressed for re-reviews
- for a re-review, the explicit scope boundary: verify only the accepted prior
  findings and the repair delta unless the repair had broad, cross-cutting
  impact whose recorded rationale requires reopening the whole slice
- when preparing Codex re-reviews, strip a quoted prior report's trailing
  completion sentinel before adding it to the prompt
- severity policy: Critical, Warning, Suggestion
- instruction to verify docs/release notes when behavior or workflow changed
- explicit instruction that this is read-only review: the reviewer must not
  edit files, stage changes, commit, or otherwise mutate the worktree
- output contract with findings first and summary-safe metrics; the final line
  must be exactly `=== REVIEW COMPLETE <nonce> ===`, using the per-run nonce
  from the reviewer procedure. A fixed sentinel is unreliable: the reviewer
  echoes the files it reads, so any repository that documents the sentinel puts
  extra copies in the log and ends the poll mid-review.

For Codex, ask the reviewer to report:

- finding counts by severity for this round
- accepted, fixed, rejected, and deferred finding counts when known
- whether the cycle can close
- reviewer agent/model and implementer agent/model
- whether subagents materially affected the review

For Claude/Pi, do not add these fields to the strict review schema. Derive finding
counts, cycle status, and tool/delegation evidence from `result.json`; track
accepted/fixed/rejected/deferred counts in the driving agent's cycle summary.

## Handling Findings

- Critical: fix before commit. If the worker judges it wrong, reject it with
  evidence (**Judging a finding**).
- Warning: fix before commit, reject it with evidence, or - when it is
  pre-existing and outside the repair gate - record it as a follow-up item with
  a rationale. Never ask the owner.
- Suggestion: fix when low-cost and aligned; otherwise defer or reject with a
  concrete rationale.
- For re-review, verify only the accepted prior findings plus the repair delta.
  Reopen the whole slice only when the repair itself had broad, cross-cutting
  impact, and record why that expansion is necessary.

### Judging a finding

A reviewer is a source of claims, not verdicts you owe agreement to.

- Disprove a false finding with evidence rather than editing around it. Execute
  the failure it claims before accepting it: reviewers have reported a check-mode
  failure that does not occur, and read a slash-containing branch name as a
  missing path. Record the evidence and reject the finding. If the reviewer
  raises a rejected Critical or Warning again, decide it yourself and record
  why (**Review Until Clean**, step 5); a **Hard-case escalation** call is
  optional.
- Give a small-delta review the unchanged context it needs. A reviewer shown
  only an incremental diff has inferred a bypass that the unchanged guard
  directly above it prevents. State those invariants in the review context
  rather than letting the reviewer guess from the delta.
- Qualify a reviewer-proposed invariant before promoting it into a plan or a
  docstring. Trace the whole admission and retirement path first: adopted
  cardinality and epoch wording has overgeneralized real behavior, because a
  global key can bypass a scoped counter and shutdown can intentionally skip
  ordinary outcome recording.
- Do not let a prerequisite you invented become a user-authorization barrier. An
  overbuilt rescue-console step for a proxy-only patch was rejected by the owner;
  the routine patch needed truthful recovery evidence, not a new gate.

### Judging the evidence a repair offers

- Drive an error-boundary regression through the production caller chain. A
  helper-only test passes even when production stops calling the helper, and an
  outer envelope that catches `TypeError` can downgrade a configuration failure
  to a 400 without any helper test noticing.
- A new regression that also passes against the pre-repair code is
  behavioral-preservation evidence, not a reproduction. Run it against the old
  code and require it to fail; assert that an injected fault actually executed,
  since a rollback test returning False can pass before its failure runs.
- A mutation result counts only when the unmutated tree builds and passes in the
  same run. A repair that did not compile once let the mutated copy - which
  did - report its test as catching the mutation.
- When successive rounds keep finding *new* defects in one component rather than
  narrowing on one argument, the design is the finding. Three rounds once spent
  their Criticals on a hand-rolled encoder for git tree entries - submodules,
  unreadable paths, alternate indexes - each repair introducing the next defect.
  The fix was not a fourth round of patches but letting git build the tree.
  Make that simplification yourself (**Effort escalation**, **Review Until
  Clean** step 4) and continue the loop; do not put the choice to the owner or
  park the slice.
- Review a repair delta as its own change, not as a smaller version of a
  reviewed one. In one observed cycle every Critical in round 2 was introduced
  by round 1's repairs: the fix for a secret-exposure warning wrote a raw
  credential into a snapshot, and the fix for one silent omission created
  another. A repair is written under time pressure against a narrowed view,
  which is exactly where the last review's blind spot lives.
- Update the backlog or work item as soon as implementation validation passes,
  not after the review. A review round spent reporting that the backlog still
  describes fixed findings as future work is a round bought for nothing.

## Learning Logs

After each review cycle or unexpected workflow failure, record summary-safe
lessons when the goal prompt, review loop, validation, model pairing, tmux
orchestration, or backlog shape did not work as expected.

- Reusable agent/process lessons go in:
  agent-stuff's `docs/review-cycle-log.md`, edited in a fresh agent-stuff
  worktree under `~/workspaces` (never in `~/projects`). Append the lesson and
  commit, merge and push it immediately in its own small commit (fetch/rebase
  first); never leave the log uncommitted.
- Project-specific execution lessons go in that project's own workflow log
  when one exists, for example:
  `docs/workflow/lessons.md`

Use short entries with expected behavior, actual behavior, impact, fix or
follow-up, and status. Do not include raw prompts, transcripts, secrets,
credentials, large tool output, or per-run metrics: a line of test counts and
durations records what one run measured, not what the next run should do
differently.

End every entry with a `Promotion:` line, and close the cycle by acting on it -
either promote the lesson into the skill it affects and mark it
`promoted - <skill>, <section>`, or decide it earns no rule and mark it
`incident`. `pending` is for a lesson whose change you cannot make right now,
not a default. A log of lessons nobody promoted is how the review skills drifted
into contradicting each other for six weeks.

Record the review outcome in the final commit-ready summary.
