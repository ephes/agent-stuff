---
name: handoff-impl
description: This skill should be used when the user asks to "create an implementation handoff", "generate an implementation prompt", "hand off for implementation", "prepare implementation context", says "/handoff-impl", or wants to generate a prompt they can paste into another Claude Code session to perform implementation work.
---

# Implementation Handoff Prompt Generator

## Overview

Generate a self-contained implementation prompt that can be pasted into a fresh Claude Code CLI session. The receiving agent gets all the context it needs to implement a feature, fix a bug, or address review feedback without access to the original conversation.

Do not perform the implementation — only generate the prompt unless the user explicitly asks otherwise.

## When To Use

- After planning or designing work that a second agent will implement.
- After a review cycle: to hand off review TODOs to an implementing agent.
- When the user wants to delegate a well-defined piece of work to a fresh session.

## Review ownership in generated handoffs

Read the canonical [cross-agent-review-cycle](../../../codex/skills/cross-agent-review-cycle/SKILL.md)
when drafting (resolve installed symlinks first). Carry review expectations into
every handoff, not only when the target repo documents them. Preserve the user's
chosen role: by default this is an implementation-only worker and the independent
driver runs reviews; when the user explicitly assigns end-to-end ownership,
replace the blanket reviewer-command ban with permission to invoke the installed
review harnesses, while keeping self-review distinct from independent review.
Never grant extra implementers or unrelated external actions implicitly.

Include this review contract in the prompt and report requirements:

- The driver follows the canonical **Review Until Clean** loop: repair
  accepted findings, rerun required checks, and obtain fresh independent scoped
  re-review until the last round is clean (no Critical/Warning left that is
  neither fixed and verified by a re-review nor rejected with evidence that
  disproves it; only a pre-existing finding outside the repair gate may be
  deferred as a follow-up item;
  a Suggestion-only round with recorded dispositions is clean, a literal
  `CLEAN` verdict is not required). No round cap, no parking, no owner question
  about review rounds; from round 4 without convergence, raise effort and
  simplify the design instead of patching (the slice still meets its
  acceptance criteria); the driver decides disputed findings on the evidence
  with recorded reasoning; merge only after a clean last round.
  Unresolved findings and advisory closure must never be called `CLEAN`;
  failed/invalid reviews are not completed reviews.
- For repair/resumed work, carry the accepted findings' severity, status,
  evidence and disposition, reviewed revision/snapshot, repair delta, unchanged
  invariants, required reviewer/model/effort, and pending checks. Freeze the
  accepted baseline and contain re-review to it plus the repair delta under the
  canonical expansion rules; do not recursively repair unrelated discoveries.
- The driver follows canonical different-family reviewer selection: Claude
  implementers default to Codex `gpt-6.2-sol` at high reasoning through
  `codex-review-loop` (medium only on the owner's request); Codex/Pi
  implementers default to Claude. Name the reviewer, model and effort in the
  generated prompt. Use installed harnesses (Claude Opus 5.5,
  `claude-opus-5-5`, medium; Pi only `openai-codex/gpt-6.2-sol`) and fail closed
  on an unavailable required reviewer/model/authentication, without fallback.
  Carry explicit owner choices instead of silently changing model or effort.
- Report implementation verification separately from independent review status:
  not run, blocked/invalid, completed with findings, advisory closure, or clean
  within stated scope. Preserve outstanding Critical/Warning findings across
  narrower clean reviews. Nothing but a clean last round releases the commit
  gate; there is no owner acceptance or override path for an open Critical or
  Warning, and the loop continues instead.
  An implementation-only worker reports readiness for the driver, not a verdict.

## Workflow

### Step 1 — Inspect Current State

Before drafting the prompt, inspect the current repo context and session context:
- `git status --short`
- `git diff --stat`
- Targeted reads of files named by the user
- Prior review findings or agreed follow-up tasks already established in the session
- Local specs or design docs that define the requested work

**Verify every concrete fact before writing it down. Session memory is not
evidence.** A receiving agent cannot tell an asserted number from a measured
one, and spends real time reconciling a wrong one against reality:

- **Paths**: `test -d` every worktree, directory and file the prompt names. A
  path that existed in your session may not exist on the receiving machine, and
  one you are about to tell an agent to create is a different instruction from
  one you claim is already there.
- **Similar names**: when a coordination ledger or workspace list holds a name
  close to the one you mean (`workspaces/merge-frontend` beside
  `workspaces/ws-merge-frontend`), say which is which and that the other is
  claimed. A careless read collides with another agent.
- **Test and size baselines**: measure them on the branch the agent will start
  from, usually `origin/main`, not from your session's last run. A stale count
  turns into phantom new tests or phantom regressions the agent then chases.
- **Referenced artifact directories**: open them and confirm they hold what you
  say. A directory of LOC baselines is not a directory of request-load
  baselines, and the difference only surfaces when the agent needs the data.
- **Steps copied out of a decision record or plan**: check the step is
  implementable against the current code before repeating it as an instruction.
  A recorded decision can be wrong; say what the agent should do if it measures
  the step to be impossible, rather than leaving it to guess whether to obey.

### Step 2 — Determine Implementation Scope

Use this source-of-truth order:
1. **The user's explicit ask** — always takes priority
2. **Prior session findings, decisions, review feedback, or agreed follow-up tasks**
3. **Relevant specs, design docs, ADRs, backlog items, or companion-repo docs** already known in context
4. **The current diff and worktree** — as evidence, code-location discovery, and collateral-impact detection

If it is materially unclear which context defines the implementation target, ask the user a concise question instead of guessing.

### Step 3 — Load Minimum Relevant Context

Usually include:
- `CLAUDE.md` or `AGENTS.md` from the project
- The concrete specs or docs that define the requested slice
- The primary files to inspect first
- Prior findings or acceptance conditions that this implementation must satisfy
- The current named backlog slice, explicit deferred boundaries, and workflow-capture expectations when the repo documents them

### Step 4 — Generate the Prompt

Produce the prompt inside a single fenced code block (` ```text `) so the user can copy it directly. Follow the template below.

If the current session already established useful facts (tests run, review findings, known risks), include them.

### Step 5 — Present to User

Output the prompt and tell the user to paste it into a fresh Claude Code session. If the prompt is for review feedback and the TODOs appear materially incomplete or contradictory, confirm with the user before generating.

## Generated Prompt Must Include

- a one-line implementation task statement
- an explicit statement that this is an implementation task, not a review task
- explicit review ownership and the review contract above; for an
  implementation-only worker, ban agent/reviewer commands and discard self-
  produced verdicts; adapt that ban only for explicit end-to-end authorization
- a short statement of the implementation scope and why that is the scope now
- the primary repo or subdirectory scope
- context files or docs to load first
- primary files to inspect first
- explicit constraints or boundaries
- failed approaches when they exist in session context
- key decisions that should not be re-debated
- the intended slice or feature goal
- an ordered task breakdown when the work benefits from it
- any prior review findings or acceptance conditions that define the slice
- concrete implementation expectations
- exact verification commands when they are known
- documentation and release-note expectations when behavior, workflow, or user-facing usage changed
- review-cycle expectations and ownership in every prompt; workflow capture
  when the target repo documents it.
  Never put a fixed review round, cycle, or retry count in the prompt, even when
  the target repo's AGENTS.md or CLAUDE.md states one: say to continue fix/re-review
  cycles until the last round is clean under `cross-agent-review-cycle`
  (**Review Until Clean**: no round cap, no parking, no owner question about
  rounds). A cap the
  next agent reaches forces an interactive rescue. If the repo documents a cap,
  point it out to the user instead of copying it.
- a suggested descriptive session slug when the target repo records session or workflow events and the task has a clear name
- a verified starting state: the branch and commit to start from, the test
  count and any size/limit gate figures measured there, and the paths confirmed
  to exist
- for work that lands as a series of slices, an instruction to review the batch
  as a whole in addition to reviewing each slice
- an implementer report contract

Unless the user asks for something else, return only the implementation prompt.

## Prompt Template

The generated prompt MUST follow this structure. Adapt section content to the actual context — omit sections that don't apply, but never omit **Goal**, **Required Reading**, **Acceptance Criteria**, or **Implementer Report Contract**.

```text
You are implementing the work described below. This is an implementation task, not a review task. Read this context carefully before writing any code. Inspect the actual code before choosing an approach or design.

[Implementation-only worker wording; replace with installed-harness authorization when the user explicitly assigns end-to-end review ownership.]
Do not invoke any coding agent or reviewer command — no `pi`, `claude`, `codex`, no yolo wrappers, no review-loop harness, no review skill. Review is orchestrated separately and independently. If you believe this work needs review, say so in your report and stop; a verdict you produce yourself does not count and will be discarded.

## Goal

[Clear description of what to build/change and why. Include motivation — user story, bug report, review feedback, etc. State the scope explicitly and why that is the scope now.]

## Starting State — verified, not remembered

Everything here was checked against the repository, not recalled:

- Branch and commit to start from: `<branch>` at `<sha>`
- Test baseline on that commit: `<N> passed, <M> skipped` (command: `<cmd>`)
- Gate/limit figures on that commit, if the work touches them
- Worktree path: `<path>` — **exists** / **you must create it**
- Named artifact directories and what they actually contain

If your first run disagrees with any number above, stop and say so before
implementing: one of us is looking at a different tree, and finding out later
costs more than asking now.

## Required Reading

Study these files before starting. They contain patterns, interfaces, and context the implementation must align with.

- `/path/to/CLAUDE.md` — Project conventions and rules
- `/path/to/file.ts` — Contains the interface this implementation must conform to
- `/path/to/existing.ts` — Reference implementation following the same pattern
- `/path/to/tests/file.test.ts` — Existing tests that must continue to pass

## Constraints

[What must NOT change. Hard boundaries:]
- Do not modify the public API of X
- Do not add new dependencies
- Must maintain backward compatibility with Y
- [etc.]

## Failed Approaches — Do NOT Repeat

[What was already tried and why it didn't work. Include enough detail so the agent doesn't retry these:]

1. **[Approach name]** — [What was tried]. Failed because: [specific reason].
2. **[Approach name]** — [What was tried]. Failed because: [specific reason].

## Key Decisions

[Decisions already made. The implementing agent should follow these, not re-debate:]

| Decision | Chosen approach | Rationale |
|----------|----------------|-----------|
| [topic]  | [choice]       | [why]     |

## Tasks

Implement in this order. Keep changes scoped to the requested slice.

1. [ ] [Specific, actionable task with clear scope]
2. [ ] [Next task]
3. [ ] [etc.]

## Review Feedback to Address

[If applicable: specific review comments to address. Quote the reviewer's comment and note any clarifications.]

- **[file:line]**: "[Review comment]" → [What to do about it]
- **[file:line]**: "[Review comment]" → [What to do about it]

[If this is not addressing review feedback, omit this section.]

## Independent Review Ownership and Status

[Carry the review contract above, the driver/worker role, canonical policy path, and known cumulative finding state. Do not treat passing tests as independent review.]

## Acceptance Criteria

The implementation is complete when:

1. All tasks above are done
2. [Specific functional requirement]
3. [Specific functional requirement]

Verify with:
- `npm test` — all tests pass
- `npm run lint` — no new warnings
- `npm run typecheck` — clean
- [any manual verification steps]

Update documentation and release notes when the change affects behavior, workflow, or user-facing usage. Treat missing or stale docs as incomplete work.

If this repo documents workflow-learning or session-capture requirements, record summary-safe events through the project's documented capture commands, or list them in the report when direct recording is not available. Prefer a descriptive session slug over a generic wrapper/default slug when the recorder allows it. For implementation work, include the implementer role/model when known, useful workflow evaluations for meaningful process decisions, subagent usage when material, and review-outcome mapping after review cycles when applicable. Do not include prompts, transcript bodies, tool output, secrets, credentials, or sensitive personal data.

If anything in this context is unclear or you need additional information to proceed, ask before implementing. Do not guess at requirements or constraints.

## Implementer Report Contract

When done, report:
1. **Files changed** — list of modified, added, or deleted files
2. **Documentation** — which docs or release-note files changed, or an explicit statement that no doc changes were needed
3. **Tests** — which tests ran and their results
4. **Completeness** — whether the requested slice is complete or partial
5. **Out of scope** — what was intentionally left out
6. **Workflow capture** — summary-safe workflow/session events recorded or an explicit statement that none were needed
7. **Summary** — concise explanation of what was implemented
8. **Follow-up risks** — remaining risks, cleanup, or next best action
9. **Independent review** — status, scope/revision, cumulative outstanding findings and dispositions, pending checks, and review owner; passing tests do not establish review completion
```

## Rules

- **Never state a path, test count, baseline or artifact location you have not
  just verified.** Measure baselines on the branch the agent starts from, not
  from your own last run; a receiving agent cannot distinguish an asserted
  number from a measured one and will chase the difference.
- **For work that lands as a series of slices, require a cumulative review of
  the whole branch, not only a review per slice.** Slices that each pass review
  individually can still combine into a defect no single review can see — one
  slice captures state that a later slice replaces wholesale, and nothing in
  either diff shows it. Assign that cumulative review to the review owner chosen above (separate
  driver or authorized end-to-end agent) once the series is complete; identify
  the merge-base and integration acceptance criteria.
  Keep repair re-reviews scoped within each gate.
- Never generate a prompt that only says "implement X" without context. Always include required reading, constraints, and acceptance criteria.
- If the implementation scope is ambiguous, ask the user before generating.
- Use absolute file paths so the receiving agent can read files directly.
- Keep the prompt under 400 lines to preserve context window space in the receiving session.
- **Failed approaches are mandatory** when they exist in the conversation context. Omitting them wastes the next agent's time and tokens.
- For review feedback implementation, list every TODO explicitly. Do not summarize review comments — quote them so nothing is lost in translation.
- If the task is a follow-up to review feedback, carry the exact findings or acceptance conditions into the handoff instead of re-deriving scope only from the current diff.
- Include the instruction for the implementer to ask if unclear — the receiving agent should not guess at requirements.
- Tell the implementer to inspect the actual code before choosing an extraction or design.
- Tell the implementer to make code changes rather than stopping at analysis.
- Tell the implementer to keep changes scoped to the requested slice.
- Tell the implementer to carry the named backlog slice, acceptance conditions, and deferred boundaries into the work instead of expanding the task opportunistically.
- When the target repo records workflow-learning or session events, ask the implementer to record or report summary-safe capture details that map to that repo's documented workflow, including a descriptive slug when possible.
- If the task is a refactoring slice, keep the prompt focused on that slice rather than expanding into the whole program.
- If tests are a primary part of the change, call out the exact existing test modules the implementer should inspect first.
- Do not include large code blocks or file contents in the prompt. The receiving agent can read files itself.
- Include relevant docs, specs, or feature files already known from session context even if they are not in the diff.
- Order tasks by dependency — the implementing agent should be able to work through them sequentially.
- Tell the implementer to add or update tests as needed.
