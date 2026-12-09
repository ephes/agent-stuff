---
name: commit-workflow
description: Use when the user asks to commit changes, prepare work for commit, check whether a change is ready to commit, or finalize the current worktree. Inspect the current changes, bring implementation, tests, and relevant specs or documentation into sync if needed, validate the result, and only then commit when appropriate.
---

# Commit Workflow

Commit preparation is a workflow, not a single action: either assess whether
the worktree is commit-ready, or bring it into shape (fix missing sync or
validation gaps) and commit. Use it for "commit this", "prepare this for
commit", "is this ready to commit?", "clean this up and commit it", "finalize
these changes".

## Workflow

1. **Inspect**: `git status --short`, `git diff --stat`, targeted diffs of
   touched files.
2. **Scope**: the touched code, tests, docs or spec files; whether the work is
   complete or partial; whether the user asked for an assessment or a commit.
3. **Docs and spec sync** is part of readiness, not cleanup. Check feature or
   refactoring specs, `specs/docs/`, app-local docs (`docs/`,
   `frontend/docs/`), top-level docs, ADRs, and RTM inputs or generated
   artifacts when relevant. Make an update that is clear and local to the
   task; when it is ambiguous, ask the user instead of inventing it, and never
   write broad doc changes without evidence from the implementation.
4. **Validate within the test budget** (agent-stuff
   `coordination/rules/common.md`, "Test budget"; owner 2026-12-09). The
   project's `AGENTS.md` names the commands; a project rule that is narrower
   still, such as the emerge frontend's, wins.
   - Run the static checks (lint, types) and the affected tests: the test
     files of the touched code, of the code that uses it, and test files you
     edited.
   - Run the repo's full check command (`just check`, `make check`, `npm run
     check`, ...) or a whole suite only when the user or brief names that
     run, or once when the effect cannot be narrowed (shared fixtures or
     conftest, test-runner or build configuration, dependency versions). A
     standing "the gates" or "the full gates" means this budget, not a suite.
   - A green run holds until the tree changes in something the checks see;
     never test the same tree twice. After a failure rerun what failed.
   - Runs that may take over about a minute go through `heavy-slot --
     <command>` (on PATH in agent-run workers, otherwise
     `~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot`), with any time
     limit inside the slot.
   - New files: `pre-commit run --all-files` inspects only tracked files, so
     pass untracked ones with `--files` over `git ls-files --others
     --exclude-standard`, or stage them first.
5. **Reassess**: commit-ready only when the implementation is coherent, the
   tests are adequate for the scope, docs and specs match the implementation,
   and no known blocker remains. Never commit with a known sync gap or
   validation blocker.
6. **Workflow-learning capture.** When `AGENTS.md`, project docs or the user
   mention commands such as `pipy-session workflow`, record (or remind the
   user to record) before committing: implementer and reviewer roles and
   models, review finding and closure counts when a review happened, material
   subagent use, and a workflow evaluation when the session taught something
   about an agent/model pattern. No prompts, transcripts, tool output, secrets,
   credentials or sensitive personal data, and no guessed model names, counts
   or subagent facts. Missing capture does not block an otherwise ready
   commit; say so in the response.
7. **Commit** (only when asked and ready): non-interactive git, repo-specific
   rules and `AGENTS.md` respected; one commit per repo where required, each
   hash reported. Files under `specs/` that belong to a separate docs or specs
   repo are committed there; the code-repo commit does not cover them.

## Output Contract

State whether the change is commit-ready, what you fixed first, which tests
or checks ran, whether docs and specs were in sync or updated, whether
workflow-learning capture was recorded, not applicable or still needs a
follow-up, and any blockers. For a commit: the repo or repos and their hashes.
If the user asked to commit but blockers remain, say so plainly and do not
commit.
