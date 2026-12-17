---
name: cross-agent-review-cycle
description: Use before committing an implementation slice when a configurable different-family reviewer should inspect the slice, or when coordinating fix/re-review cycles with Claude, Codex, or Pi that run only until returns diminish (no park, no owner question about rounds). Claude and Pi reviews use their supervised review harnesses.
---

# Cross-Agent Review Cycle

Before committing an implementation slice, a reviewer from a different model
family reviews it, and the slice is fixed and re-reviewed only until returns
diminish (**Review Until Diminishing Returns**). This skill is the single
source for that policy; the review harness skills (`codex-review-loop`,
`claude-review-loop`, `pi-review-loop`) own their mechanics. The incidents
behind these rules are in agent-stuff
`docs/archive/rule-history/cross-agent-review-cycle.md`.

## Reviewer selection

- Default to a different model family. An explicit user or brief choice
  overrides the default without asking again; record a same-family review as
  such. Never substitute a reviewer silently: if the requested reviewer or
  model is unavailable, report the blocker (alternatives: **Review Until
  Diminishing Returns**, blocked gate).
- `REVIEWER_AGENT` (`auto`, `claude`, `codex`, `pi`; the legacy `claude-plan`
  and `claude-no-tools` are aliases for `claude`) and `REVIEWER_MODEL` override
  the defaults. With `auto` or unset:
  - Claude-family implementer: `codex-review-loop`, `gpt-6.2-sol` at `high`.
  - Codex/GPT-family implementer, Pi included: `claude-review-loop` with
    `REVIEWER_MODEL="${REVIEWER_MODEL:-claude-opus-5-5}"` at `medium` (the
    harness default for that model).
- Claude-family reviews run only through `claude-review-loop`: no direct plan
  mode, tool-disabled mode, tmux wrapper or Bash allowlist, because the harness
  owns isolation, exact context, structured output, supervision and fail-closed
  verdicts.
- Pi reviews run only `openai-codex/gpt-6.2-sol` through `pi-review-loop`. That
  needs Pi's OpenAI Codex subscription login (`/login` → OpenAI Codex; a ChatGPT
  sign-in on the `openai` provider is a different provider). Without it the gate
  is blocked. Never ask Pi to run a Claude/Anthropic, local (Qwen, Ollama, LM
  Studio), OpenRouter or other model; no automatic model, provider or transport
  fallback.
- Daybreak (`codex-review-loop --cyber-access-program daybreak_blue`, which
  runs Daybreak on `gpt-6-sol` with `-c daybreak=true`) only for a security review of
  security-critical code that the user or coordinator explicitly requested.
  Never a default, never for an ordinary slice, and never a fallback when
  `gpt-6.2-sol` is unavailable or a normal review hits the cyber filter
  (`failure_kind` `cyber_policy`): that review is blocked and reported.
- No `--max-budget-usd`, `--dangerously-skip-permissions` or similar budget or
  permission-bypass flags on review commands; subscription use is not a per-run
  budget, and review needs no write access.

**Codex sandbox.** No review harness runs inside it: each confines its reviewer
with its own OS sandbox, the Codex sandbox refuses a nested one
(`sandbox-exec: sandbox_apply: Operation not permitted`), and a `claude` call
from there revokes the owner's Claude login. A Codex worker started by
`agent-run` commits and then runs the review relay:
`~/projects/agent-stuff/tools/agent-run/bin/agent-run review --repo <clone>
--base <start commit> --slice-id <id> [--baseline-ref <previous
baseline_commit>]`. It runs `claude-review-loop` (Opus 5.5, high) outside the
sandbox on a runner-owned snapshot of the commits, prints the output and exits
with its status; `--reviewer codex` (`codex-review-loop`) is the documented
same-family exception when the Claude reviewer cannot run. The runner fixes
model, effort and run directory, and only committed work is reviewed; every
other rule here applies unchanged. A Codex session without that runner has no
reviewer in the sandbox: its coordinator or clerk reviews outside it.

## Models and effort

Choose a model per role. Spend where a wrong answer compounds (the plan, the
first review verdict) and stay cheap where the work is mechanical.

| Role | Default | Step up when |
|------|---------|--------------|
| Orchestrator / plan | the session's own model | the design is open and a wrong shape costs a rewrite |
| Implementer | `gpt-6.2-sol` at `medium`, `sonnet` or `opus` | two consecutive rounds produced no working repair and the failure is reasoning, not missing context (raise effort first: **Effort escalation**) |
| Reviewer, first round | `claude-opus-5-5` (Claude) / `gpt-6.2-sol` (Codex, Pi) | never; this is already the primary reviewer |
| Reviewer, delta rounds | one tier below the primary is allowed | the round verifies a Critical repair, or the cheaper tier's findings cannot be adjudicated |
| Escalation model | `claude-fable-5-2` at `high`, only on a **Hard-case escalation** trigger | never; last step |
| Hard-problem implementer (Codex) | `gpt-6.3-astra` at `high`, for design or architecture, difficult implementations, a component that keeps producing new Criticals after the effort step, or a defect whose cause a real attempt did not find | never; next is **Hard-case escalation** |

- `REVIEWER_MODEL` is read by this skill. `ORCHESTRATOR_MODEL`,
  `IMPLEMENTER_MODEL`, `REVIEWER_MODEL_DELTA`, `ESCALATION_MODEL` and
  `ESCALATION_CONFIG_DIR` are conventions the driver applies when it builds
  commands; a campaign brief may set them.
- Top tiers (Claude Fable, Astra) are opt-in per run, chosen
  deliberately and recorded, never a resting default. Astra for a Codex
  implementer uses `codex exec -m gpt-6.3-astra -c model_reasoning_effort=high`
  or requests `--model gpt-6.3-astra --effort high` on `work run create`. The
  runner uses the work app's admitted values. Verify `codex model=gpt-6.3-astra
  effort=high` in the start log. The brief headers `codex-model: gpt-6.3-astra`
  and `codex-effort: high` supply settings omitted by the app. Astra never reviews.
- OpenAI model floor (owner 2026-11-18): no OpenAI model older than GPT-6.2 in
  any role. The harnesses refuse such ids before anything runs;
  `tools/model-floor` reports any left in active configuration. The one
  exception is the Daybreak model of `codex-review-loop` (Daybreak:
  `gpt-6-sol` with `-c daybreak=true`, only under a Daybreak
  `--cyber-access-program`; owner brief 2026-12-15), because no model from
  6.2 up serves Daybreak.
- Effort is a separate axis that follows the model generation, not the price:
  `gpt-6.2-sol` reviews at `high` (`medium` only on request) and implements at
  `medium`; Opus 5.5 reviews at `medium`, `high` only on request. Do not raise
  effort because a model is expensive, and a request for a stronger model does
  not change effort as well.
- A cheaper delta re-review is safe only on a scoped round (`--baseline-ref`
  for Claude/Pi/Codex harnesses, an explicit delta prompt otherwise); keep the
  primary reviewer for an unscoped whole-slice round.
- Record the model each role actually used from the invocation; a reviewer's
  self-reported identity is not evidence.

## Review Until Diminishing Returns

Owner rules of 2026-12-09 ("Ich werde bitte nie gefragt und es wird bitte nie
geparkt. Das mit dem parken ist eine Unsitte.") and 2026-12-10 ("review bis
sauber dauert zu lange.. nur bis diminishing returns.."): a slice is reviewed
before its commit and re-reviewed only while another round is worth what it
costs. The worker decides when the loop ends, never parks the slice and never
asks the owner. This holds in every review these skills drive, inside a
campaign or not. It replaces "review until clean" (2026-12-09 to 2026-12-10),
the older value-driven stopping rule, the 2-round park and every "ask before
another round" rule.

**Valid review.** One that completed with a parseable verdict from the selected
reviewer. Harness, tooling and lifecycle failures (exit `2`) reviewed nothing:
they are neither clean nor findings. Retry in a fresh run directory. If the
reviewer stays unavailable, use the alternative the brief or
`multi-agent-coordination` (**Quota pacing**, rule 5: Opus 5.5 high when Codex
ends `failure_kind` `quota`) names; with none, report the gate as blocked and
resume when the reviewer is back. A blocked gate pauses on tooling; it is never
a reason to park the slice or to ask the owner.

**Provider and stall failures: retry after 5, 15 and 45 minutes** (scout G
1209, bundle 8: one immediate retry hit the same provider outage again). A
review that ends exit `2` because of the provider or a stall (codex-review-loop
`failure_kind` `provider` or `stall`; pi-review-loop and claude-review-loop
`PROVIDER_ERROR` other than the quota guard, `STALLED` or `STALLED_RETRY`) is
retried in a fresh run directory after a wait of 5 minutes, then 15, then 45
(three retries, about an hour in all). A retry is due only while the clock
leaves room for the wait plus one whole review (`--review-deadline`) before
the end of your run: the `Clock:` line of the brief plus your time limit
(about 10 hours, `coordination/rules/common.md`). Wait without load: a shell
`sleep 300`, or, where your harness refuses a foreground sleep (Claude Code
does), a background `sleep 300` that notifies you or the `Monitor` tool with an
until-loop; never a polling loop. A quota failure
(`failure_kind` `quota`, the quota guard) does not wait; it takes its
alternative at once. After the third failed retry, or when the clock leaves
no room, the documented fallback above applies (the brief's alternative, else
a blocked gate). Every other exit `2` (an invalid invocation, an oversized
bundle, a crash) is fixed by its cause and retried once, without waiting.

**Clean.** A round is clean when no Critical or Warning of the whole gate is
unresolved, counting accepted findings of earlier rounds whose repair no round
has verified yet (a repair verified once stays verified). Resolved means:
fixed and verified by a re-review, rejected with evidence that disproves it, or
(only when pre-existing and outside the repair gate, never a Critical) deferred
as a follow-up item with a rationale. Judge this on the whole gate, never on one
round's report or exit code alone. A Suggestion-only round is clean once its
Suggestion dispositions are recorded: `claude-review-loop` reports it as
`SUGGESTIONS_ONLY` (exit `0`), `codex-review-loop` and `pi-review-loop` as
`ISSUES` (exit `1`) with only Suggestions, so read the severities. This is the
one definition wherever these skills say clean or not clean. A loop may end
before a round is clean.

**Behaviour finding.** A Critical or Warning the worker accepts as real
(**Judging findings**) that says the change does something wrong where it is
used: a wrong result, lost or corrupted data, a security or permission hole, a
crash or hang, a broken interface or operator workflow. Judge the normal-use
trigger and the impact before accepting the severity. Wording, coverage gaps,
style and Suggestions are minor.

The loop:

1. After every valid review, adjudicate each finding (**Judging findings**):
   reject a false one with evidence (an executed check, a cited line, a
   reproduction that does not fail; an opinion is not evidence); fix every
   behaviour finding. Reject a case outside intended use with one line naming
   the missing trigger, even if the reviewer called it Critical. Take a small
   cleanup for such an edge case only when it removes code or takes a few
   lines without new logic. Fix other minor findings when that takes a few
   lines, else decline them or note them as follow-ups or documented limits. Every rejection,
   declined finding and deferral gets a one-line rationale in the review
   summary. A Critical the worker accepts as real is fixed in the slice, never
   deferred or shipped.
2. Plan for at most two rounds: a whole-slice review, then a repair review
   when round 1 found a behaviour issue. A third round is due only when round
   2 found a behaviour issue you accept or when the latest repair introduces
   a migration, operator step or design change that needs its own review. A
   fourth or later round follows only an accepted Critical or a behaviour
   finding that survived a repair. With `--slice-id`, Codex and Pi require
   `--continue-after "#N: <normal-use trigger>"` and a recorded acceptance
   (`--verdicts accepted:N`) for a third round based on a finding. For a third
   round based on a new repair, give `--continue-after "new repair: <new behaviour>"`.
   For round 4 or later, name the finding with `--continue-after "#N: <one line>"`.
   The gate checks the ledger and exits `5` before running if the reason is
   absent or ineligible. A gate refusal ends the loop (step 3) when no
   qualifying reason exists. For required re-reviews, pass
   `--continue-after "rebase delta"` for a delta a rebase changed and
   `--continue-after "red gate repair"` for a repair after a red gate. Record each finding's verdict in the ledger with `--verdicts` or
   the `verdict` subcommand (codex-review-loop SKILL.md). A round that is due: static checks and the
   affected tests of the repair (**Tests**), then a fresh re-review of the
   repair delta, each round in its own new `mktemp -d` run directory. A round
   verifies a repair only when its bundle held it: after a scoped round that
   skipped, truncated or redacted the repair of a Critical, the round for
   that repair is still due. Run it with the baseline of the scoped round
   again with `--continue-after "coverage retry: <gap>"` when the harness
   gates rounds: the baseline the scoped round recorded already contains the repair.
3. Otherwise the loop ends: the round was clean, or returns have diminished.
   Run the static checks and the affected tests of what changed since that
   round (**Tests**). A behaviour finding repaired after the last round is
   verified by a regression test that fails without the repair. None of these
   last changes gets a re-review.
4. Not converging (a round 4 or later is due, or a confirmed exit `4` while
   another round is due): take the **Effort escalation** step and simplify the
   design instead of patching the next hole: replace the mechanism with an
   existing tool, accept a narrower input, refuse the unsupported case before
   any side effect, or move a separable part into a follow-up item. The slice
   still meets its acceptance criteria; anything cut is named in the report as
   not delivered, carried forward as a follow-up, and the slice is not reported
   complete for it. Then run the round.
5. Disputes are the worker's call. When the reviewer raises a rejected Critical
   or Warning again, weigh the evidence once more and decide; a **Hard-case
   escalation** call is optional. Record decision and reasoning in the review
   summary and the final report, and state the rejected finding with its
   evidence in the next round's context as a settled point to check, not
   re-argue. A finding rejected this way opens no further round.
6. Merge or commit only after the loop has ended (step 3).
7. Never park a slice over review rounds, and never ask the owner whether to run
   another round, to accept or defer a finding, or to settle a dispute; the
   coordinator and owner learn the outcome from the report.

Suggestions are value-driven: fix the cheap and aligned ones and those that
point at a plausible defect or missing regression, decline the rest with a short
rationale. A Suggestion never opens another round and never blocks the merge.
After each round, record in one line why another
round follows or why the loop ends. The report names the rounds with their
findings, after which round and why the loop ended, and every repair no round
verified.

**Exit `4`.** With `--slice-id` the harnesses keep a cross-round ledger and
return exit `4` when a required finding survived two repairs or the
Critical/Warning count has not fallen across two consecutive rounds. The ledger
counts raw findings, so exit `4` is **confirmed** only when, leaving out
findings rejected with evidence, an accepted Critical or Warning is still open
and one of the two signals holds for accepted findings. Exit `4` is handled
like exit `1`: step 2 decides whether another round follows, and after a
confirmed exit `4` that round starts with step 4. Exit `4` never means the
findings are resolved.

**B-class pre-action check** (`multi-agent-coordination`, **Decision
classes**): before a new deploy path, migration, shared-service change or
retirement, the same harnesses give a different-family reviewer with fresh
context the plan, the evidence and the recovery path as context files and ask
"why could this be wrong even if implemented correctly?". The loop applies
with one difference: the bar does not rise after round 3. A behaviour finding
here is a Critical or Warning about the live step or its recovery path; each
one changes the plan, and the changed plan is checked again. The live step
runs only after a round without one; from round 4 the plan gets simpler (a
smaller live step, an existing mechanism), and the round passes the round gate
with `--continue-after "pre-action check"`.

### Effort escalation

Escalate the implementer when, for one component of the slice: a second round
has behaviour findings in the same component as the first's; successive rounds
find new behaviour findings there instead of narrowing; a Critical survived one
repair; the implementer could not reproduce an accepted finding or its repair
did not make the reproduction pass; or a round 4 or later is due. Not for minor
findings or a local fix one re-review can close, and not because a model is
expensive.

- Step: Claude implementers `high` → `max`; Codex `gpt-6.2-sol` `medium` →
  `high`; a Codex implementer already at `high` whose component still produces
  new Criticals, or whose failure is a design question, moves to
  `gpt-6.3-astra` at `high`. Re-dispatch or resume with the instruction to find
  the root cause and treat the design as the finding (replace or simplify the
  mechanism rather than patch, and switch to a simpler design itself if new
  holes appear).
- An implementer with no step left simplifies the design itself; a
  **Hard-case escalation** may help when a trigger holds. The design choice
  never goes to the owner. Any other tier change stays a deliberate, recorded
  choice.
- Record the trigger and both levels in the review summary, and on the work
  item in a campaign. Rounds at the higher effort belong to the same slice; a
  redesign that replaces the mechanism may start a fresh `--slice-id` (record
  that). A coordinator may re-dispatch the slice at the higher effort with a
  changed design. None of this is an owner ask or a park.
- De-escalate at the slice boundary.
- Reviewer effort does not escalate: `codex-review-loop` already runs
  `gpt-6.2-sol` at `high`, the highest level its session-record check proves;
  `claude-review-loop` and `pi-review-loop` stay at their defaults or the
  campaign's value. For a Critical repair the lever is keeping the primary
  reviewer on the delta round.

### Hard-case escalation

A third role beside implementer and reviewer for tricky cases, not a second
reviewer and not a way to end a loop. Call it only on one of these triggers:

- **Dispute**: implementer and reviewer still disagree on a Critical or Warning
  after one exchange (the implementer rejected it with evidence, the next round
  stated that evidence as a verification goal, the reviewer raised it again).
- **Not converging**: a round 4 or later is due, or a confirmed exit `4`
  (ledger status `escalate`).
- **Hard problem**: two consecutive repairs of one finding failed and the
  failure is reasoning, not missing context; a design question has no clear
  answer in code, specs and brief; or a reproduced defect's cause is still not
  found after a real attempt. Take the **Effort escalation** step first when
  one is left.

Not for a finding with a workable repair, a Suggestion, a style or wording
dispute, a first failed repair, a failed review (exit `2`), missing context,
tooling or access, or anything one more ordinary round settles.

Write one caller-authored escalation file without secrets or raw transcripts:
the mode (arbitrate a dispute or solve a problem) and the question; the
reviewer's finding verbatim and the implementer's position; `file:line`
excerpts; what was tried and how it failed (after exit `4` also the surviving
findings and `convergence.reason`). Ask for evidence with `file:line` and no
edits. A dispute answer ends with `VERDICT: implementer`, `VERDICT: reviewer`
or `VERDICT: alternative`; a problem answer is a repair plan (cause, files,
change, the check that proves it).

Run it from the worktree in the foreground, read-only and without
customizations (the review harness's flags: no hooks, MCP servers, skills or
settings, three read tools, no edits or commands), on the owner's second
Claude account (`~/.claude-katharina`, a pool of its own again since
2026-12-09), so the escalation does not draw on the account doing the work.
`ESCALATION_CONFIG_DIR` may name another account: an empty value means the
main account. The token file follows the chosen account (main:
`~/.config/claude-main/oauth-token`, second: `~/.config/claude-katharina/oauth-token`,
any other directory: none unless `ESCALATION_TOKEN_FILE` names one; an empty
`ESCALATION_TOKEN_FILE` skips the token and uses the directory's login). The
command calls the real `claude`, not agent-run's token shim
(`<run dir>/shim/claude`, which would load the worker's own token), clears the
variables that would replace the login, and loads the chosen account's
long-lived token where it is readable (headless hosts cannot read the
keychain). `timeout` is coreutils (Homebrew on macOS).

```bash
escalation_model="${ESCALATION_MODEL:-claude-fable-5-2}"
claude_bin="$(PATH="$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '/shim$' | paste -sd: -)" command -v claude)"
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN
  cfg="${ESCALATION_CONFIG_DIR-$HOME/.claude-katharina}"
  case "$cfg" in
    "") tok_file="$HOME/.config/claude-main/oauth-token" ;;
    "$HOME/.claude-katharina") tok_file="$HOME/.config/claude-katharina/oauth-token" ;;
    *) tok_file="" ;;
  esac
  if [ -n "$cfg" ]; then export CLAUDE_CONFIG_DIR="$cfg"; else unset CLAUDE_CONFIG_DIR; fi
  tok="${ESCALATION_TOKEN_FILE-$tok_file}"
  if [ -n "$tok" ] && [ -r "$tok" ]; then
    export CLAUDE_CODE_OAUTH_TOKEN="$(tr -d '[:space:]' < "$tok")"
  fi
  exec timeout 1800 "$claude_bin" -p --model "$escalation_model" --effort high \
    --tools "Read,Grep,Glob" --safe-mode --setting-sources "" \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    --disable-slash-commands --no-session-persistence
) < "$escalation_file" > "$answer_file"
```
Read the cited lines, then follow the answer: `implementer` → reject the finding
with the answer's evidence (it no longer blocks the gate); `reviewer` → repair
it; `alternative` or a repair plan → the implementer applies it, and the primary
reviewer re-reviews that delta. Missing or non-holding evidence, or a dispute
answer without the verdict line, is a failed call: retry once, then treat the
model as unavailable.

The call is not a review (no ledger round, no `CLEAN`, no substitute for the
valid review the gate needs). One call per dispute or problem; it advises and
the worker decides (step 5), and it never decides a C-class matter
(`multi-agent-coordination`, **Decision classes**). No fallback: if the model or
account is unavailable or out of quota, the worker decides or simplifies itself.
The call never ends or pauses the loop, also not after exit `4`. Record it in
the review summary, and on the work item in a campaign: trigger, model and
effort from the invocation, account, verdict, what followed.

### Re-review scope containment

The first valid review may inspect the whole slice; its accepted findings then
become the frozen repair baseline. Scope Claude/Pi/Codex harness re-reviews with
`--baseline-ref` (the prompt alone does not hold the scope); for a prompt-only
reviewer state the scope and quote only the accepted findings. In every
re-review:

- verify the accepted prior findings and the repair delta, not a new
  whole-slice audit, unless the repair had broad, cross-cutting impact and the
  driver recorded why the whole slice reopens;
- classify each new finding as caused by the repair, directly coupled to the
  repaired path, or pre-existing/unrelated;
- expand the gate for every Critical, every Critical or Warning caused by or
  coupled to the repair, and any finding that invalidates the acceptance
  criteria, safety boundary, persisted evidence or claimed fix;
- defer other pre-existing or unrelated findings as follow-up items with a
  rationale (the worker decides; no owner acceptance; never a Critical);
- stop broad re-review when successive rounds keep finding unrelated concerns
  rather than regressions from the latest repair.

A targeted loop has converged when every item in the current gate (baseline plus
permitted expansions) is resolved and the delta introduces no Critical or
Warning regression; it need not remove every concern a fresh audit could find.
The loop may end before that (**Review Until Diminishing Returns**).

## Commit gate

Commit only when at least one valid review from the selected reviewer completed
and was adjudicated; the loop has ended (**Review Until Diminishing Returns**,
step 3: no round is due, so every accepted Critical was fixed and its repair
re-reviewed, and every other behaviour finding is fixed); a rebase that changed
reviewed code and a repair after a red gate had their own re-review; every
finding is fixed, rejected, declined
or deferred with its rationale; and the required checks (**Tests**) and docs
are complete. There is no other way through: no owner acceptance, no park.

## Tests

Authority: agent-stuff `coordination/rules/common.md`, "Test budget" and "Load
cap". In short:

- Before round 1, between rounds and before the merge, run the static checks (lint, types) and
  the affected tests: the test files of the touched code, of the code that uses
  it, and the edited test files. Report the commands and results before round
  1 in the review context when supported, otherwise in the handoff. Include
  checks the sandbox left open. After a failure rerun what failed.
- A whole suite, test directory or gate chain containing one runs only when the
  brief names that run (says to run it and names the suite, directory or
  command), or once before the merge when the effect cannot be narrowed (shared
  fixtures or conftest, test-runner or build configuration, dependency
  versions). A review round or the merge is no reason for more. "The gates" in
  a brief means the gate before the merge: static checks plus affected tests of
  the whole change (plus that suite where needed), green on the tree that gets
  pushed.
- A green gate run holds until the tree changes in something the gate can see;
  never test the same tree twice.
- Runs that may take over a minute go through `heavy-slot --` with time limits
  inside the slot (`heavy-slot -- timeout 3600 <command>`), long runs in the
  background, one heavy step at a time.
- Reviewers read: they run no tests, linters, builds or installs (the review sandbox refused most such runs), at most a stdlib-only reproduction under `timeout -k 10 110`, with paths relative to its copy (shared `REVIEWER_GUIDANCE`, since 2026-12-15); when only a run could settle a question it says so in the finding.
  Testing the change stays the implementer's job.

## Running a review

**Claude** (no tmux, no polling; in Claude Code start the harness with the
Bash tool's `run_in_background` and a `timeout` of at least 3600000 ms and wait
for the completion notification: a foreground call ends at the tool's 10-minute
limit):

```bash
reviewer_model="${REVIEWER_MODEL:-claude-opus-5-5}"
run_dir="$(mktemp -d -t claude-review.XXXXXX)"
slice_id="${SLICE_ID:-$(basename "$(dirname "$PWD")")-$(basename "$PWD")-$(git rev-parse --short HEAD 2>/dev/null || echo no-head)}"
python3 ~/projects/agent-stuff/codex/skills/claude-review-loop/bin/claude-review-loop \
  --repo "$PWD" --run-dir "$run_dir" --model "$reviewer_model" \
  --context-file "$prompt_file" --slice-id "$slice_id" --record-baseline
```

- `--slice-id` names the slice and is reused every round so the ledger computes
  convergence from the real round history. The default keys on the current
  commit (review rounds do not commit; it changes with the next slice). Not a
  branch name: every slice on a long-lived branch would inherit the previous
  slice's rounds. Set `SLICE_ID` when a slice spans commits.
- `--record-baseline` writes `baseline_commit` to `result.json`; pass it to the
  next round as `--baseline-ref "$baseline_commit"` (with `--record-baseline`
  again) so the bundle holds only the repair delta. Without it every round
  re-sends the whole slice.
- A delta round may use `REVIEWER_MODEL_DELTA` (one tier down), except when it
  verifies a Critical repair.
- Exit codes: `0` clean harness result (`SUGGESTIONS_ONLY` for
  `claude-review-loop`), `1` findings, `2` failed or invalid review, `3` lock
  contention, `4` findings plus non-convergence (**Exit `4`**). Read
  `$run_dir/result.json` when it exists; a scoped clean result still needs
  judgment about skips, truncations and redactions.
- A fresh `run_dir` for every attempt, retries after `1`, `2` or `3` included.
  A non-empty run directory (exit `2`) and lock contention (exit `3`) fail
  before the reviewer runs and create no result, so a stale `result.json`
  there is not the current attempt.
- Each harness admits ten concurrent reviews per user by default. On exit `3`,
  read the `meta.json` of the held slots under `--lock-dir`: a holder started
  with a lower `--max-concurrent` caps the pool until it ends. No sleep-and-retry
  loop; report the contention and its holder.
- Keep the harness defaults unless the user asked for another model or effort.

**Pi**: `python3 ~/projects/agent-stuff/claude/skills/pi-review-loop/bin/pi-review-loop
--repo "$PWD" --run-dir "$(mktemp -d)/pi-review" --model openai-codex/gpt-6.2-sol`,
waited for (in Claude Code: `run_in_background` with a timeout of at least
3600000 ms, as for Claude above), with the same `--slice-id`, `--record-baseline` and
`--baseline-ref` containment. Read that skill first (state access, failure
classification, the unsandboxed repository copy, retries); do not recreate its
preflight or lifecycle, use direct `pi -p`, sentinel polling or another
provider. Classify a failure by its cause: `EPERM`/`EACCES` on a Pi state lock
means local state access is blocked (not a logout), a DNS or connection error is
a network failure, a completed listing without the model is model availability;
only an actual authentication failure warrants a login repair. A failed
invocation is not a review result.

**Codex**: `codex-review-loop` (Claude implementers' default). It pins
`gpt-6.2-sol`, proves the model from Codex's session record, confines the
reviewer to a sandboxed copy at the reviewed state, owns the lifecycle and
returns the same result file and exit codes; Daybreak runs through it too. Only
an explicitly chosen other Codex review model at GPT-6.2 or newer (never Astra)
uses the tmux branch in [codex-tmux-branch.md](codex-tmux-branch.md).

Resolve relative links against the real skill source directory when this skill
is installed through a symlink.

### Review context

The `--context-file` of `claude-review-loop` and `codex-review-loop` is a
trusted, caller-authored region (Pi takes none). Put in only: the round label;
your intent, scope, requirements and non-goals; paths to relevant specs or docs;
summaries of your verification commands and results; prior findings restated as
concise verification goals (settled disputes with their evidence). Never paste
raw diffs, repository or status output, or verbatim reviewer output, and add no
severity, read-only, tool or output-format directives: the harness supplies the
repository evidence after its untrusted boundary and owns those policies. Give a
small-delta round the unchanged invariants it needs (a guard right above the
delta) instead of letting the reviewer guess.

Derive finding counts, cycle status and tool or delegation evidence from
`result.json`; keep accepted/fixed/rejected/deferred counts in your own cycle
summary, not in the review schema.

Build prompt files from quoted heredocs (`<<'EOF'`) whenever the body contains a
backtick at all: an unquoted delimiter runs a backticked identifier as a command
and corrupts the prompt. To interpolate a path, write a placeholder and
substitute it afterwards. Quote literal search patterns in single quotes for the
same reason, and never name a shell variable `status` (read-only in zsh; use
`review_exit`).

## Judging findings

A reviewer is a source of claims, not verdicts.

- Critical: fix before commit, or reject with evidence. Warning: fix, reject
  with evidence, or (pre-existing, outside the repair gate) defer with a
  rationale; a minor one may also be declined or noted as a documented limit.
  Minor findings and Suggestions: see **Review Until Diminishing Returns**.
  Never ask the owner.
- Execute the failure a finding claims before accepting it; reviewers report
  failures that do not occur and misread paths. Reject a false finding with the
  evidence instead of editing around it.
- Before promoting a reviewer-proposed invariant into a plan or docstring,
  trace the whole admission and retirement path; adopted wording tends to
  overgeneralize real behavior.
- Do not turn a prerequisite you invented into an authorization barrier; a
  routine change needs truthful recovery evidence, not a new gate.

Evidence a repair offers:

- Drive an error-boundary regression through the production caller chain; a
  helper-only test passes even when production stops calling the helper.
- A regression that also passes on the pre-repair code is preservation
  evidence, not a reproduction: run it on the old code and require it to fail,
  and assert that an injected fault actually executed.
- A mutation result counts only when the unmutated tree builds and passes in
  the same run.
- When successive rounds find new defects in one component, the design is the
  finding: simplify it yourself (**Effort escalation**, step 4) instead of
  patching a fourth time. Never park and never ask the owner instead.
- Review a repair delta as a change of its own; repairs written against a
  narrowed view are where the last review's blind spot lives.
- Update the backlog or work item as soon as implementation validation passes,
  so no round is spent reporting stale backlog text.

## Supervising a noninteractive implementer

The harnesses supervise the reviewer; an implementer driven noninteractively in
the same loop needs its own guard.

- Wrap every noninteractive implementer call in `timeout` with a hard cap; a
  foreground tool cap is no stall detector, since moving the call to the
  background removes it.
- Judge progress by new or modified files, not process liveness; a wedged agent
  keeps its process. No output and no file writes is a failure; say so instead
  of reporting the slice in flight.
- `pi --print` sometimes never exits and buffers its summary until the end, so
  an empty log proves nothing. The working tree is the evidence: a missing
  report means unverified, not finished and not empty. Read the diff, run the
  static checks and affected tests, and use a fresh bounded session only for
  what is genuinely missing. Kill the orphan (its exact PID) before starting
  anything else.
- Re-run the implementer's claimed verification even when a report arrives;
  that re-run is the gate of the integrated state (**Tests**), not a suite and
  not once per round. Verify claimed edits in the code, not the report.
- With several workers on one slice, stop them all and let edits settle before
  collecting the check you quote as evidence.
- When a worker edits tests, compare what each assertion can still detect, not
  whether the suite passes; a weaker assertion reads as an ordinary refactor.

## Learning logs

After a review cycle or a workflow failure that went differently than expected
(goal prompt, review loop, validation, model pairing, orchestration, backlog
shape), record a summary-safe lesson:

- reusable agent or process lessons in agent-stuff `docs/review-cycle-log.md`,
  edited in a fresh agent-stuff worktree under `~/workspaces` (not
  `~/projects`), committed, merged and pushed at once in its own small commit
  (fetch and rebase first); never leave the log uncommitted;
- project-specific lessons in that project's workflow log, e.g.
  `docs/workflow/lessons.md`.

Short entries: expected, actual, impact, fix or follow-up, status. No raw
prompts, transcripts, secrets, credentials, large output or per-run metrics.
End each with a `Promotion:` line and act on it: promote the lesson into the
affected skill and mark it `promoted - <skill>, <section>`, or mark it
`incident` when it earns no rule; `pending` only for a change you cannot make
now. Unpromoted lessons let the review skills drift into contradiction.

Record the review outcome in the final commit-ready summary.
