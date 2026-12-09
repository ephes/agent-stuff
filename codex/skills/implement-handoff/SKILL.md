---
name: implement-handoff
description: Use when the user asks for a prompt for a second agent to implement a change, feature, refactoring slice, or bugfix. Generate a self-contained, context-specific implementation prompt based on the current worktree, requested target, session context, and relevant specs or documentation already known in context.
---

# Implement Handoff

## Overview

Generate a self-contained implementation prompt that can be pasted into a fresh Codex or CLI coding-agent session.

The goal is a concrete implementation handoff, not a generic coding template.

## When To Use

Use this skill when the user asks for things like:
- "write me a prompt for a second agent to implement this"
- "handoff to implementer"
- "draft an implementation prompt"
- "prepare a second-agent prompt for the next slice"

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
  implementers default to Codex `gpt-6.2-sol` through `codex-review-loop`;
  Codex/Pi implementers default to Claude. Use installed harnesses (Claude Opus 5.5,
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

1. Inspect the current repo context and the current session context before drafting the prompt.
   Prefer:
   - `git status --short`
   - `git diff --stat`
   - targeted reads of files named by the user
   - targeted reads of prior review findings or agreed follow-up tasks already established in the session
   - discoverable project-local planning docs, specs, ADRs, backlog files, release notes, or design docs that define the requested work

2. Determine the implementation scope with this source-of-truth order:
   - the user's explicit ask
   - prior session findings, decisions, review feedback, or agreed follow-up tasks
   - relevant project-local instructions, specs, design docs, ADRs, backlog items, terminology docs, release notes, or companion-repo docs already known or discoverable from the repo context
   - the current diff and worktree as evidence, code-location discovery, and collateral-impact detection
   If it is materially unclear which context defines the implementation target, ask the user a concise question instead of guessing.

3. Load the minimum relevant context.
   Usually include:
   - `AGENTS.md`
   - the concrete planning docs, specs, ADRs, or docs that define the requested slice
   - the primary files to inspect first
   - prior findings or acceptance conditions that this implementation must satisfy
   - project-local workflow capture or review expectations when the repo documents them
   - the current named backlog slice, explicit deferred boundaries, and any preferred session slug guidance when the repo documents them

4. When the target repo documents summary-safe session reflection and the task
   is planning-heavy, workflow-related, model/provider-related, backlog
   grooming, or boundary selection, inspect existing lessons before drafting.
   Prefer read-only, summary-safe commands such as:
   - `uv run pipy-session reflect --json`
   - `uv run pipy-session search <topic> --json`
   Use only metadata, event summaries, and Markdown summaries by default. Do
   not include raw transcript bodies, prompts, tool output, secrets,
   credentials, or sensitive personal data in the generated prompt.

5. Draft a second-agent prompt that is specific to the requested implementation.
   Output the prompt inside a single fenced `text` code block so the user can copy it directly.
   Use absolute file paths throughout the prompt.

6. If the current session already established useful facts, include them.
   Examples:
   - tests already run
   - review findings to address
   - known follow-up risks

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
- relevant summary-safe session-learning lessons when the target repo documents reflection and the task type calls for it
- a suggested descriptive session slug when the target repo records session or workflow events and the task has a clear name
- an implementer report contract

Unless the user asks for something else, return only the implementation prompt.

The implementer report contract should usually ask for:
- which files changed
- which docs or release-note files changed, or an explicit statement that no doc changes were needed
- which tests ran
- whether the requested slice is complete or partial
- what was intentionally out of scope
- summary-safe workflow/session events recorded, or an explicit statement that none were needed
- a concise explanation of what was implemented
- follow-up risks or next best cleanup

## Prompt Template

The generated prompt should follow this structure. Adapt the content to the actual context. Omit sections that do not apply, but never omit `Goal`, `Required Reading`, `Acceptance Criteria`, or `Implementer Report Contract`.

```text
You are implementing the work described below. This is an implementation task, not a review task. Read this context before writing code. Inspect the actual code before choosing an approach or design.

[Implementation-only worker wording; replace with installed-harness authorization when the user explicitly assigns end-to-end review ownership.]
Do not invoke any coding agent or reviewer command — no `pi`, `claude`, `codex`, no yolo wrappers, no review-loop harness, no review skill. Review is orchestrated separately and independently. If you believe this work needs review, say so in your report and stop; a verdict you produce yourself does not count and will be discarded.

## Goal

[Clear description of what to build or change and why. State the scope explicitly and why that is the scope now.]

## Required Reading

[Absolute paths only. Files the implementer should read before starting.]

- /absolute/path/to/AGENTS.md - Project instructions
- /absolute/path/to/file.ts - Existing interface or pattern to follow
- /absolute/path/to/file.test.ts - Existing tests that must keep passing

## Constraints

[What must not change. API contracts, backward compatibility, performance budgets, and dependency limits. Put explicit scope deferrals in `Out Of Scope`.]

## Out Of Scope

[Work that should explicitly not be done in this slice. Include deferred boundaries from project docs or prior decisions when they apply.]

## Failed Approaches - Do NOT Repeat

[What was already tried and why it failed. This section is mandatory when failed approaches exist in session context. Omit only when there were no failed approaches.]

1. [Approach] - [what was tried]. Failed because: [specific reason].

## Key Decisions

[Decisions already made. The implementer should follow these rather than re-debating them.]

| Decision | Chosen approach | Rationale |
| --- | --- | --- |
| [topic] | [choice] | [why] |

## Tasks

[Ordered tasks when the work benefits from them. Keep changes scoped to the requested slice.]

1. [ ] [Specific task]
2. [ ] [Specific task]

## Review Feedback To Address

[If this work is driven by review findings, list each finding or acceptance condition explicitly. Omit otherwise.]

- [file:line] - [review finding or required fix]

## Acceptance Criteria

The implementation is complete when:

1. [Specific requirement]
2. [Specific requirement]

## Independent Review Ownership and Status

[Carry the review contract above, the driver/worker role, canonical policy path, and known cumulative finding state. Do not treat passing tests as independent review.]

## Verification

[Exact commands the implementer should run when they are known.]

- `command` - [expected result]

Update docs or release notes when behavior, workflow, or user-facing usage changed. Treat missing or stale docs as incomplete work.

If this repo documents workflow-learning or session-capture requirements, record summary-safe events through the project's documented capture commands, or list them in the report when direct recording is not available. Prefer a descriptive session slug over a generic wrapper/default slug when the recorder allows it. For implementation work, include the implementer role/model when known, useful workflow evaluations for meaningful process decisions, subagent usage when material, and review-outcome mapping after review cycles when applicable. Do not include prompts, transcript bodies, tool output, secrets, credentials, or sensitive personal data.

If anything in this context is unclear or you need more information to proceed, ask before implementing. Do not guess at requirements or constraints.

## Implementer Report Contract

When done, report:
1. Files changed - list modified, added, or deleted files.
2. Documentation - which docs or release-note files changed, or state that no doc changes were needed.
3. Tests - which tests ran and their results.
4. Completeness - whether the requested slice is complete or partial.
5. Out of scope - what was intentionally left out.
6. Workflow capture - summary-safe workflow/session events recorded or an explicit statement that none were needed.
7. Summary - concise explanation of what was implemented.
8. Follow-up risks - remaining risks, cleanup, or next best action.
9. Independent review - status, scope/revision, cumulative outstanding findings and dispositions, pending checks, and review owner; passing tests do not establish review completion.
```

## Rules

- Do not output a generic implementation template if the current request and local context can be inspected.
- Prefer concrete file paths over broad package descriptions.
- Use absolute file paths so the receiving agent can read files directly in a fresh session.
- Return the generated prompt inside a single fenced `text` code block.
- Keep the generated prompt under 400 lines.
- Include relevant project-local instructions, planning docs, feature files, release notes, or specs already known from session context or discoverable from repo guidance, even if they are not in the diff or not in the same repo.
- If it is materially unclear what context should be included for the implementation handoff, ask the user directly instead of silently narrowing scope.
- Failed approaches are mandatory when they exist in session context. Omitting them wastes the next agent's time and tokens.
- Tell the implementer to inspect the actual code before choosing an extraction or design.
- Tell the implementer to make code changes rather than stopping at analysis.
- Tell the implementer to keep changes scoped to the requested slice.
- Tell the implementer what is intentionally out of scope when project docs, backlog items, or prior decisions define deferred boundaries.
- Tell the implementer to carry the named backlog slice, acceptance conditions, and deferred boundaries into the work instead of expanding the task opportunistically.
- Tell the implementer to add or update tests as needed.
- Tell the implementer to update docs or release notes when the change affects behavior, workflow, or user-facing usage.
- When the target repo records workflow-learning or session events, ask the implementer to record or report summary-safe capture details that map to that repo's documented workflow, including a descriptive slug when possible.
- If the task is a refactoring slice, keep the prompt focused on that slice rather than expanding into the whole program.
- If the task is driven by review feedback, list each finding or acceptance condition explicitly rather than summarizing it loosely.
- If the task is a follow-up to review feedback, carry the exact findings or acceptance conditions into the handoff instead of re-deriving scope only from the current diff.
- If tests are a primary part of the change, call out the exact existing test modules the implementer should inspect first.
- Order tasks by dependency so the receiving agent can work through them sequentially.
- Do not include large code blocks or full file contents in the prompt. The receiving agent can read files directly.
- If the required scope is ambiguous, say so briefly and draft the best prompt from the observable context.
