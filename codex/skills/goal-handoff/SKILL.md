---
name: goal-handoff
description: Use when the user asks for a compact goal prompt, goal condition, create_goal objective, continuation objective, or second-agent goal statement, especially when the destination has a strict character limit such as 4000 characters. Generate a concise, context-specific goal condition from the current worktree, session context, and relevant planning docs without producing a full implementation or review handoff.
---

# Goal Handoff

Generate a compact goal condition for a bounded goal/objective field of another
agent session. It is for goal tracking and continuation: a complete coding
prompt is `implement-handoff`, a review prompt is `review-handoff`.

## Workflow

### 1. Inspect

`git status --short`; targeted reads of files the user named, of active
backlog, planning, review or summary files that define the goal, and of
`AGENTS.md` where it affects completion; facts already established in the
session.

### 2. Determine scope

Source-of-truth order: the user's explicit request; session decisions, review
outcomes, blockers or accepted follow-ups; backlog, specs, planning docs,
release notes or project instructions; the worktree as evidence of work in
progress.

- **Match the user's ambition.** A finished outcome (a completed refactor, a
  released feature, a passing suite) means the whole outcome, not a starter
  slice. Classify the goal as **full-task** (default for an outcome) or
  **slice** (only when the user named one). If that is unclear, ask one
  concise question before drafting. Never silently downscope; if slicing seems
  wiser, ask first.
- **Phases.** For phased or long-running goals classify each phase as
  required (done before the goal is), conditional (implemented only when its
  trigger holds; state the trigger and the evidence that is enough to defer
  it) or out of scope (not pulled in). With a full-task goal over a plan that
  has optional or later phases, state that boundary; never "continue through
  the phases", which lets the agent stop after phase 1 or treat optional work
  as required.
- **Capture intent, not procedure.** An outcome ask ("feel like the reference
  app", "proper auth", "the editor should work") becomes that outcome and its
  quality bar, not a checklist of files, feature rows or setup steps. A goal
  that green checks can satisfy while the product still feels wrong is
  under-specified.

### 3. Evidence rules for the "done when" criteria

- **Reference-product parity.** Name the reference (product, screenshots,
  repo, command, workflow); feature-count parity, smoke tests and docs
  alignment are not proxies. Evidence comes from the real surface
  (screenshots, terminal captures, interaction transcripts, browser or TTY
  automation) with the exact invocation, runtime mode, environment, initial
  state and keystroke/click sequence that counts; no debug flag, alternate
  runtime, fake provider or different trigger unless the user accepts it as
  the product path. Include visible state fields that matter (theme colors,
  provider/model label, working directory, footer, command palette trigger,
  selection highlight, status text); "similar structure" is not enough when
  the complaint names concrete differences. At least one fake-completion
  blocker, e.g. "not done if the startup screen still differs materially from
  the reference", "... if tab completion is absent", "... if the reference
  command list exists only in docs".
- **Terminal UI, REPL, CLI.** A real or pseudo-TTY session side by side with
  the reference using the same invocation and keystrokes; unit tests are
  necessary, not sufficient. Completion on `/` is not proven by a test that
  sends Tab, the default path not by a forced input runtime, a real provider
  footer not by a fake one.
- **Web UI.** Screenshots and/or computed-style and image-load assertions
  against the reference that would catch missing CSS, fonts, images,
  JavaScript, layout or interactions (representative image `naturalWidth > 0`,
  key typography and layout). A 200, expected text, a content-marker test or a
  green smoke test is supporting evidence only. Multi-route sites need
  evidence for every route in scope, or named sampled routes with the reason;
  homepage-only checks do not satisfy a site-wide goal; routes with distinct
  widgets (profile images, tabs, cards, galleries, forms, calendars,
  lightboxes, maps, job cards, legal rich text) need route-specific checks.
- **Browser, UI, audio, storage, worker, worklet, media-device or end-to-end
  behavior** needs an executed browser-level verification; a page or harness
  that can be run manually is not enough unless the user accepted manual
  verification.
- **Fragile intermediate state.** For paste, multiline text, wrapping, resize,
  streaming, overlays, cursor movement, undo/redo or drag and drop, name the
  before-submit or mid-interaction state to inspect, with rendered evidence
  that catches embedded control characters, unaccounted newlines, stale rows,
  overlap, cursor misplacement and layout-bookkeeping errors. A correct final
  value, saved file or API call does not prove the live frame stayed coherent.
- **Product path.** Workflow or cross-module goals are verified through the
  route, command, controller, interface or runtime real users and existing
  consumers use; a lower-level harness, adapter-only test, direct internal API
  or debug route is supporting evidence unless the user accepted it.
- **Verification matrix.** When the goal names several modes, surfaces,
  runtimes, providers, storage paths, platforms or policy branches ("both
  modes", "all runtimes", "workspace plus configured roots"), name the matrix:
  per row a success case and the important failure or privacy case (both
  no-tool and tool-loop REPL paths; both path classes; the local-state write
  and the archive non-leak). Shared-helper coverage does not count.
- **Reused policy.** Name the externally visible parts of a reused policy
  boundary and require evidence for each that the docs will claim (configured
  roots, ignored or generated files, size caps, binary or non-UTF8 handling,
  secret-shaped content, auth state, sandbox mode); "uses the same helper" is
  not evidence.
- **Contracts.** When a new implementation goes behind an existing interface,
  name the contract and representative existing consumers; they must work
  unchanged. Add non-completion criteria for known bypasses (a second lookup,
  alternate loader, special flag, manual repair step, a helper consumers never
  call).
- **Safe diagnostics.** Errors, notices, logs or archived text built from
  user-controlled labels, paths, commands, URLs or error strings: tests show
  they are display- and archive-safe (no secrets or file contents, no raw
  unsafe bodies, no unsanitized ANSI or control bytes that alter a terminal or
  UI frame). "Fail closed" or "safe" without that definition is
  under-specified.
- **Docs.** When docs must match shipped behavior, require a contradiction
  scan across current-state, backlog, deferred or out-of-scope, parity, spec
  and historical sections, with feature-specific searches for the shipped term
  plus words such as "deferred", "remaining", "not yet", "future",
  "read-only", "absent"; a shipped behavior still listed as deferred means not
  done. Historical snapshots stay only when labelled superseded.

### 4. Draft

A bounded objective, not a full prompt. Only:

- the objective, sized to the user's ambition, and "done when" criteria for
  the actual ask (not a sub-step), with quality bars, required phase and slice
  criteria, conditional-phase triggers, non-completion criteria and evidence
  requirements from step 3;
- for implementation or commit-ready goals, the review gate (below);
- constraints that are invariants (behavior, data, gates that must not
  break), never work the user wanted; deferrals only where the user agreed;
- verification commands when known, sized by the test budget (agent-stuff
  `coordination/rules/common.md`): static checks plus the affected tests; a
  whole-suite or end-to-end run only where the goal names it because the
  effect cannot be narrowed (shared fixtures, runner or build configuration,
  dependency versions) or a release needs it, once before the merge; runs over
  about a minute go through `heavy-slot --`;
- blocking facts the next agent must not rediscover; decisions already made,
  not reopened.

**Review gate.** Use `claude-review-loop` with `claude-opus-5-6` at high effort
for every implementer, Claude included; if it is unavailable and a second
attempt fails too, `codex-review-loop` with `gpt-6.3-astra` at high effort.
Only Codex workers under agent-run use the relay (`--reviewer claude`,
fallback `--reviewer codex`).
Without a relay, a sandboxed Codex session leaves review to its
coordinator or clerk outside the sandbox. Only drivers outside the
Codex sandbox use the standalone harness.
If Pi is requested, use only `pi-review-loop` with `openai-codex/gpt-6.2-sol`.
If both reviewers are unavailable, report the gate as blocked. A finding is
never settled by switching the reviewer.
No commit until the `cross-agent-review-cycle` commit
gate holds; a fully adjudicated Suggestion-only result satisfies it (do not
demand a literal `CLEAN`, which drives agreement-seeking rounds; Codex and Pi
report a Suggestion-only round as exit `1`, so judge a completed round by its
severities, not its exit code). Not complete: a failed or stalled review (exit
`2`, `3`, a crash; it reviewed nothing), an unresolved Critical or Warning, and
a scoped clean review with relevant skipped or truncated files. A Warning that
is minor (wording, a missing test, style, a case the intended use does not
produce) counts as resolved once it is fixed or declined with a rationale.
Never a fixed round, cycle or retry count that stops the agent, even when the
target repo's AGENTS.md or CLAUDE.md states one (an agent that reaches it needs
an interactive rescue; point the cap out to the user): fix and re-review only
until returns diminish under `cross-agent-review-cycle` (another round only
after a behaviour finding; a round 4 or later only after a Critical or a failed
repair, with raised effort and a simpler design; no parking, no owner question
about rounds; disputed findings decided with recorded reasoning).

Stop and re-check scope (or ask) if the draft has: "first safe slice",
"minimal slice", "prep slice" or "without broader X" the user did not ask for;
constraints that match the obvious next steps of the linked plan; "done when"
criteria that finish before the user-visible outcome, or that documentation,
scaffolding, a manual harness, a feature matrix, a parity score or
future-work notes could satisfy; docs criteria that check only the new
section; verification only through a lower-level harness, new abstraction,
internal API or debug route; "both modes" or "same policy" without the
matrix; undefined "safe" or "fail closed"; required phases containing "future
PR", "left for follow-up", "manual half", "outstanding" or "deferred" without
making the phase incomplete or conditional; a constraints section longer than
the success criteria.

No full diffs, raw file contents, long file inventories or copied review
reports; list files only when the goal is not understandable without them;
absolute paths only for files to open first.

### 5. Fit the limit

- Hard cap: 4000 characters unless another is named, a strict maximum for the
  goal body. Target 3200-3600 for margin against UI counting differences.
- Measure the final goal whenever a limit applies; if over, compress and
  measure again. Never send an over-limit goal.
- Compress in this order: background, examples, file lists, explanatory
  prose, low-risk detail; then merge bullets; only then simplify success
  criteria, keeping objective checks.
- Overflow goes into a separate `Optional starter prompt` for the chat body,
  never into the goal; the same split applies when the user wants both a goal
  and a handoff.
- Report the count only when asked.

## Goal Condition Shape

```text
[one sentence naming the outcome, not the procedure]

Done when:
- [observable criterion, including qualitative bars]
- [criterion that fails the cheap fake-completion path]
- [verification criterion]

Constraints:
- [must-follow boundary]
- [out-of-scope boundary]
```

Omit headings when one paragraph fits; no `Objective:` label unless asked.
When the user wants the goal only, copy-ready or `/copy`-friendly text, the
reply is the raw goal: no heading, fence, preface, count note or follow-up
sentence.

## Multi-slice and long-running goals

- Name required phases; the goal is done only when every required phase's
  criteria hold. State conditional phases separately with their triggers.
- Continuation rule (unless the user wants one slice): after each clean slice,
  update the checklist and continue with the next incomplete required
  criterion; a slice is a checkpoint.
- Tailored non-completion examples: "Do not stop after a scaffold", "... after
  Phase 0", "A manual test page is not browser verification", "A future-work
  note inside a required phase means the phase is incomplete", "A passing unit
  test is not enough when browser behavior is required".
- Evidence for critical claims: exact commands, browser automation output,
  test results, review findings, commit hashes, the remaining checklist.
- Review gates: say when review happens and what blocks progress (unresolved
  Critical/Warning findings block committing and claiming the slice;
  Suggestions are fixed or explicitly deferred).
- After a failed or premature run: start by auditing the existing work, treat
  prior commits as incomplete until verified against the criteria, list known
  gaps, and fix them before continuing.
