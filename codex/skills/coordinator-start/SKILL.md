---
name: coordinator-start
description: Use when (re)starting the owner's coordinator session in ~/projects/matters - after a restart, a crash, a compaction that lost track, or a new day ("Koordinator starten", "coordinator-start", "übernimm die Koordination"). Loads the coordination rules, reconstructs the owner's current mandate from the ledger, runs the periodic check once, reports a short German status in chat and sets up exactly one recurring 30-minute check.
---

# Coordinator Start

Restart procedure for the coordinator session in `~/projects/matters`. The
owner steers by talking into this session (owner decision 2026-11-16); this
skill rebuilds the session's working state from durable sources, never from
old session transcripts.

**Cutover (plan `coord-state-work-app`).** The coordination state moves from
the directory `~/workspaces/ws-work-planning/coordination` into the work app on
the evening the coordinator runs agent-stuff `coordination/CUTOVER.md`. Which
flow applies is one file per host: `cat ~/.config/coordination/source` prints
`workapp` from the cutover on; missing (or `file`) means the old flow. Sections
marked *until the cutover* describe the file flow and stay valid as long as the
switch says file (two weeks of rollback window after the cutover); sections
marked *from the cutover* apply once it says `workapp`.

## 1. Load the rules

Load `multi-agent-coordination` and `work-ledger` (they reference
`cross-agent-review-cycle` for review gates). Their rules apply unchanged; in
particular the owner's chat instructions are authoritative and get recorded in
the ledger (`multi-agent-coordination`, **Planning and dispatch order**).
Standing safety rules for every worker brief are in
`~/workspaces/ws-work-planning/coordination/katharina/_rules-common.txt`
(*until the cutover*) or `~/projects/agent-stuff/coordination/rules/common.md`
and `rules/std.md` (*from the cutover*: versioned, changed only by commit and
review); a brief references that file as binding instead of copying it.

## 2. Reconstruct the mandate

The owner's mandate (allowed repos, goals, exclusions, capacity limits,
duration) and later chat instructions live as notes "owner chat <date>: ..."
in the ledger:

- `work show coordinator-mandate` and `work notes coordinator-mandate`
  (project `matters`, the standing coordination item). The newest note wins
  where notes conflict; a note that names an end date has expired after it.
  If the item does not exist yet, create it on the owner's first mandate
  (`work upsert coordinator-mandate --title "Koordinator: Auftrag des Owners"
  --summary "..." --project matters --stage implementing --owner claude
  --checked-at now`) and record each later instruction as a note.
- `work items` filtered to stage `implementing`, `pushed` and `parked`, and the
  notes of items the mandate names, for work in flight. Nothing stays parked
  because of review rounds (owner 2026-12-09: "nie gefragt, nie geparkt"): a
  slice that an agent parked under the old round rule is re-dispatched within
  the mandate, and its brief carries the review-until-clean rule
  (`cross-agent-review-cycle`, **Review Until Clean**). Never ask the owner
  whether to continue it.
- `work responses` for unconsumed owner answers.

If no mandate is recorded, say so in the status report and dispatch only what
the owner assigns in chat. Never widen a mandate on a scout's or worker's
suggestion.

## 3. Run the periodic check once, then report

Run the check below once now. Then report in German in chat, briefly: the
mandate and its limits, quota per pool, what runs, bottlenecks (merge backlog,
autoround pause, blocked items) and the next steps you will take.

## 4. Schedule exactly one recurring check

Claude Code: start with `CronList` on every load, including when resuming a
session. Identify this skill's jobs by their prompt prefix
`Periodic coordinator check (coordinator-start)`, including the old unversioned
prompt. Pick the prompt for the current flow (`~/.config/coordination/source`):
v1 below *until the cutover*, v3 (work app) *from the cutover*. Compare the
stored prompt's first line with the first line of that prompt; a job with the
other flow's prompt counts as stale.

- Keep one job whose first line matches exactly and whose schedule is
  `7,37 * * * *` and recurring.
- Use `CronDelete` by ID for every other job with this skill's prefix,
  including old versions and duplicates. Leave unrelated jobs alone.
- If no current job remains, wait for the deletions to succeed, then use
  `CronCreate` with `cron: "7,37 * * * *"`, `recurring: true` and the prompt
  below verbatim. This also recreates an expired job.

Increment the version in the first line whenever the scheduled prompt changes,
so a resumed session replaces stale instructions. Run the same check whenever
you handle worker results. Scheduled checks fire between turns.

## Periodic check prompt (until the cutover: file flow)

```text
Periodic coordinator check (coordinator-start) v1.
0. Heartbeat: touch ~/workspaces/ws-work-planning/coordination/coordinator.heartbeat
   (coord-watchdog reports it after 45 minutes without a touch; never touch it without running this check).
1. Usage: work usage status --max-age 30m --provider claude. Exit 0: the Studio's usage-collect LaunchAgent keeps
   both Claude pools fresh (it runs work usage collect-codex too; a Codex reading is only as new as the last Codex session).
   Otherwise see why in ssh studio 'cat ~/.local/state/usage-collect/latest.txt' (every step's latest outcome and output)
   and report the stale pools by hand on the Studio:
   ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read --report --pool claude;
   ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read ~/.claude-katharina --report --pool claude-katharina;
   work usage collect-codex.
   Exit 3 / "stale" in latest.txt: /usage printed no windows (the reason names it, e.g. HTTP 429 when many
   sessions of one login poll the usage endpoint) and the reader read Claude Code's cached reading instead; its
   output says whether that was sent (with its real, older observed_at) or was not newer than the last cached
   reading sent for that login.
   Do not re-run it in a loop: the CLI does not ask again for up to ~50 minutes.
   Only if claude-usage-read cannot read the main account: read get_usage and report each weekly window it shows
   ("Weekly · all models", "Weekly · Fable", ...) with
   work usage report --provider claude --pool claude --window "<window>" --used N --resets-at <iso> --observed-at now --source "claude-desktop get_usage".
2. work responses: act on each response that belongs to this coordinator, record the outcome, then work consume <id>.
   Leave responses that belong to other coordinators (e.g. the photos coordinator) unconsumed.
3. herdr --machine claascraft workspace list (look only; never type into panes from this check).
4. Codex (~/workspaces/ws-work-planning/coordination/codex): feeder running (readlink feeder.lock; kill -0 that PID),
   queue length (queue.txt), running jobs (ps -axo pid,etime,command | grep '[r]un.sh'), tail autoround.log,
   autoround.off and autoround.pause (pause reason), autoround.state; finished reports = *.out containing
   "## Runner closeout" that are new since the last check. Katharina clerks (coordination/katharina):
   finished *.out reports and running run.sh jobs. After handling each finished katharina/<name>.out
   (merge-*.out included): touch ~/workspaces/ws-work-planning/coordination/acks/<name>
   (coord-watchdog reports reports unacknowledged for 30 minutes; a rerun of the same name needs a new touch).
   Read coordination/watchdog/latest.json and new lines of watchdog/notifications.log and act on open findings.
   Repos: work show repos-sync-studio and work show repos-sync-atlas (hourly repos-autosync on each host; after 6 idle hours it
   starts its own agent for every leftover, matters included). Relay open questions on these
   items to the owner in chat with context; dispatch nothing yourself unless an item stays blocked for a day without an agent.
5. Merging runs by itself (owner 2026-11-16: local handoff, nothing may lie around): coordination/katharina/automerge.sh,
   run by the feeder every loop, starts a clerk for every finished Codex job (parked.txt line whose <brief>.out has
   "## Runner closeout", not queued, not running) that is in neither codex/merged.txt nor codex/dropped.txt (up to
   KMAX=4 at once, one per repo, each job once). Verify that it runs: automerge.off is ABSENT, automerge.log has recent
   lines (starts, drops, quota state) and merged.txt/dropped.txt keep growing; read new merge-<job>.out reports.
   Backlog = finished jobs in neither file (no ls-remote; legacy jobs pushed before 2026-11-16 still count as merged
   once their branch is gone from GitHub). Start a clerk by hand only for a job automerge does not cover: listed in
   automerge.started, its clerk no longer running and no merged/dropped line (failed clerk), or while automerge.off
   exists. Then render merge-tpl.md like automerge.sh does (or write a brief like it: repos without overlap with
   running clerks, _rules-common.txt binding) and start it:
   cd ~/workspaces/ws-work-planning/coordination/katharina && nohup ./run.sh <name> > logs/<name>.runner 2>&1 &
   Keep the Codex queue from running dry before the Codex reset, within the owner's mandate.
6. Report briefly in German in chat only when something changed (finished jobs, merges, pauses, failures,
   owner questions). Record owner instructions and outcomes in the ledger. Never read old session transcripts.
```

## Periodic check prompt (from the cutover: work app)

```text
Periodic coordinator check (coordinator-start) v3 (work app).
Valid only while ~/.config/coordination/source says workapp; otherwise replace this job with the v1 prompt.
The old directory ~/workspaces/ws-work-planning/coordination is frozen (read only); never write there.
0. Heartbeat: work heartbeat coordinator --note "periodic check" (coord-watchdog reports it after 45 minutes
   without one; never send it without running this check).
1. Usage: work usage status --max-age 30m --provider claude. usage-collect runs on studio and atlas; otherwise
   read ~/.local/state/usage-collect/latest.txt on the host and report by hand as in v1 step 1.
2. work responses: act on each response that belongs to this coordinator, record the outcome, then work consume <id>.
   Leave responses that belong to other coordinators unconsumed.
3. herdr --machine claascraft workspace list (look only; never type into panes from this check).
4. Runs: work flag list (dispatch_paused, account_override, scheduler_host, watchdog_primary, cutover_at);
   work run list --active (running attempts; a heartbeat older than 15 minutes or progress unchanged for 60
   is a hung run, coord-watchdog reports it too); work run list --unacknowledged --since <value of flag
   cutover_at> (runs imported from the old directory keep their old acknowledgement state and are not
   handled again): for each run, work run show
   <name> (report, handoff, cleanup, attempts), act on it (a worker's result into the ledger; a failed or
   unknown run: read the report/log tail, then work run restart <name>; a clerk blocked by a temporary blocker
   (unavailable reviewer or tool, a gate it could not fix) is restarted once the blocker clears, never left
   lying; review rounds are never a reason to stop; only a finally unmergeable handoff is released), then
   work run ack <name> --attempt <attempt_id> (the attempt shown; a restart is a new attempt with its own ack).
   Watchdog: new notes on work item coord-watchdog and ~/.local/state/coord-watchdog/latest.json on the
   primary host (flag watchdog_primary, default studio). Repos: work show repos-sync-studio and
   work show repos-sync-atlas, as in v1.
5. Merging runs by itself: agent-run schedule (LaunchAgent, acts only on the host of flag scheduler_host, every
   minute) creates a clerk run merge-<job> for every implement run whose handoff is stored and starts queued clerk
   and implement runs; the work app decides limits (6 implement, 4 clerks, one integration per repo) and quota in
   start. Verify: work run list --kind clerk --active, and that implement runs with handoff_state stored do not
   pile up (work run list --kind implement --json). Blocked clerks: failed clerk runs whose handoff is
   still open (work run list --kind clerk --json; not merged, not released) get work run restart once their
   blocker clears, also after their ack. A clerk with an unresolved intent: work run show
   merge-<job>, check the remote, work run resolve-intent merge-<job> --note "<evidence>". A handoff that will
   not be merged: work run release <job> --reason "dropped <why>". Supply (replaces feeder/autoround): when a
   scout run finished, ~/projects/agent-stuff/tools/agent-run/bin/agent-run plan-round <scout> --dry-run, then
   without --dry-run (one implement run per repo, skip list and open repos excluded); new scouts and workers:
   work run create <name> --kind scout|worker --item <slug> --brief-file <file> --no-integrates, then start it
   detached on its host: nohup ~/projects/agent-stuff/tools/agent-run/bin/agent-run <name> >/dev/null 2>&1 &
   Keep implement runs queued before the Codex reset, within the owner's mandate. Stop all starts:
   work flag set dispatch_paused true --reason "<why>" (work flag clear dispatch_paused to resume).
6. Report briefly in German in chat only when something changed (finished runs, merges, pauses, failures,
   owner questions). Record owner instructions and outcomes in the ledger. Never read old session transcripts.
```

## Runner reference (from the cutover: work app)

- `agent-run` (agent-stuff `tools/agent-run`, README there) runs every kind of
  run (worker, scout, implement, clerk, weekly) on studio and atlas from the
  run record in the work app; the brief comes from the record, the report goes
  back with `finish`, a Codex or Claude implementation ends with a checked
  bundle in the work app (no clone handoff), and clerks merge from that bundle.
  LaunchAgents `de.wersdoerfer.agent-run-deliver` (both hosts, every 5
  minutes: spool delivery, dead attempts, runs assigned to the host) and
  `de.wersdoerfer.agent-run-schedule` (every minute, acts only on the
  `scheduler_host`). Local state `~/.local/state/agent-run/`;
  `agent-run status [name]` shows the local attempts.
- Run records: `work run list|show|create|ack|restart|cancel|release|resolve-intent`,
  flags `work flag list|set|clear`, heartbeats `work heartbeat <agent>` and
  `work heartbeats` (work-ledger `docs/runs-api.md`).
- Watchdog: the same `coord-watchdog` LaunchAgent on studio and atlas reads
  the work app (coordinator heartbeat, unacknowledged attempts, hung and
  unknown runs, usage freshness, load); only the host named by flag
  `watchdog_primary` reports while its own heartbeat is fresh. State in
  `~/.local/state/coord-watchdog/`.

## Runner reference (until the cutover: file flow)

- Watchdog (`agent-stuff/tools/coord-watchdog`, README there): the Studio
  LaunchAgent `de.wersdoerfer.coord-watchdog` checks the pipeline every 5
  minutes without an LLM (feeder, queue, `automerge.off` age, stuck and
  unacknowledged Katharina workers, usage freshness, this session's
  heartbeat, sustained load). A finding that persists 15 minutes gets one
  bounded headless diagnosis run (`coordination/watchdog/diag-*/summary.md`,
  may only restart a dead feeder) and one owner notification
  (`watchdog/notifications.log`, herdr, a note on work item
  `coord-watchdog`). State and last cycle: `watchdog/state.json`,
  `watchdog/latest.json`.

- Codex (ws-work-planning `coordination/codex/`): `run.sh <brief>` runs one
  Codex job from `<brief>.md` plus `COMMON.md` on `gpt-6.2-sol` at `medium`
  (a `codex-model: gpt-6.2-astra` or `codex-effort: high` line in the brief
  selects Astra or more effort; anything below GPT-6.2 is refused) and appends
  a runner closeout to `<brief>.out`; `feeder.sh` starts jobs from `queue.txt` (up to `MAX`,
  quota guard first; stop with `touch stop.flag`); `autoround.sh` refills the
  queue from scout rounds with the merge-backlog brake, one open branch per
  repo and the empty-round stop (`multi-agent-coordination`, **Quota
  pacing**); `queue.txt` is the operational Codex dispatch list. Start the
  feeder detached: `nohup ./feeder.sh >> feeder.log 2>&1 &` (its lock refuses
  a second copy). The brake limits are environment variables of the feeder
  (it passes them to `autoround.sh`): for example
  `BACKLOG_MAX=20 BACKLOG_HOURS=48 nohup ./feeder.sh >> feeder.log 2>&1 &`
  when the owner wants a looser brake; changing them means stopping the
  feeder (`touch stop.flag`, wait for it to exit, remove the flag) and
  starting it again.
- Automatic merge clerks (`coordination/katharina/automerge.sh`, header
  comment has the details): the feeder runs it first on every loop. Codex
  jobs commit on a local `codex-q/*` branch in their clone
  (`~/workspaces/ws-cx-<job>/<repo>`) and push nothing. For each finished job
  in neither `codex/merged.txt` nor `codex/dropped.txt` it renders
  `merge-tpl.md` to `merge-<job>.md` (clone path, branch, head SHA) and starts
  `run.sh merge-<job>`, at most `KMAX` (4, feeder environment) at once, never
  on a repo that a running clerk's brief names, and each job only once
  (`automerge.started`; remove a line to let it retry). A clone with nothing
  to hand off goes to `dropped.txt` directly. It skips starts while
  `claude-usage-read` reports the Katharina weekly usage at or above 90%
  (read on atlas when the local read fails), and skips that check (logged
  once) when the usage cannot be read. `touch automerge.off` disables it;
  starts, drops and skips are in `automerge.log`. The clerk merges locally,
  pushes only the integration branch and appends the job to `merged.txt` (or
  `dropped.txt` with the reason); `workspace-gc` then removes the Codex clone
  after 48 hours.
- Katharina clerks (`coordination/katharina/`): `run.sh <brief>` runs a
  headless Claude worker on the second account (`CLAUDE_CONFIG_DIR=
  ~/.claude-katharina`, Opus 5.5 by default, `MODEL=` overrides) from
  `<brief>.md`; output in `<brief>.out`, full log in `logs/<brief>.log`.
  Merge clerks create no remote branch. Only for a legacy job that still
  pushed its `codex-q/*` branch to GitHub (briefs from before 2026-11-16) the
  brief grants the one exception to the common rules' "never delete remote
  branches": that branch is deleted once its merge is verified, which is how
  the backlog brake sees a legacy job as merged.
  `_rules-common.txt` holds the binding safety rules (decision classes,
  B-class plan review, worktrees under `~/workspaces/ws-<slug>/`,
  `~/projects` read-only, gates, push checks, no secrets, no data deletion,
  resource limits, no transcript or home-wide scans, foreground work, German
  final report).
