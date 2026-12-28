---
name: handoff-impl
description: This skill should be used when the user asks to "create an implementation handoff", "generate an implementation prompt", "hand off for implementation", "prepare implementation context", says "/handoff-impl", or wants to generate a prompt they can paste into another Claude Code session to perform implementation work.
---

# Implementation Handoff Prompt Generator

Generate a self-contained implementation prompt for a fresh Claude Code
session that has no access to this conversation: a feature, a bugfix, or
review feedback to address. Generate only the prompt unless the user
explicitly asks you to do the work. Use it after planning work a second agent
will implement, after a review cycle to hand off its TODOs, or to delegate a
well-defined piece of work.

## Review and test rules the prompt carries

The receiving session may not load skills, so the prompt states these once.
Their source is [cross-agent-review-cycle](../../../codex/skills/cross-agent-review-cycle/SKILL.md)
(resolve installed symlinks first) and agent-stuff `coordination/rules/common.md`
("Test budget").

- **Role.** By default the receiver is an implementation-only worker: the
  independent driver runs reviews, so the prompt bans agent and reviewer
  commands and discards self-produced verdicts. Only when the user explicitly
  assigns end-to-end ownership does the prompt allow the installed review
  harnesses instead (self-review stays distinct from independent review).
  Never grant extra implementers or unrelated external actions implicitly.
- **Loop.** The review runs only until returns diminish
  (`cross-agent-review-cycle`, **Review Until Diminishing Returns**). Repair each accepted behaviour finding from normal use. Plan for at most two
  rounds. A third requires an accepted behaviour issue from round 2 or a repair
  introducing behaviour needing review. Reject edge cases outside intended
  use with one line of rationale. A round 4
  or later needs an accepted Critical or a behaviour finding that survived a
  repair, and starts with raised effort and a simpler design instead of a
  patch (the acceptance criteria still hold). No parking, no owner question
  about review rounds; the driver decides disputed findings on the evidence
  with recorded reasoning; merge when the loop has ended. Never
  write a fixed round, cycle or retry count into the prompt, even when the
  target repo's AGENTS.md or CLAUDE.md states one (an agent that reaches it
  needs an interactive rescue); point such a cap out to the user instead.
- **Repair or resumed work.** Carry each accepted finding's severity, status,
  evidence and disposition, the reviewed revision or snapshot, the repair
  delta, unchanged invariants, the required reviewer/model/effort and pending
  checks. Re-review stays on that frozen baseline plus the delta (canonical
  expansion rules); unrelated discoveries are not repaired recursively.
- **Reviewer.** Default to `claude-review-loop` with `claude-opus-5-6` at high
  effort for every implementer, Claude included. If it is unavailable and a
  second attempt fails too, use `codex-review-loop` with `gpt-6.3-astra` at high.
  Only Codex workers under agent-run use the relay (`--reviewer claude`,
  fallback `--reviewer codex`).
  Without a relay, a sandboxed Codex session leaves review to its
  coordinator or clerk outside the sandbox. Only drivers outside the
  Codex sandbox use the standalone harness.
  Carry explicit owner choices unchanged.
  Pi reviews, only on request, use `openai-codex/gpt-6.2-sol` through
  `pi-review-loop`. If both default reviewers, or one the owner chose
  explicitly, are unavailable, report the blocked gate without another
  substitution. A finding is never settled by switching the reviewer.
  Failed attempts do not count as reviews.
- **Status.** Implementation verification is reported separately from review
  status: not run, blocked/invalid, completed with findings, advisory closure,
  or clean within stated scope. Earlier open Critical/Warning findings survive
  a narrower clean review; a failed review is not a review; unresolved findings
  and advisory closure are never `CLEAN`. The commit gate opens when the loop
  has ended, with a clean round or with diminished returns (no owner
  acceptance or override). An implementation-only worker
  reports readiness for the driver, not a verdict.
- **Tests.** Static checks and the affected tests (test files of the touched
  code, of the code that uses it, and edited test files), while implementing,
  between rounds and before the merge. A whole suite only when the prompt
  names that run or the effect cannot be narrowed (shared fixtures or conftest,
  test-runner or build configuration, dependency versions). A green run holds
  until the tree changes; runs over about a minute go through `heavy-slot --`.

## Workflow

1. **Inspect the current state**: `git status --short`, `git diff --stat`,
   targeted reads of named files, prior findings or agreed follow-ups from the
   session, and the specs or design docs that define the work.
2. **Verify every concrete fact you will write down**; session memory is not
   evidence, and the receiver cannot tell an asserted number from a measured
   one:
   - `test -d` every worktree, directory and file the prompt names; say
     whether a path exists or must be created.
   - Where a ledger or workspace list holds a similar name
     (`workspaces/merge-frontend` beside `workspaces/ws-merge-frontend`), say
     which is which and that the other is claimed.
   - Measure test and size baselines on the branch the agent starts from
     (usually `origin/main`), not from your last run; stale counts become
     phantom regressions.
   - Open referenced artifact directories and confirm they hold what you say.
   - Check that a step copied from a decision record or plan is implementable
     against the current code, and say what to do if it measures impossible.
3. **Determine scope** in this order: the user's explicit ask; prior session
   findings, decisions, review feedback or agreed follow-ups; specs, design
   docs, ADRs, backlog items or companion-repo docs already known; the current
   diff as evidence and for locating code and collateral impact. If it is
   materially unclear what defines the target, ask the user one concise
   question. If review TODOs look materially incomplete or contradictory,
   confirm with the user first.
4. **Load the minimum context**: the project's `CLAUDE.md` or `AGENTS.md`,
   the docs that define the slice, the primary files, prior findings or
   acceptance conditions, and the named backlog slice, deferred boundaries and
   workflow-capture expectations when the repo documents them.
5. **Output** the prompt in one fenced ` ```text ` block, and tell the user to
   paste it into a fresh Claude Code session. Return only the prompt unless
   asked otherwise.

## What the prompt contains

The template below shows the shape. Beyond it:

- Absolute paths; no large code blocks or file contents (the agent reads
  files itself); under 400 lines.
- Required reading, constraints and acceptance criteria always; never a bare
  "implement X". Required reading includes docs, specs or feature files known
  from the session even when they are not in the diff.
- Failed approaches whenever the session has them (omitting them wastes the
  next agent's time), and key decisions not to re-debate.
- Review TODOs quoted per finding, not summarized; for follow-up work the
  exact findings or acceptance conditions, not scope re-derived from the diff.
- Instructions to inspect the actual code before choosing a design, to make
  code changes rather than stop at analysis, to stay in the requested slice
  (carry the named backlog slice, acceptance conditions and deferred
  boundaries; a refactoring slice stays that slice), to add or update tests
  (name the existing test modules to read first when tests are central), and
  to update docs and release notes when behavior, workflow or usage changes.
- Tasks ordered by dependency.
- Known session facts (tests run, findings, risks) and a verified starting
  state.
- For work landing as a series of slices: a cumulative review of the whole
  branch once the series is complete, by the review owner, with the
  merge-base and integration acceptance criteria named, in addition to the
  per-slice reviews (slices that pass individually can combine into a defect,
  e.g. one captures state a later one replaces wholesale). Repair re-reviews
  stay scoped within each gate.
- When the target repo records workflow or session events: summary-safe
  capture (or a report of it) and a descriptive session slug.

## Prompt Template

Omit sections that do not apply, but never **Goal**, **Required Reading**,
**Acceptance Criteria** or **Implementer Report Contract**.

```text
You are implementing the work described below. This is an implementation task, not a review task. Read this context before writing code, and inspect the actual code before choosing an approach or design.

[Implementation-only worker wording; replace with installed-harness authorization when the user explicitly assigns end-to-end review ownership.]
Do not invoke any coding agent or reviewer command: no `pi`, `claude`, `codex`, no yolo wrappers, no review-loop harness, no review skill. Review is orchestrated separately and independently. If you believe this work needs review, say so in your report; a verdict you produce yourself does not count and will be discarded.

## Goal

[What to build or change and why (user story, bug report, review feedback). The scope and why it is the scope now.]

## Starting State (verified, not remembered)

- Branch and commit to start from: `<branch>` at `<sha>`
- Test baseline on that commit: `<N> passed, <M> skipped` (command: `<cmd>`)
- Gate/limit figures on that commit, if the work touches them
- Worktree path: `<path>` (exists / you must create it)
- Named artifact directories and what they actually contain

If your first run disagrees with a number above, say so before implementing and find out which tree is right; one of us is looking at a different tree.

## Required Reading

- `/path/to/CLAUDE.md` - project conventions
- `/path/to/file.ts` - interface this implementation must conform to
- `/path/to/tests/file.test.ts` - existing tests that must keep passing

## Constraints

[What must not change: public API, dependencies, backward compatibility, ...]

## Failed Approaches (do not repeat)

1. **[Approach]** - [what was tried]. Failed because: [specific reason].

## Key Decisions

| Decision | Chosen approach | Rationale |
|----------|----------------|-----------|

## Tasks

1. [ ] [Specific task, in dependency order, scoped to the slice]

## Review Feedback to Address

- **[file:line]**: "[quoted review comment]" -> [what to do]

## Independent Review Ownership and Status

[Role, loop, reviewer/model/effort, cumulative finding state and pending checks, per "Review and test rules" above. Passing tests are not independent review.]

## Acceptance Criteria

1. All tasks above are done
2. [Specific functional requirement]

Verify with the static checks and the affected tests (test files of the touched code, of code that uses it, and edited test files): [exact commands]. Run a whole suite only if named here or if the effect cannot be narrowed (shared fixtures/conftest, test-runner or build configuration, dependency versions). A green run holds until the tree changes; runs over about a minute go through `heavy-slot --`.

Update documentation and release notes when behavior, workflow or user-facing usage changes; missing or stale docs mean incomplete work.

[If the repo documents workflow-learning or session capture: record summary-safe events through its capture commands (or list them in the report), with a descriptive session slug, the implementer role/model, workflow evaluations for meaningful process decisions, material subagent use and review-outcome mapping. No prompts, transcripts, tool output, secrets, credentials or sensitive personal data.]

If something is unclear, investigate the code and docs and decide on the evidence; state the decision and its reasoning in your report. Ask only when the answer cannot come from the code, the docs or this prompt.

## Implementer Report Contract

1. **Files changed** - modified, added, deleted
2. **Documentation** - doc/release-note files changed, or that none were needed
3. **Tests** - which ran, with results
4. **Completeness** - complete or partial
5. **Out of scope** - what was intentionally left out
6. **Workflow capture** - events recorded, or that none were needed
7. **Summary** - what was implemented
8. **Follow-up risks** - remaining risks, cleanup, next best action
9. **Independent review** - status, scope/revision, cumulative outstanding findings and dispositions, pending checks, review owner; passing tests do not establish review completion
```
