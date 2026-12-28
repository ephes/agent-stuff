---
name: review-handoff
description: >
  Generate a context-specific prompt for a second agent to review the current
  uncommitted changes. Use when the user asks to "handoff to reviewer", "write
  a review prompt", "prepare a code review for another agent", or similar.
  Inspects the real worktree - never produces a generic template.
---

# Review Handoff

Generate a prompt for a second agent to review the current changes; do not
review yourself unless the user explicitly asks. Invoke with
`/skill:review-handoff` or naturally ("write me a review prompt"); arguments
after the command are extra instructions for the generated prompt.

## Review rules the prompt carries

Source: [cross-agent-review-cycle](../../../codex/skills/cross-agent-review-cycle/SKILL.md)
(resolve installed symlinks first); put its path in the prompt's context files,
and state these rules in the prompt so a fresh session need not reconstruct
them. The prompt asks for one independent review round; the driver owns
adjudication, repairs, further rounds and commit authorization.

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
  `CLEAN` does not close earlier unresolved Critical/Warning findings; a
  resumed review keeps them even when the diff is empty.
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
  110 <command>`; PySide UI test files headless via
  `QT_QPA_PLATFORM=offscreen`); never a suite, a whole test directory, an
  end-to-end, GUI, browser or simulator run, a load test or a benchmark. When
  only such a run could settle a question, the finding says so (agent-stuff
  `coordination/rules/common.md`, "Test budget").

## Workflow

1. **Gather changes** across all relevant repos with
   `bash scripts/gather-changes.sh [extra-repo-path ...]` (git status and diff
   stats for the current repo and each extra path). Inspect files with the
   `read` tool, not `cat` or `sed`.
2. **Determine scope** from the user request, prior findings and decisions,
   relevant specs, then the diff as evidence and file discovery. Capture what
   changed (code, tests, docs, specs or mixed), the primary files, whether the
   change looks complete or partial, and the relevant specs, ADRs or feature
   files.
3. **Load project context** only when relevant: `CLAUDE.md` or other context
   files, specs or feature files referenced by the diff, `specs/` sources
   (feature specs, ADRs, ubiquitous language), terminology files when naming
   matters.
4. **Draft** the prompt for this change and return only the raw text: no
   fence, quotation block, preface, title, trailing commentary, paste
   instructions or offer. Markdown headings and lists inside are fine. Include
   test results from this session, and, when the project documents session or
   workflow capture, ask for summary-safe review metrics (counts by severity;
   accepted/fixed/rejected/deferred when known, per round or cumulative; the
   round number or label; reviewer/implementer agent and model; material
   subagent use; never prompts, transcripts, tool output, secrets or
   credentials).

## The prompt contains

- A one-line review task and the statement that this is a **review task, not
  an implementation task**.
- Repo scope and the current uncommitted change set, grouped by repo when
  multi-repo, with **`~/`-relative or project-relative paths**, never
  absolute ones (e.g. `~/workspaces/ws-merge-frontend/app`; refer to a file
  by name when unambiguous: "inspect `feedback_model.py`").
- Context files to load first (with specific `specs/` paths when relevant) and
  primary files to inspect first.
- A "What changed" summary derived from the actual diff.
- Focus areas and specific things to check closely; for mostly-test changes
  behavior preservation, helper design and accidental semantics changes; for
  new shared helpers over-abstraction, misleading names and hidden coupling.
- Validation already run (commands and results).
- For a follow-up review: the cycle context, round number or label, accepted
  baseline and repair delta; no whole-slice audit without a recorded reason.
- The review standard: review, do not implement; use the `read` tool;
  prioritize bugs, regressions, hidden coupling, incorrect abstractions and
  maintainability risks over style; touched files first; the tests rule above;
  findings first by severity with file and line references; further review
  only for demonstrated risk reduction and on the cumulative unresolved
  findings.
- No request to inspect the whole repository unless the diff requires it;
  concrete touched files over broad module lists.
- The output contract: (1) findings by severity with file and line, or an
  explicit "none"; (2) open questions or assumptions; (3) completeness
  assessment; (4) suggested next action; (5) workflow-learning metrics when
  applicable, summary-safe.

If you cannot determine enough context, say so and draft the best prompt from
the observable changes; never fall back to a generic template.
