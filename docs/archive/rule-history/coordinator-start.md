# coordinator-start: history

Moved out on 2026-12-09 (skill diet, ops-meta
`reviews/harness-unhobbling-20261209.md`, findings 13 and 20).

- Owner decision 2026-11-16: the owner steers by talking into the coordinator
  session; the skill rebuilds state from the ledger, never from transcripts.
- Section 4 (one recurring job, replace stale prompts by first line) exists
  because an unversioned prompt could dispatch repo syncs that repos-autosync
  already handled (regression fixture `docs/fixtures/coordinator-start/cron-reload.md`).
- The file-flow periodic prompt v1 and the file-flow runner reference
  (feeder, autoround, automerge, Katharina clerks on the second Claude
  account) moved to `codex/skills/coordinator-start/file-flow.md` for the
  rollback window after the 2026-12-03 cutover (until about 2026-12-17). The
  second Claude account has been out of service since 2026-12-03.
- Work-app prompt versions: v2 at the cutover; v3 (2026-12-09) restarts clerks
  blocked by a temporary blocker; v4 (2026-12-09) is self-contained (manual
  usage reporting no longer points at the v1 prompt) and drops the
  `claude-katharina` pool.
