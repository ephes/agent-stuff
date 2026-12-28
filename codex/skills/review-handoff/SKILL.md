---
name: review-handoff
description: Use when the user asks for a prompt for a second agent to review the current changes, such as "handoff to reviewer", "write me a code review prompt", or similar. Generate a self-contained, context-specific reviewer prompt based on the current worktree, the user request, and relevant specs or docs already known in context, not a generic template.
---

# Review Handoff

Generate a self-contained review prompt for a fresh Codex or CLI coding-agent
session; do not perform the review unless the user asks for that instead. Use
it for requests like "write me a prompt for a second agent to do a code
review", "handoff to reviewer", "draft a reviewer prompt".

## Review rules the prompt carries

Source: [cross-agent-review-cycle](../../../codex/skills/cross-agent-review-cycle/SKILL.md)
(resolve installed symlinks first); put its resolved path in the prompt's
context files, and state these rules in the prompt so a fresh session need not
reconstruct them. The prompt asks for one independent review round; the driver
owns adjudication, repairs, further rounds and commit authorization.

- **Loop.** The driver continues only until returns diminish
  (`cross-agent-review-cycle`, **Review Until Diminishing Returns**): no
  parking, no owner question about review rounds. A behaviour finding (an
  accepted finding that says the change does something wrong where it is used)
  gets a repair and the required checks. Plan for at most two rounds. A third
  requires an accepted behaviour issue from round 2 or a repair introducing
  behaviour needing review. Reject edge cases outside intended use with one
  line of rationale. A round 4
  or later needs an accepted Critical or a behaviour finding that survived a
  repair; the driver then raises effort and simplifies the design (the
  acceptance criteria still hold). The driver decides disputed findings on the
  evidence with recorded reasoning. Suggestions get an explicit disposition
  with rationale and never open another round. Unresolved findings and
  advisory closure are never relabelled `CLEAN`.
- **Follow-up or resumed context.** Carry the accepted finding baseline (each
  finding's severity, status, evidence and fixed/rejected/deferred rationale),
  the reviewed revision or snapshot, repair delta, unchanged invariants,
  reviewer selection and pending checks. A clean current diff or a narrower
  `CLEAN` does not close earlier unresolved Critical/Warning findings.
- **Scoped repair rounds.** For Claude and Pi the driver keeps
  `--record-baseline`, passes the returned snapshot as `--baseline-ref`, reuses
  the slice id and uses a fresh run directory; prompt wording alone does not
  scope the bundle. The reviewer checks the accepted findings plus the repair
  delta and classifies each new finding as repair-caused, directly coupled, or
  pre-existing/unrelated. The gate expands for every Critical, every
  repair-caused or coupled Warning, and any finding that invalidates the
  acceptance criteria, a safety boundary, persisted evidence or the claimed
  fix; other concerns become follow-ups that the driver decides itself (no
  owner acceptance; a Critical is never deferred). Reopening the whole slice
  needs a recorded reason.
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
- **Report.** This round's evidence and findings stay separate from the
  cumulative cycle status: unresolved items, advisory dispositions, limits, and
  whether another round would reduce demonstrated risk; the driver applies the
  commit gate. A harness context keeps its strict schema; the driver records
  dispositions outside the verdict.
- **Tests.** The reviewer runs at most the test files a finding is about,
  without parallel workers, each run ended after two minutes (`timeout -k 10
  110 <command>`); never a suite, a whole test directory, an end-to-end, GUI,
  browser or simulator run, a load test or a benchmark. When only such a run
  could settle a question, the finding says so; testing the change is the
  author's job (agent-stuff `coordination/rules/common.md`, "Test budget").

## Workflow

1. Inspect: `git status --short`, `git diff --stat`, `git diff -- <touched
   files>`, targeted reads of named and changed files, prior review notes or
   findings from the session, and discoverable planning docs, specs, ADRs,
   backlog files, release notes or design docs that define intended behavior.
2. Scope, in this order: the user's explicit ask; prior findings, decisions or
   review-cycle context; project-local instructions, specs, feature files,
   ADRs, backlog items, terminology docs, release notes or companion-repo docs
   known or discoverable; the diff as evidence, changed-file discovery and
   collateral impact, not as an automatic scope limit. If it is materially
   unclear what defines the target, ask the user one concise question instead
   of silently narrowing scope.
3. Context: `AGENTS.md`, the docs that define intended behavior (also outside
   the diff or the repo), the primary files, prior findings to re-check, and a
   review lens when the user wants one (correctness, regression risk,
   maintainability, performance, security, docs).
4. When the repo documents summary-safe session reflection and the reviewed
   work is planning-heavy, workflow-, model- or provider-related, backlog
   grooming or boundary selection, read existing lessons first (read-only:
   `uv run pipy-session reflect --json`, `uv run pipy-session search <topic>
   --json`), using only metadata, event summaries and Markdown summaries; no
   raw transcripts, prompts, tool output, secrets, credentials or sensitive
   personal data go into the prompt.
5. Output the raw prompt only: no fence, quotation block, preface, title,
   explanation or offer. The prompt may use Markdown headings and lists; all
   paths absolute; no raw file contents or full diffs; under 400 lines. If the
   worktree gives too little context, say so briefly and draft the best prompt
   from the observable changes.

Further content rules:

- Concrete touched files over broad module lists; include commands and
  results of tests run this session.
- An iterative cycle is named as such, with the prior findings or targets to
  verify and the round number or label; closure is judged on the cumulative
  finding state, not the round number.
- Mostly-test changes: emphasize behavior preservation, helper design and
  accidental semantics changes. New shared helpers: over-abstraction,
  misleading names, hidden coupling.
- Do not ask for a whole-repository inspection unless the request or
  observable impact requires it.
- When the project uses workflow-learning capture, ask for summary-safe review
  metrics that map to its documented commands: finding counts by severity;
  accepted, fixed, rejected and deferred counts when known, and whether they
  are per round or cumulative; the round number or label (first, follow-up,
  closeout); reviewer and implementer agent/model; material subagent use.
  Never prompts, transcripts, tool output, secrets or credentials. Include
  relevant session-learning lessons when step 4 applied.

## Prompt Template

The fence documents the template only. Never omit `Context`, `Scope`,
`Review Criteria` or `Reviewer Report Contract`.

```text
You are performing an independent code review. This is a review task, not an implementation task. Read this context before reviewing any code.

## Context

[2-4 sentences on what changed and why, with the scope boundary of this review and why it is the scope now.]

## Scope

- /absolute/path/to/file.ts - [what changed]

## Context Files to Load First

- /absolute/path/to/AGENTS.md - project instructions
- /absolute/path/to/spec.md - feature or behavior spec
- /absolute/path/to/cross-agent-review-cycle/SKILL.md - review policy

## Constraints

[Fixed boundaries: API contracts, compatibility, external dependencies, performance budgets, intentional exclusions.]

## Known Trade-offs

[Deliberate compromises.]

## Review Cycle Context

[Follow-up only: round number or label, prior findings or targets to verify, what was intentionally not changed, accepted baseline, repair delta, unchanged invariants, unresolved dispositions.]

## Focus Areas

[Specific concerns or a review lens.]

## Verification

[Commands the implementer ran, with results.] Run at most the test files a finding is about, without parallel workers, each under `timeout -k 10 110`; never a suite, a test directory, an end-to-end/GUI/browser/simulator run, a load test or a benchmark. If only such a run could settle a question, say so in the finding.

## Review Criteria

Flag only issues you can verify from the code and surrounding context.

- Critical: bugs, security vulnerabilities, data loss risks, broken contracts
- Warning: logic errors, missing edge cases, unclear error handling, maintainability risks likely to cause defects
- Suggestion: clearly better naming or structure within scope

Do not flag style preferences, hypothetical issues you cannot verify, things linters or formatters enforce, or issues outside the listed scope. For changed functions, classes, tests or shared helpers, read the surrounding file and relevant callers and callees, not only the hunks.

Missing or stale docs or release notes for changed behavior, workflow or usage are findings. [If the repo documents review or session capture: check that the implementer can record the summary-safe review outcome (or list it), with round/scope metadata so per-round and cumulative metrics are not mixed.]

Recommend another round only for demonstrated risk reduction, and report advisory closure and unresolved findings truthfully. If something is unclear, state your assumption under "Open questions" and continue.

## Reviewer Report Contract

1. Findings - by severity (Critical, Warning, Suggestion), each with file and line.
2. No findings - say so explicitly if clean.
3. Documentation - whether docs and release notes match, or that none were needed.
4. Open questions or assumptions.
5. Completeness - for the stated scope.
6. Next best follow-up.
7. Workflow-learning metrics - when applicable: counts by severity, accepted/fixed/rejected/deferred if known, per-round or cumulative, round label, reviewer/implementer agent and model, material subagent use; summary-safe only.
```
