---
name: goal-handoff
description: This skill should be used when the user asks to "create a goal handoff", "generate a goal prompt", "draft a goal condition", "write a continuation objective", "produce a second-agent goal statement", says "/goal-handoff", or wants a compact goal/objective they can paste into a bounded goal field (such as a 4000-character objective) for another agent session.
---

# Goal Handoff Prompt Generator

Generate a compact goal condition for a bounded goal/objective field of another
agent session (4000 characters unless another cap is named), carrying the
objective, success criteria and constraints. It is for goal tracking and
continuation: a complete coding prompt is `handoff-impl`, a review prompt is
`handoff-review`. Generate only the goal unless the user asks you to do the
work.

## Workflow

### 1. Inspect

`git status --short`; targeted reads of files the user named, of active
backlog, planning, review or summary files that define the goal, and of
`CLAUDE.md` or `AGENTS.md` where they affect completion; facts already
established in the session.

### 2. Determine scope

Source-of-truth order: the user's explicit request; session decisions, review
outcomes, blockers or accepted follow-ups; backlog, specs, planning docs,
release notes or project instructions; the worktree as evidence of work in
progress.

- **Match the user's ambition.** "Do the refactor according to the layout doc
  and make tests green" means the whole refactor, not a starter slice. Classify
  the goal as **full-task** (the default whenever the user describes an
  outcome) or **slice** (only when the user named one: "just the
  test-isolation slice", "stop after moving X"). If that is materially
  unclear, ask one concise question before drafting. Never silently downscope;
  if slicing seems wiser, ask first.
- **Capture intent, not procedure.** An outcome ask ("good code structure",
  "feel like the legacy UI", "proper auth") becomes that outcome and the bar
  it is judged by ("the resulting X is usable, judged by Y"), not a recipe of
  files and steps, which the next agent satisfies literally while missing the
  bar. Name design references (legacy UI, sibling project, spec) instead of
  re-deriving their shape. When a source spec exists, point at it by name
  rather than restating its tree; when it is wrong, require fixing it as part
  of the work.
- **Tree flattening.** Any path you do put in the goal keeps every
  intermediate directory of the source spec (`a/b/c/`, never `a/c/`).
- **Block fake completion.** Where a cheap "looks done" state exists (renamed
  directories with old imports, scaffolded but unusable UI, migrated auth
  still issuing old tokens, tests narrowed to pass), add a criterion that
  fails it: "editing every field in the legacy admin via the new admin
  produces the same logical content shape" (not "all admin routes return
  200"); "a reviewer who used the legacy admin recognizes the new admin as the
  same product"; "session cookies issued, no JWT/HS256 tokens in the new
  flow". Hard gates and qualitative bars can coexist in "Done when".

### 3. Reference-product parity

When the product should look, feel or behave like a reference, comparison
against that reference is a required gate: name the product, screenshots,
repo, command or workflow. Feature counts, smoke tests, docs alignment and a
green suite are not proxies.

- **Terminal UI, REPL, CLI or shell**: evidence from the real surface
  (screenshots, terminal captures, interaction transcripts, pseudo-TTY
  automation), side by side with the reference, with the same invocation,
  runtime mode, environment, initial state and keystroke/click sequence. No
  debug flag, alternate runtime, fake provider or different trigger unless the
  user accepts it as the product path. Include visible state fields that
  matter (theme colors, provider/model label, working directory, footer,
  command palette trigger, selection highlight, status text). Completion on
  `/` is not proven by a test that sends Tab, the default path not by a forced
  runtime, a real provider footer not by a fake one.
- **Web UI**: screenshots and/or computed-style and image-load assertions
  against the reference that would catch missing CSS, fonts, images,
  JavaScript, layout or interaction assets (representative image
  `naturalWidth > 0`, key typography and layout checks). A 200, expected text,
  a content-marker test or a green smoke test is not enough.
- **Multi-route sites**: evidence for every route in scope, or named sampled
  routes with the reason for the rest; homepage-only checks cannot satisfy a
  site-wide goal. Routes with distinct widgets (profile images, tabs, cards,
  galleries, forms, calendars, lightboxes, maps, legal rich text) need
  route-specific assertions.
- Fail the cheap version explicitly, e.g. "not done if the startup screen
  still differs materially from the reference, aside from branding", "... if
  Tab does not show the same class of completion", "... if the reference opens
  the command menu on `/` but the implementation only after Tab or under a
  forced runtime", "... if a fake provider shows in the default footer", "...
  if the command list exists only in docs or tests", "... if the agent reports
  a parity matrix score instead of comparing the actual UI".

### 4. Draft

A bounded objective, not a full prompt. Only:

- the objective, sized to the user's ambition;
- "done when" criteria for the user's actual ask (including qualitative bars
  where the intent has them), plus non-completion criteria against cheap
  proxies;
- evidence requirements for critical verification, review and commit gates;
- constraints that are invariants (behavior that must not break, data that
  must not be lost, gates that must keep passing), never work the user wanted
  done; deferrals only where the user agreed to them;
- verification commands when known, sized by the test budget (agent-stuff
  `coordination/rules/common.md`): static checks plus the affected tests; name
  a whole-suite or end-to-end run (`just check`, `just test-e2e`) only where
  the goal needs one, e.g. a refactor whose effect cannot be narrowed (shared
  fixtures, runner or build configuration, dependency versions), to run once
  before the merge; runs over about a minute go through `heavy-slot --`;
- blocking facts the next agent must not rediscover; decisions already made,
  not reopened.

Stop and re-check scope (or ask) if the draft has: "first safe slice",
"minimal slice", "prep slice" or "without broader X" the user did not ask for;
constraints that match the obvious next steps of the linked plan; "done when"
criteria that finish before the user-visible outcome or that documentation,
scaffolding, feature matrices, parity scores or future-work notes could
satisfy; a constraints section longer than the success criteria.

No full diffs, raw file contents, long file inventories or copied review
reports; list files only when the goal is not understandable without them;
absolute paths only for files to open first.

### 5. Fit the limit

Hard cap 4000 characters unless another is named; target 3000-3500. Compress
background, file lists and low-risk detail before success criteria. Overflow
goes into a separate **Optional starter prompt** for the chat body, never into
the goal; the same split applies when the user wants both a goal and a handoff.
Verify the count when length matters; report it only when asked.

## Goal Condition Shape

```text
[one sentence naming the outcome, not the procedure]

Done when:
- [observable criterion, including qualitative bars, e.g. "the new admin is
  recognizable as the same product as the legacy admin"]
- [criterion that fails the cheap fake-completion path]
- [verification criterion / hard gate]

Constraints:
- [invariant]
- [out-of-scope boundary the user agreed to defer]
```

Omit headings when one paragraph fits; no "Done when" checklist of files that
exist; no `Objective:` label unless asked. If the user asks for the goal only,
return the raw text: no fence, preface, label or count suffix.

## Long-running goals

For goals that span several slices, commits, reviews or UI checkpoints:

- Name the required phases; the goal is done only when every required phase's
  criteria hold.
- Continuation rule: after each clean slice, update the checklist and continue
  with the next incomplete required criterion; a slice is a checkpoint.
- Evidence for critical claims: exact commands, browser or pseudo-TTY output,
  screenshots, terminal captures, test results, review findings, commit
  hashes, the remaining checklist.
- After a premature or suspicious completion claim: audit existing work first
  and treat prior commits as incomplete until verified against the criteria.
- Review gates: an unfixed behaviour finding or a review loop that has not
  ended blocks claiming the goal; minor findings and Suggestions are fixed,
  declined or deferred with rationale. Never a fixed round, cycle or retry
  count that stops the agent, even when the target repo's AGENTS.md or
  CLAUDE.md states one (an agent that reaches it needs an interactive rescue;
  point the cap out to the user): fix and re-review only until returns
  diminish under `cross-agent-review-cycle` (another round only after a
  behaviour finding; a round 4 or later only after a Critical or a failed
  repair, with raised effort and a simpler design; no parking, no owner
  question about rounds; disputed findings decided with recorded reasoning).
