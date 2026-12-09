---
name: commit-workflow
description: Use when the user asks to commit changes, prepare current work for commit, or assess whether the worktree is ready. Inspect the diff, identify the intended scope, run appropriate checks, ensure docs, specs, and generated artifacts stay in sync, and commit only when the change is coherent and validated.
---

# Commit Workflow

Commit preparation is a workflow, not a single command: assess readiness,
bring the worktree into shape by fixing clear gaps, and commit once it is
ready. Use it for "commit this", "prepare this for commit", "is this ready to
commit?", "clean this up and commit it", "finalize these changes". For an
assessment without a commit, `commit-ready` is the narrower skill.

## Workflow

1. **Inspect**: `git status --short`, `git diff --stat`, targeted diffs;
   identify staged, unstaged and untracked files.
2. **Scope**: touched implementation, tests, docs, specs and generated files;
   complete or partial; assessment or commit; unrelated changes mixed in. If
   unrelated changes are present and the commit scope is unclear, ask before
   staging or committing; never commit unrelated files without the user's
   confirmation.
3. **Sync** is part of readiness, not cleanup. Check tests; feature or
   refactoring specs; `docs/`, `README.md`, app-local docs; ADRs, migration
   notes, changelogs, examples; API docs, schemas, configuration docs;
   generated artifacts, snapshots, codegen output, lockfiles. Make narrow
   updates the task or diff directly supports. Ask the user when an update is
   ambiguous, broad or would invent intent, and when the implementation looks
   inconsistent with the task, spec or docs (do not update docs to bless a
   possibly wrong change).
4. **Validate within the test budget** (agent-stuff
   `coordination/rules/common.md`, "Test budget"; owner 2026-12-09). The
   project's `AGENTS.md` or `CLAUDE.md` names the commands; a project rule that
   is narrower still, such as the emerge frontend's, wins.
   - Run the static checks (lint, types) and the affected tests: the test
     files of the touched code, of the code that uses it, and test files you
     edited.
   - Run the repo's full check command (`just check`, `make check`, `npm run
     check`, `bin/test`, `scripts/validate`) or a whole suite only when the
     user or brief names that run, or once when the effect cannot be narrowed
     (shared fixtures or conftest, test-runner or build configuration,
     dependency versions). A standing "the gates" or "the full gates" means
     this budget, not a suite.
   - A green run holds until the tree changes in something the checks see;
     never test the same tree twice. After a failure rerun what failed.
   - Runs that may take over about a minute go through `heavy-slot --
     <command>` (`~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot` when
     not on PATH), with any time limit inside the slot.
   - If checks modify files, re-inspect the diff.
5. **Reassess**: commit-ready only when the implementation is coherent, the
   relevant checks passed (skipped ones explained), tests are adequate for the
   scope, docs and specs match, generated artifacts are refreshed where
   required, and no known blocker remains. Never commit with a known sync gap
   or validation blocker.
6. **Commit** (only when asked and ready): stage only the intended files, a
   concise message that reflects the change, non-interactive git, local
   `AGENTS.md` and multi-repo rules respected (separate commits per repo where
   required).

## Output Contract

State whether the change is commit-ready, what you fixed first, which checks
or tests ran, whether docs, specs or generated artifacts were in sync or
updated, and any blockers. For a commit: the repo or repos, each hash, and the
message summary. If the user asked to commit but blockers remain, say so
plainly and do not commit.
