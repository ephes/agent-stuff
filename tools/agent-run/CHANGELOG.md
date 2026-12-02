# agent-run changelog

## Unreleased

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
