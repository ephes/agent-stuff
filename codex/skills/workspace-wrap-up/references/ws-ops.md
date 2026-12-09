# Ops Workspace Wrap-Up Rules

For workspaces created by `just workspace-create <name>` or `just
workspace-create-deploy <name>` (run in `/Users/jochen/projects/ops-control`;
recipes in `justfiles/workspace.just`).

## Workspace shape

- Root: `/Users/jochen/workspaces/ws-<name>`.
- `ops-control`: worktree on `workspace/<name>` by default.
- `ops-deploy`: only in a workspace created with an ops-deploy branch
  (`workspace-create-deploy`); `OPS_DEPLOY_PATH` then points at it and pyinfra
  installs it editable. Without it the workspace uses the pin in
  `requirements-ops-deploy.txt`.
- `ops-library` is archived (2026-11-17): new workspaces get no worktree, and a
  worktree left in an older workspace is neither synced nor promoted (its
  remote takes no push). Deployment logic, templates and defaults live in
  ops-deploy; ops-control holds secrets, inventory, environment configuration
  and pyinfra registrations (Ansible and `collections/` are gone since
  2026-11-16).
- `specs/`: symlink to `$OPS_META_PATH/specs`.
- Service repos (`nyxmon`, `fastdeploy`, `homelab`, ...) usually live under
  `/Users/jochen/projects`, unless `PROJECTS_ROOT` points at a workspace clone.

## Discovery

Inspect at least `git -C <workspace>/ops-control status --short`, the
workspace's `ops-deploy` worktree if present, and every service repo the task
named or the session touched (e.g. `git -C /Users/jochen/projects/nyxmon status
--short`, `.../fastdeploy`, `.../ops-meta`). Do not assume only ops-control
changed.

## Validation

From `ops-control`, run `scripts/show-path-overrides.sh`. Each changed repo's
`AGENTS.md`, `just --list` and docs choose its checks, within the test budget
(agent-stuff `coordination/rules/common.md`); for role or deploy changes the
workspace definition of done may require `just typecheck`, `just lint`, the
affected tests, deployment and live verification.

## Commit boundaries

- Commit `ops-control`, `ops-deploy`, `ops-meta` and service repos separately.
- If `specs/` changed, commit the backing `$OPS_META_PATH` repo, not the
  symlink path inside the workspace.
- Keep secrets and local env files out of commits.

## Pin changes

An ops-control commit that moves the ops-deploy pin is a pair (ops-control
`docs/AI_ASSISTANT_WORKFLOW.md`, "Handing off a pin change"): commit both
sides, run the contract tests the change touches with
`scripts/ops-deploy-pair.sh test -- scripts/pyinfra-uv.sh <test command>`
(`env -u OPS_DEPLOY_PATH` for the pin mode), and put the printed
`ops-deploy-pair ...` line into the report. ops-deploy is integrated first;
`just workspace-promote` processes it first and refuses an ops-control pin
that is not on ops-deploy `main` with a passing pair.

## Sync and promotion

From the workspace's `ops-control` worktree:

```bash
just workspace-sync               # fetch, rebase workspace branches on origin/main, push them
just workspace-promote            # fast-forward-only promotion to origin/main
just workspace-sync-and-promote   # both
```

They manage `ops-control` and, when `OPS_DEPLOY_PATH` is this workspace's own
ops-deploy worktree, `ops-deploy`; any other `OPS_DEPLOY_PATH` makes them
refuse before touching a repo. Repos with uncommitted changes are skipped and
the run exits non-zero. Service repos such as `nyxmon` are not promoted: push
them with their normal git workflow after checking branch and upstream state.

## Deploy

When runtime behavior on a host changes: `just pyinfra-check <service>
[host]` (dry run), then `just deploy-one <service>`, then live verification.
Routine deploys of existing services (class A) need no owner approval and no
backup step before the deploy (nightly backups cover it). Every other live
step (new deploy path, migration, shared-service change, removing or retiring
anything) is classified by `multi-agent-coordination` **Decision classes**
before it runs (B: independent plan review first; removing a running service:
C-class owner intent; vital and protected services: never by agents).

## Final report

Which repos the workspace promotion covered, which service repos were pushed
separately, any repo left dirty, uncommitted or unpushed, the pair line for a
pin change, and whether deployment and live verification were done or why
they were not needed.
