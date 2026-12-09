---
name: commit-ready
description: Use when the user asks whether current changes are ready to commit, asks for a pre-commit review, or wants commit readiness assessed without actually creating a commit. Inspect the diff, run appropriate checks, and verify tests, docs, specs, and generated artifacts are in sync.
---

# Commit Ready

Assessment-only readiness check: it evaluates readiness, names gaps, and may
fix clear, local sync issues when the user asked to prepare the work, but it
never runs `git commit`, even when the change is ready. Use it for "is this
ready to commit?", "check this before I commit", "do a pre-commit pass",
"review commit readiness", "make sure this is ready, but don't commit it". To
create a commit, use `commit-workflow`.

## Workflow

1. **Inspect**: `git status --short`, `git diff --stat`, targeted diffs;
   identify staged, unstaged and untracked files.
2. **Scope**: touched implementation, tests, docs, specs and generated files;
   complete or partial; unrelated changes mixed in. Call out unrelated changes
   explicitly and separate them from the likely intended commit.
3. **Sync**: look for follow-up needs in tests; feature or refactoring specs;
   `docs/`, `README.md`, app-local docs; ADRs, migration notes, changelogs,
   examples; API docs, schemas, configuration docs; generated artifacts,
   snapshots, codegen output, lockfiles. Code-only changes that leave these
   inaccurate are not ready. Do not bless ambiguous or likely wrong behavior by
   updating docs to match it; call out the mismatch. For an assessment, report
   issues rather than make broad edits.
4. **Validate within the test budget** (agent-stuff
   `coordination/rules/common.md`, "Test budget"; owner 2026-12-09). The
   project's `AGENTS.md` or `CLAUDE.md` names the commands; a project rule that
   is narrower still, such as the emerge frontend's, wins.
   - Run the static checks (lint, types) and the affected tests: the test
     files of the touched code, of the code that uses it, and test files that
     were edited.
   - Run the repo's full check command (`just check`, `make check`, `npm run
     check`, `bin/test`, `scripts/validate`) or a whole suite only when the
     user or brief names that run, or once when the effect cannot be narrowed
     (shared fixtures or conftest, test-runner or build configuration,
     dependency versions).
   - A green run holds until the tree changes in something the checks see;
     never test the same tree twice.
   - Runs that may take over about a minute go through `heavy-slot --
     <command>` (`~/projects/agent-stuff/tools/heavy-slot/bin/heavy-slot` when
     not on PATH), with any time limit inside the slot.
   - If checks modify files, inspect the updated diff.
5. **Assess**: commit-ready only when the implementation is coherent, the
   relevant checks passed (skipped ones explained), tests are adequate for the
   scope, docs and specs match, generated artifacts are refreshed where
   required, and no known blocker remains.

## Output Contract

Report whether the change is commit-ready, which checks or tests ran (and
which whole-suite runs were left out under the budget), whether docs, specs
and generated artifacts appear in sync, blockers, risks or ambiguous areas,
the next steps before a commit, and exactly what you changed if you made small
fixes. Do not commit.
