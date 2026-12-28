---
name: implement-handoff
description: Use when the user asks for a prompt for a second agent to implement a change, feature, refactoring slice, or bugfix. Generate a self-contained, context-specific implementation prompt based on the current worktree, requested target, session context, and relevant specs or documentation already known in context.
---

# Implement Handoff

Generate a self-contained implementation prompt for a fresh Codex or CLI
coding-agent session: a concrete handoff, not a generic coding template. Use it
for requests like "write me a prompt for a second agent to implement this",
"handoff to implementer", "draft an implementation prompt", or "prepare a
second-agent prompt for the next slice".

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

1. Inspect the repo and session context: `git status --short`, `git diff
   --stat`, targeted reads of files named by the user, prior review findings or
   agreed follow-ups from the session, and discoverable planning docs, specs,
   ADRs, backlog files, release notes or design docs that define the work.
2. Determine scope in this order: the user's explicit ask; prior session
   findings, decisions, review feedback or agreed follow-ups; project-local
   instructions, specs, design docs, ADRs, backlog items, terminology docs,
   release notes or companion-repo docs known or discoverable from the repo;
   the current diff as evidence and for locating code and collateral impact.
   If it is materially unclear which context defines the target, ask the user
   one concise question instead of silently narrowing scope.
3. Load the minimum context: `AGENTS.md`, the docs that define the slice, the
   primary files, prior findings or acceptance conditions, and, when the repo
   documents them, workflow-capture or review expectations, the named backlog
   slice, deferred boundaries and session-slug guidance.
4. When the repo documents summary-safe session reflection and the task is
   planning-heavy, workflow-, model- or provider-related, backlog grooming or
   boundary selection, read existing lessons first with read-only commands such
   as `uv run pipy-session reflect --json` or `uv run pipy-session search
   <topic> --json`. Use only metadata, event summaries and Markdown summaries;
   no raw transcripts, prompts, tool output, secrets, credentials or sensitive
   personal data go into the prompt.
5. Output the prompt in one fenced `text` block with absolute paths, including
   facts the session already established (tests run, findings, risks). Return
   only the prompt unless asked otherwise. If the scope stays ambiguous, say so
   briefly and draft the best prompt from the observable context.

## What the prompt contains

The template below shows the shape. Beyond it:

- Concrete, absolute file paths over package descriptions; no large code
  blocks or file contents; under 400 lines.
- Project instructions, planning docs, feature files, release notes or specs
  known from the session or repo guidance, even when outside the diff or the
  repo.
- Failed approaches whenever the session has them (omitting them wastes the
  next agent's time), and key decisions not to re-debate.
- Each review finding or acceptance condition listed explicitly, carried
  exactly instead of re-derived from the diff.
- Instructions to inspect the actual code before choosing a design, to make
  code changes rather than stop at analysis, to stay in the requested slice
  (named backlog slice, acceptance conditions, deferred boundaries, explicit
  out-of-scope work; a refactoring slice stays that slice), to add or update
  tests (name the existing test modules to read first when tests are
  central), and to update docs or release notes when behavior, workflow or
  usage changes.
- Tasks ordered by dependency.
- When the repo records workflow or session events: summary-safe capture (or
  a report of it), relevant session-learning lessons, and a descriptive
  session slug.

## Prompt Template

Omit sections that do not apply, but never `Goal`, `Required Reading`,
`Acceptance Criteria` or `Implementer Report Contract`.

```text
You are implementing the work described below. This is an implementation task, not a review task. Read this context before writing code, and inspect the actual code before choosing an approach or design.

[Implementation-only worker wording; replace with installed-harness authorization when the user explicitly assigns end-to-end review ownership.]
Do not invoke any coding agent or reviewer command: no `pi`, `claude`, `codex`, no yolo wrappers, no review-loop harness, no review skill. Review is orchestrated separately and independently. If you believe this work needs review, say so in your report; a verdict you produce yourself does not count and will be discarded.

## Goal

[What to build or change and why. The scope and why it is the scope now.]

## Required Reading

- /absolute/path/to/AGENTS.md - project instructions
- /absolute/path/to/file.ts - existing interface or pattern to follow
- /absolute/path/to/file.test.ts - existing tests that must keep passing

## Constraints

[What must not change: API contracts, backward compatibility, performance budgets, dependency limits.]

## Out Of Scope

[Work not to do in this slice, including deferred boundaries from project docs or prior decisions.]

## Failed Approaches - Do Not Repeat

1. [Approach] - [what was tried]. Failed because: [specific reason].

## Key Decisions

| Decision | Chosen approach | Rationale |
| --- | --- | --- |

## Tasks

1. [ ] [Specific task, in dependency order, scoped to the slice]

## Review Feedback To Address

- [file:line] - [review finding or required fix]

## Acceptance Criteria

1. [Specific requirement]

## Independent Review Ownership and Status

[Role, loop, reviewer/model/effort, cumulative finding state and pending checks, per "Review and test rules" above. Passing tests are not independent review.]

## Verification

- `command` - [expected result]

Run the static checks and the affected tests (test files of the touched code, of code that uses it, and edited test files). Run a whole suite only if named here or if the effect cannot be narrowed (shared fixtures/conftest, test-runner or build configuration, dependency versions). A green run holds until the tree changes; runs over about a minute go through `heavy-slot --`.

Update docs or release notes when behavior, workflow or user-facing usage changes; missing or stale docs mean incomplete work.

[If the repo documents workflow-learning or session capture: record summary-safe events through its capture commands (or list them in the report), with a descriptive session slug, the implementer role/model, workflow evaluations for meaningful process decisions, material subagent use and review-outcome mapping. No prompts, transcripts, tool output, secrets, credentials or sensitive personal data.]

If something is unclear, investigate the code and docs and decide on the evidence; state the decision and its reasoning in your report. Ask only when the answer cannot come from the code, the docs or this prompt.

## Implementer Report Contract

1. Files changed - modified, added, deleted.
2. Documentation - doc/release-note files changed, or that none were needed.
3. Tests - which ran, with results.
4. Completeness - complete or partial.
5. Out of scope - what was intentionally left out.
6. Workflow capture - events recorded, or that none were needed.
7. Summary - what was implemented.
8. Follow-up risks - remaining risks, cleanup, next best action.
9. Independent review - status, scope/revision, cumulative outstanding findings and dispositions, pending checks, review owner; passing tests do not establish review completion.
```
