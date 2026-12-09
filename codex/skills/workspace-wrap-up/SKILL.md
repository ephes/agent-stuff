---
name: workspace-wrap-up
description: Use when the user asks to wrap up, finalize, commit, sync, promote, merge back, or push a multi-repo workspace, especially ops-control workspaces created by just workspace-create. Validate the touched repos, commit each repo separately, run configured workspace sync/promote commands, and report pushed refs without discarding user changes.
---

# Workspace Wrap-Up

Finalize work that may span several repositories of a local workspace:
readiness, commits, promotion and pushes. Use it for "wrap it up", "commit and
push everything", "merge this workspace back", "promote the workspace",
"finalize these changes".

## Safety rules

- No destructive commands (`git reset --hard`, `git checkout --`, `git clean`,
  forced worktree removal, force-push) unless the user asks for that exact
  operation; the workspace recipes' own `--force-with-lease
  --force-if-includes` push of a rebased workspace branch is theirs, not yours.
- Unrelated user changes are never overwritten, reverted or staged.
- An assessment request gets no commit or push. When commit, push or promote
  intent is ambiguous, report the wrap-up plan and ask.
- One commit per repository, non-interactive git, and the existing
  repo/workspace commands over ad hoc copying or manual branch surgery.

## Workflow

1. **Find the workspace and changed repos**: start from `pwd` and `git
   rev-parse --show-toplevel`; for ops workspaces also the workspace root,
   `ops-control`, an `ops-deploy` worktree if the workspace has one, and the
   service repos under `PROJECTS_ROOT` or `/Users/jochen/projects`. Run `git
   status --short` and `git diff --stat` in each.
2. **Load local rules**: root and repo-local `AGENTS.md`; for ops-control
   workspaces `references/ws-ops.md`, before any sync, promote or push.
3. **Separate** intentional changes from generated or unrelated ones: leave
   unrelated dirty files unstaged and name them; include formatter or
   generated output only when it is part of making the repo pass its checks.
4. **Validate** each changed repo with `commit-workflow` (static checks and the
   affected tests under the test budget; docs and release notes synchronized
   when behavior, workflow or usage changed). A check the local rules require
   is never skipped silently; report blockers.
5. **Commit**: stage only the repo's intentional change, concise
   present-tense message, report repo and hash.
6. **Sync, promote, push**: for ops-control workspaces the configured
   commands in `references/ws-ops.md` (fast-forward-only promotion); a repo
   outside the workspace promotion is pushed with normal git after checking
   branch and upstream state.
7. **Deploy** when the change alters runtime behavior on a host and the local
   definition of done asks for it. A routine deploy of an existing service
   (class A, `multi-agent-coordination` **Decision classes**) needs no owner
   approval: agents deploy themselves through ops-control, dry run first
   (`just pyinfra-check <service> [host]`, then `just deploy-one <service>`),
   then verify live. Every other live step (a new deploy path, a migration, a
   shared-service change, removing or retiring anything) is classified by
   **Decision classes** before it runs: class B needs the independent plan
   review first; removing a running service needs C-class owner intent; vital
   and protected services are never removed by agents.

## Output Contract

Report the repositories committed (hashes), pushed or promoted (target refs),
validation evidence, documentation and release-note status, dirty or unpushed
leftovers, and the deploy and live verification done (or why none was needed).
