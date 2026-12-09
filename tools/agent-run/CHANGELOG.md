# agent-run changelog

## Unreleased

- A clerk's closing section now carries two per-attempt overrides of its saved brief: every attempt
  works in its own fresh worktree `<checkout>-$AGENT_RUN_ATTEMPT` (a checkout an earlier attempt left,
  for example after a blocker, is never reused or removed), and the review rule of owner 2026-12-09
  (fix and re-review until the last round is clean; never park; never ask the owner about review
  rounds). The closing section is composed per attempt, so clerk runs created before this change
  get both on their next attempt.
- Fix: a run's effort reaches the worker. The work app's start answer carried the reservation's
  pool defaults in `dispatch` (worker effort empty), so every Claude worker logged `effort=-` and
  ran with the `claude -p` default although the run was created with `--effort medium`. The runner
  now takes an empty `dispatch` model or effort from the start answer's `attempt` (where the work
  app records the run's own effort); a non-empty `dispatch` value still wins (reviews: `high`).
  Codex runs had the same gap (`model_reasoning_effort` fell back to the brief header or
  `medium`).
- The main Claude account (`claude` pool) takes a long-lived token from
  `~/.config/claude-main/oauth-token` where readable, like `claude-katharina` does, so unattended
  runs on atlas do not depend on an expiring interactive sign-in. The `claude-katharina` account is
  no longer used (owner, 2026-12-03); the work app's host pools offer only `claude` and `codex`. `CUTOVER.md` clears the `account_override` the import takes over
  from `katharina/account.main` (2099 since 2026-12-03), so Codex keeps scouts and reviews.
- Tests: the Telegram-bot-token fixture is built at runtime instead of one literal (GitHub secret
  scanning flagged the synthetic value on 2026-12-02; it was never a real token; the alert is closed as "used in tests"). The coordination test gate now scans
  every tracked file: no secret-shaped literal or file name outside `tests/`, and no Telegram
  bot token anywhere.
- `import`: the cutover import of the old coordination directory (plan coord-state-work-app § 4
  Phase 3 steps 2-3): classification by the plan's precedence, clerks with parent, open Codex
  handoffs bundled from their clones after the secret check (optional local fetch proof), the old
  ack rule, a per-job reconciliation list and the unresolved count; dry run by default, `--apply`
  refuses while a case is unresolved or an old run process is alive on studio or atlas, sets the
  flag `cutover_at`, imports idempotently by name, proves every open handoff through the work app
  and takes `account.main` over as `account_override` only when it is in the future.
- `rollback-handoff`: the rollback window's way back for a stored handoff (clone, `codex-q/<job>`,
  `.md`, `.out` with closeout, parked line).
- `coordination/CUTOVER.md`: the cutover runbook with checks and the rollback steps.

- New tool: one runner for coordination runs against the work app's runs API
  (work-ledger `docs/runs-api.md`): `agent-run <name>`, `deliver`, `resync`, `gc`,
  `schedule`, `plan-round`, `intent`, `integrated`, `status`, `check-secrets`. Per-name
  `flock`, attempt directories per `attempt_id` (0700/0600, atomic writes), worker in its
  own process group registered as `running` before it may start, heartbeats with cancel,
  `result.json` written by the waiting runner before `finish`, spool and delivery after a
  work-app outage, dead-attempt detection by pid and start time plus empty group, resync
  after a restore, 14-day retention after the confirmed finish. Claude and Codex launch as
  `coordination/katharina/run.sh` and `coordination/codex/run.sh` did (account from the work
  app's admission, atlas token shim, nice 5, Codex sandbox flags, `codex-quota-guard` right
  before a Codex start). Implementation runs hand off a `git bundle` after an object-level
  secret check (`git rev-list --objects`, binaries included) and a fetch proof from a fresh
  clone; clerks record their integration intent in a local journal and the work app before
  pushing. Not in operation until the cutover.
