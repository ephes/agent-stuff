---
name: coordinator-start
description: Use when (re)starting the owner's coordinator session in ~/projects/matters - after a restart, a crash, a compaction that lost track, or a new day ("Koordinator starten", "coordinator-start", "übernimm die Koordination"). Loads the coordination rules, reconstructs the owner's current mandate from the ledger, runs the periodic check once, reports a short German status in chat and sets up exactly one recurring 30-minute check.
---

# Coordinator Start

Restart procedure for the coordinator session in `~/projects/matters`. The
owner steers by talking into this session (owner decision 2026-11-16); this
skill rebuilds the working state from durable sources, never from old session
transcripts.

The coordination state lives in the work app since the cutover of 2026-12-03
(`~/.config/coordination/source` says `workapp`). Only after a rollback to the
file flow (window until about 2026-12-17; the file says `file` or is missing)
use [file-flow.md](file-flow.md) for the rules file, the v1.1 prompt and the
runner reference.

After a reboot of the Studio the 30-minute check is gone with the session:
coord-watchdog reports `host-rebooted` (note on `coord-watchdog`) until the
first heartbeat after the boot. Independently the after-reboot LaunchAgent
repairs ssh keys, tunnel and relay sync and restarts the runs the reboot
killed (`agent-run after-boot`), for up to 20 minutes after the login. Do not
assume it finished: read `~/.local/state/after-reboot/latest.txt` (or `work
notes reboot-resilience`) and act on `offen`, `Handgriff nötig`, `Hinweis`
and `missed` lines; runs it skipped or the work app refused are yours.

## 1. Load the rules

Load `multi-agent-coordination` and `work-ledger` (they reference
`cross-agent-review-cycle` for review gates). The owner's chat instructions
are authoritative and get recorded in the ledger (`multi-agent-coordination`,
**Planning and dispatch order**). The standing worker rules are
`~/projects/agent-stuff/coordination/rules/common.md` and `rules/std.md`
(versioned, changed only by commit and review); a brief references them as
binding instead of copying them.

## 2. Reconstruct the mandate

The owner's mandate (allowed repos, goals, exclusions, capacity limits,
duration) and later chat instructions are notes "owner chat <date>: ..." in
the ledger:

- `work show coordinator-mandate` and `work notes coordinator-mandate`
  (project `matters`). The newest note wins where notes conflict; a note with
  an end date has expired after it. Without the item, create it on the owner's
  first mandate (`work upsert coordinator-mandate --title "Koordinator: Auftrag
  des Owners" --summary "..." --project matters --stage implementing --owner
  claude --checked-at now`) and record each later instruction as a note.
- `work items` in stage `implementing`, `pushed` and `parked`, and the notes of
  items the mandate names. Nothing stays parked because of review rounds
  (owner 2026-12-09: "nie gefragt, nie geparkt"): a slice parked under the old
  round rule is re-dispatched within the mandate with the current review rule
  (`cross-agent-review-cycle`, **Review Until Diminishing Returns**) in its
  brief, without asking the owner.
- `work responses` for unconsumed owner answers.

Without a recorded mandate, say so in the status report and dispatch only what
the owner assigns in chat. Never widen a mandate on a scout's or worker's
suggestion.

## 3. Run the periodic check once, then report

Run the check below once now. Then report briefly in German in chat: the
mandate and its limits, quota per pool, what runs, bottlenecks (merge backlog,
blocked items, paused dispatch) and your next steps.

## 4. Schedule exactly one recurring check

Claude Code: start with `CronList` on every load, including when resuming a
session. This skill's jobs are those whose prompt starts with `Periodic
coordinator check (coordinator-start)`, including the old unversioned prompt.
The current prompt is the work-app prompt below (after a rollback: the v1.1
prompt in `file-flow.md`); a job whose first line differs from the current
prompt's first line, the other flow's prompt included, is stale.

- Keep one job whose first line matches exactly and whose schedule is
  `7,37 * * * *` and recurring.
- `CronDelete` by ID every other job with this skill's prefix, old versions and
  duplicates included. Leave unrelated jobs alone.
- If no current job remains, wait for the deletions to succeed, then
  `CronCreate` with `cron: "7,37 * * * *"`, `recurring: true` and the prompt
  verbatim. This also recreates an expired job.

Increment the version in the first line whenever the prompt changes, so a
resumed session replaces stale instructions. Run the same check whenever you
handle worker results; scheduled checks fire between turns.

## Periodic check prompt (work app)

```text
Periodic coordinator check (coordinator-start) v5 (work app).
Valid only while ~/.config/coordination/source says workapp; otherwise replace this job with the v1.1 prompt in
coordinator-start file-flow.md. The old directory ~/workspaces/ws-work-planning/coordination is frozen (read only).
0. Heartbeat: work heartbeat coordinator --note "periodic check" (coord-watchdog reports it after 45 minutes
   without one; never send it without running this check). It also prints "pacing: <pool>: pool behind, N slots
   free" for each pool where too little work runs: start up to N more workers on that pool from the mandate's
   next work this check (work usage pacing for the details; work usage recommend still admits each launch).
1. Usage: work usage status --max-age 30m --provider claude. usage-collect runs on studio and atlas. Otherwise read
   ~/.local/state/usage-collect/latest.txt on the host ("stale" = /usage printed no windows, e.g. HTTP 429, and the
   cached reading was sent with its older observed_at, or not sent when no newer) and report by hand from this
   session (never from an agent-run worker, whose claude token shim answers for the worker's account):
   env -u CLAUDE_CONFIG_DIR ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read --report --pool claude;
   ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read ~/.claude-katharina --report --pool claude-katharina;
   work usage collect-codex.
   Do not re-run the reader in a loop: the CLI does not ask again for up to ~50 minutes. Only if it cannot read the
   main account: read get_usage and report each weekly window it shows with
   work usage report --provider claude --pool claude --window "<window>" --used N --resets-at <iso> --observed-at now --source "claude-desktop get_usage".
2. work responses: act on each response that belongs to this coordinator, record the outcome, then work consume <id>.
   Leave responses that belong to other coordinators (e.g. the photos coordinator) unconsumed.
3. herdr --machine claascraft workspace list (look only; never type into panes from this check).
4. Runs: work flag list (dispatch_paused, account_override, scheduler_host, watchdog_primary, cutover_at);
   work run list --active (a heartbeat older than 15 minutes or progress unchanged for 60 is a hung run;
   coord-watchdog reports it too); work run list --unacknowledged --since <value of flag cutover_at> (imported runs
   keep their old acknowledgement state). For each: work run show <name> (report, handoff, cleanup, attempts), act on
   it (a worker's result into the ledger; a failed or unknown run: read the report/log tail, then work run restart
   <name>; a clerk blocked by a temporary blocker (unavailable reviewer or tool, a gate it could not fix) is
   restarted once the blocker clears, never left lying; review rounds are never a reason to stop; only a finally
   unmergeable handoff is released), then work run ack <name> --attempt <attempt_id> (a restart is a new attempt
   with its own ack). Watchdog: new notes on work item coord-watchdog and ~/.local/state/coord-watchdog/latest.json
   on the primary host (flag watchdog_primary, default studio). Repos: work show repos-sync-studio and
   work show repos-sync-atlas (hourly repos-autosync on each host; after 6 idle hours it starts its own agent for
   every leftover, matters included); relay open questions on them to the owner in chat with context; dispatch
   nothing for them unless an item stays blocked for a day without an agent.
5. Merging runs by itself: agent-run schedule (LaunchAgent, acts only on the host of flag scheduler_host, every
   minute) creates a clerk run merge-<job> for every implement run whose handoff is stored and starts queued clerk
   and implement runs; the work app decides limits (6 implement, 4 clerks, one integration per repo) and quota in
   start. Verify: work run list --kind clerk --active, and that implement runs with handoff_state stored do not
   pile up (work run list --kind implement --json). Failed clerk runs whose handoff is still open (not merged, not
   released) get work run restart once their blocker clears, also after their ack. A clerk with an unresolved
   intent: work run show merge-<job>, check the remote, work run resolve-intent merge-<job> --note "<evidence>".
   A handoff that will not be merged: work run release <job> --reason "dropped <why>". Supply: when a scout run
   finished, ~/projects/agent-stuff/tools/agent-run/bin/agent-run plan-round <scout> --dry-run, then without
   --dry-run (one implement run per repo, skip list and open repos excluded); new scouts and workers:
   work run create <name> --kind scout|worker --item <slug> --brief-file <file> --no-integrates, then start it
   detached on its host: nohup ~/projects/agent-stuff/tools/agent-run/bin/agent-run <name> >/dev/null 2>&1 &
   Keep implement runs queued before the Codex reset, within the owner's mandate. Stop all starts:
   work flag set dispatch_paused true --reason "<why>" (work flag clear dispatch_paused to resume).
6. Report briefly in German in chat only when something changed (finished runs, merges, pauses, failures,
   owner questions). Record owner instructions and outcomes in the ledger. Never read old session transcripts.
```

## Runner reference

- `agent-run` (agent-stuff `tools/agent-run`, README there) runs every kind of
  run (worker, scout, implement, clerk, weekly) on studio and atlas from its
  work-app record: the brief comes from the record, the report goes back with
  `finish`, an implementation ends with a checked bundle in the work app, and
  clerks merge from that bundle. LaunchAgents
  `de.wersdoerfer.agent-run-deliver` (both hosts, every 5 minutes: spool
  delivery, dead attempts, runs assigned to the host) and
  `de.wersdoerfer.agent-run-schedule` (every minute, acts only on the
  `scheduler_host`). Local state `~/.local/state/agent-run/`; `agent-run
  status [name]` shows the local attempts.
- Run records: `work run list|show|create|ack|restart|cancel|release|resolve-intent`,
  flags `work flag list|set|clear`, heartbeats `work heartbeat <agent>` and
  `work heartbeats` (work-ledger `docs/runs-api.md`).
- Watchdog: the `coord-watchdog` LaunchAgent on studio and atlas reads the work
  app (coordinator heartbeat, unacknowledged attempts, hung and unknown runs,
  usage freshness, load); only the host named by flag `watchdog_primary`
  reports while its own heartbeat is fresh. State in
  `~/.local/state/coord-watchdog/`.
