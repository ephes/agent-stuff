---
name: coordinator-start
description: Use when (re)starting a coordinator session for a topic of the owner's topic tree - "coordinator-start <topic>" (a slug of the private topic list ~/.config/agent-stuff/topics.md such as podcast, buero-haushalt or auto, or a fixed-term topic), without a topic the Stamm (register key stamm, no subject topic) in ~/projects/matters - after a restart, a crash, a compaction that lost track, a new day, or in the other client (Claude Desktop or Happy) ("Koordinator starten", "coordinator-start podcast", "übernimm die Koordination"). Reads mandate and state from the work app's register of coordinations, registers or proposes this session as lead (a handover only with the owner's confirmation), sends the coord-<topic> heartbeat with place (client, host, user), runs the periodic check once, reports a short German status in chat and keeps exactly one recurring check.
---

# Coordinator Start

`coordinator-start <topic>` (re)starts the coordinator of one topic of the
topic tree in Claude Desktop or Happy; without a topic it starts the **Stamm**
(register key `stamm`, heartbeat `coord-stamm`, folder `~/projects/matters`).
The Stamm has no subject topic of its own (owner 2026-12-17): it keeps the
overview, agents and coordination, and covers every topic without a
coordinator, `agenten` included, without being registered as one. The owner's
daily selection is [Journal]'s (`coordinator-start journal`, owner
2026-12-17). The owner steers each
coordination by talking into its session (owner decision 2026-11-16); mandate
and state live in the work app's register of coordinations, the items and
their notes, never only in a chat, so any coordination can restart in either
client (ops-meta `reviews/koordinationen-vorschlag-20261216.md`, section 10
first; `reviews/steuerung-themenbaum-20261216.md`; work-ledger
`docs/design-coordinations-life.md` § 1).

Standing rules from the owner (16.12.):

- **All coordinators run on studio** as `jochen`, reachable from atlas. T3
  Code, Claude Desktop on atlas and Happy on atlas carry no coordination.
- For some topics **Happy** leads (connection "S", `jochen`@studio), for
  others **Claude Desktop**; the other client is the fallback route, not a
  standby. Work that runs as `vibe` is shown with its user, the coordinator
  stays `jochen`.
- **A handover happens only with the owner's confirmation** (section 6).
- [Journal] alone brings the owner the daily 0-5 points (section 7); the
  Stamm stays in charge of agents and coordination.

The coordination state lives in the work app since the cutover of 2026-12-03
(`~/.config/coordination/source` says `workapp`). Only after a rollback to the
file flow (window until about 2026-12-17; the file says `file` or is missing)
use [file-flow.md](file-flow.md) for the Stamm.

After a reboot of the Studio the recurring check is gone with every session:
coord-watchdog reports `host-rebooted` (note on `coord-watchdog`) until the
Stamm's first heartbeat after the boot, and `coord-stale` for every registered
coordination whose heartbeat is older than 2 hours. Independently the
after-reboot LaunchAgent repairs ssh keys, tunnel and relay sync and restarts
the runs the reboot killed (`agent-run after-boot`), for up to 20 minutes after
the login. Do not assume it finished: read
`~/.local/state/after-reboot/latest.txt` (or `work notes reboot-resilience`)
and act on `offen`, `Handgriff nötig`, `Hinweis` and `missed` lines; runs it
skipped or the work app refused are yours (the Stamm's).

## Topics

agent-stuff is public, so the topic list is not in this skill (owner
2026-12-17: no client names here). Read it from the private, chezmoi-managed
`~/.config/agent-stuff/topics.md` (dotfiles): one row per topic with slug,
title, session name and main projects (the topic tree, round 3; `auto` is a
sub-topic of `buero-haushalt` with its own coordination; each software
project belongs to exactly one topic). The registered coordinations, with
title, parent and projects, are `work coord list` / `work coord show
<topic>`; the register wins where it differs from the file. Neither has the
topic (file missing or no row, not registered): ask the owner for title and
projects before registering, and take the session name from the slug
(section 2).

A topic without a coordinator is covered by the Stamm. `agenten` gets its own
coordination (`coordinator-start agenten`) once enough work piles up there
(owner 2026-12-17); until then the Stamm does that work without being
registered as `agenten`.

`journal` (title `Journal`, session name `[Journal]`, project `journal`) is
the owner's fixed daily session (owner 2026-12-17): the owner talks to it about
the day; it writes the daily note with the owner, turns tasks into to-dos for
the topics' coordinations and shows the daily selection. It is registered like
a topic but coordinates no projects' work and dispatches no workers; its
folder, mandate and check prompt are in the `journal` skill, which it loads.

The **Stamm** is no topic of the tree: it registers under its own key
`stamm` with the title `Stamm`, without `--projects` (its projects stay with
their topics) and without `--parent`, and sends `coord-stamm`. Items with
project `stamm` are its own (overview). A fixed-term topic
(e.g. `weihnachten-2026`) gets its own slug and is archived when finished
(`work coord update <slug> --version N --archive`).

## 1. Load the rules

Load `multi-agent-coordination`, `work-ledger` and `work-session` (they
reference `cross-agent-review-cycle` for review gates); for `journal` also
`journal`. The owner's chat
instructions are authoritative and get recorded in the work app
(`multi-agent-coordination`, **Planning and dispatch order**). The standing
worker rules are `~/projects/agent-stuff/coordination/rules/common.md` and
`rules/std.md` (versioned, changed only by commit and review); a brief
references them as binding instead of copying them.

## 2. Place of this session

Note once: topic, client (`claude` for Claude Desktop, `happy` for Happy),
session id (`$CLAUDE_CODE_SESSION_ID`, also inside Happy), host (`hostname
-s`), user (`id -un`), folder (the working directory), and the session's link
if you know one. Not on studio, or not as `jochen`: say so to the owner and
do not register, propose or heartbeat until the owner confirms this place.

**Name the session** right at the start (owner 2026-12-17): the topic's
session name in square brackets, short, without "Koordination" in front:
`[Stamm]`, `[Büro-Haushalt]`, `[Auto]`, `[Podcast]`. The name is the
"Session name" column of `~/.config/agent-stuff/topics.md`; a topic without
one there (a fixed-term topic, or no file) takes its slug with each
dash-separated part capitalized and spelled-out umlauts restored
(`buero-haushalt` → `[Büro-Haushalt]`, `weihnachten-2026` →
`[Weihnachten-2026]`). How, by client:

- Claude Desktop: load the tool with ToolSearch
  `select:mcp__ccd_session_mgmt__set_session_title` and call it with the
  name.
- Happy, Codex, Pi: a title or rename tool the client offers (in Claude Code
  inside Happy: ToolSearch for "session title"); Pi takes a name only at its
  start (`pi --name "[Podcast]"`).
- No way to set it (no such tool, or the call fails): the first status
  message in chat starts with the name („[Podcast] Koordination läuft …"),
  so the owner can rename the session by hand.

The coordinator keeps this name while it works on single items itself
(`work-session` names only sessions without a coordination).

## 3. Register: read, then register, continue or propose

`work coord show <topic> --json` (exit 1 with HTTP 404: not registered).

- **Not registered** and the owner started this session for the topic:
  look at `work heartbeats` first. A fresh `coord-<topic>` heartbeat (under 2
  hours) whose note names another place means another session still
  coordinates it: ask the owner before going on. For the Stamm the same holds
  for the old unfenced `coordinator` heartbeat (under 45 minutes) when this
  session did not send it: a session still running the v5 prompt coordinates
  without a fence; and for a fresh `coord-agenten` heartbeat while `agenten`
  is not registered: a session still running the v6 prompt is the Stamm
  under the old key. Ask the owner to end it there first (or to run
  `coordinator-start` in that very session, which then registers itself);
  register only after the owner confirms it is gone. Otherwise register this
  session as lead:

  ```sh
  work coord register <topic> --title "<title>" [--parent buero-haushalt] \
    --projects <comma list from the topic list> --lead-client <client> --lead-host <host> \
    --lead-user <user> --lead-session <id> --lead-folder <folder> [--lead-link URL] \
    --fallback-client <the other client> \
    --mandate "<the owner's mandate in the owner's words>" --state "<state, section 4>"
  ```

  The Stamm: `work coord register stamm --title "Stamm" --lead-client ...`
  (no `--projects`, no `--parent`), mandate from `coordinator-mandate`
  (section 4).

  Registering is the cutover of this topic's heartbeat to versioned
  heartbeats. "exists, unchanged" means someone was faster: continue with the
  next cases. A project already in another coordination is refused: leave it
  out and tell the owner.
- **Registered, `lead.session` is this session** (a resumed session after a
  compaction or restart of the same session): you lead. Record the
  `version` as this session's fence.
- **Registered, another lead or none**: propose this session and ask the
  owner to confirm:

  ```sh
  work coord propose <topic> --client <client> --session <id> --host <host> --user <user> \
    [--link URL] --folder <folder> --reason "<why, one line>"
  ```

  Say in chat: „Die Koordination <topic> führt laut Register <client> auf
  <host> (Sitzung <id>, Lebenszeichen vor <n> min). Ich habe die Übernahme
  vorgeschlagen; bitte bestätige sie unter
  https://work.home.xn--wersdrfer-47a.de/coordinations/<topic>/.“ Until the
  register names this session as lead, work **read only** for the topic: no
  fenced writes, no `coord-<topic>` heartbeat, no dispatch; each check reads
  `work coord show <topic>` and takes the version once the lead is this
  session. Another session's open proposal (409): tell the owner; never
  withdraw someone else's proposal.

The version is this session's fence for its whole life: it never re-reads it
to keep writing. Every write for the topic carries `--coordination
<topic>@<version>` (or `WORK_COORDINATION`), every `work coord update` its
`--version`. `agent-run` (`plan-round`, starting a run) does not send the
fence yet: run it only after the check's fenced heartbeat succeeded, in the
same check, and create runs with `work run create ... --coordination
<topic>@<version>` first. Exit 1 with `coordination_replaced` (HTTP 412) means the owner
handed the topic to another session: stop writing for the topic, delete the
recurring job and tell the owner.

## 4. Mandate and state

- **Register**: `mandate` (what the coordination is responsible for, its
  limits) and `state` (where it stands). The owner's later chat instructions
  for the topic are recorded in the state or as notes on the items they
  concern; the newest instruction wins, one with an end date expires after
  it.
- **Stamm** additionally: `work show coordinator-mandate` and `work notes
  coordinator-mandate` (project `matters`), as before.
- **Items**: `work coord show <topic>` (counts), `work items --project
  <topic>` and `--project <each project>` at the open stages, `work items
  --needs-owner`, `work responses`. The Stamm (no projects of its own) reads
  `--project stamm`, `--project inbox` (to-dos without a clear topic, e.g.
  from [Journal]; it moves each to its topic) and, the same way, every topic
  without a lead: the
  topic list's topics not in `work coord list` (`agenten` included while it has
  none) and the register's active entries without a lead (fixed-term ones
  too), each with its projects. Nothing stays parked because of review
  rounds (owner 2026-12-09): a slice parked under the old round rule is
  re-dispatched within the mandate with the current review rule
  (`cross-agent-review-cycle`, **Review Until Diminishing Returns**).

Keep `state` current with one `work coord update <topic> --version N --state
"..."` when something material changed (at most once per check), in plain
German, under 2 000 characters:

```text
Ziel: ...
Stand (2026-12-16 18:40): ...
Offen: ...
Nächster Schritt: ...
Für Jochen: <item-slug> | <Frage> | <was passiert, wenn er wartet> | <Empfehlung> [| dringend]
```

The `Für Jochen:` lines are this coordination's nominations for the daily
selection (section 7); remove a line once it is answered or moot.

**Gaps.** First the register, the items, their notes ("Übergabe" notes,
`work-session`) and the owner's answers. Only when a concrete gap remains (a
decision the state or a note refers to but does not state), read the earlier
session's transcript, only the passages needed (Claude Code and Happy:
`~/.claude/projects/<folder>/<session-id>.jsonl` on the host; otherwise the
bucket `agent-sessions`), and write what you found into the state or a
note, so the next start does not need it. An instruction found only in a
transcript counts when the owner confirms it; never replay a conversation.
Without a recorded mandate, say so and act only on what the owner assigns in
chat. Never widen a mandate on a scout's or worker's suggestion.

## 5. Heartbeat, check once, report

Send the heartbeat with place at every check (stale after 2 hours,
coord-watchdog reports it):

```sh
work heartbeat coord-<topic> --version N --session <id> --note "<client> <host> <user> <folder>"
```

Unversioned (`work heartbeat coord-<topic> --note "<client> <host> <user>
<folder>"`) only while `work coord show <topic>` answered 404 (not
registered); a failed read is no reason to drop the version: keep sending the
pinned one and treat only an explicit `coordination_replaced` as replaced.
The Stamm sends `work heartbeat coordinator --note "periodic check"` as
well, **after** its fenced `coord-stamm` heartbeat succeeded (never while
only proposed): coord-watchdog's 45-minute check and the pacing hint come
from that one.

Run the check of section 8 once now. Then report briefly in German in chat:
place and version, mandate and its limits, what runs, bottlenecks (blocked
items, open owner questions, merge backlog, paused dispatch), and your next
steps; the Stamm adds quota per pool.

## 6. Handover only with the owner's confirmation

- The lead moves only by a proposal (`work coord propose`) that the owner
  confirms on the coordination page. Never by registering again, by editing
  lead fields, or by sending another session's version.
- The owner asked for this session (started it for the topic): propose,
  as in section 3. A session that only notices another coordination's stale
  heartbeat (`coord-stale` from the watchdog, a stale register entry) offers
  it in chat („Die Koordination <topic> hat seit <n> h kein Lebenszeichen.
  Soll ich sie hier übernehmen?“) and proposes only on the owner's yes.
- Before a planned move to the other client, the current lead writes the
  state and a handover note on the items in flight (`work-session`, section
  3) and releases the items it no longer works on.
- After the confirmation the new lead registers its version (section 3) and
  starts its heartbeat; the old session's next fenced write gets 412 and it
  stops.

## 7. Daily selection: coordinations nominate, [Journal] presents

- **Topic coordinators and the Stamm** keep their candidates in the `Für
  Jochen:` lines of their state: threatening deadlines, big consequences,
  blocked follow-up work, decisions only the owner can make; age alone is not
  a reason. A new urgent one is marked `dringend`. None of them sends the
  owner a daily list of its own (owner 2026-12-17: the Stamm no longer does).
- **[Journal]** (`journal` skill, section 4) brings the owner **0 to 5 points
  a day** in the owner's first conversation of the day, again the same day
  only for a new `dringend` line, and records exactly what it showed with
  `work daily record` (note „Tagesauswahl …“ or „Dringend …“).
- The owner's answers given in [Journal] arrive as notes „Antwort von Jochen
  (Journal, <date>) auf „<question>“: …“ on the item (other notes from
  [Journal] start „Jochen im Journal“ and answer nothing). At every check each
  coordination reads the notes of its items that are in its `Für Jochen:`
  lines or in a daily selection of the last 7 days (`work daily show --day
  <day>`); an answer is new while no note „Antwort bearbeitet …“ names it by
  its date and question. It acts on each new answer, writes `work note <slug>
  "Antwort bearbeitet (<topic>, <date>) zur Antwort vom <answer's date> auf
  „<question>“: <what was done>"` and removes only the `Für Jochen:` line
  that answer settles.
- Urgent with no open session should reach the owner by Telegram (owner
  16.12.); that route is not built: until it is, the point waits for
  [Journal]'s next check or conversation.

## 8. Schedule exactly one recurring check

Claude Code (Claude Desktop or Happy): start with `CronList` on every load,
including when resuming a session. This skill's jobs are those whose prompt
starts with `Periodic coordinator check (coordinator-start)`, including the old
unversioned prompt. The current prompt is the Stamm prompt below for the Stamm,
the journal prompt in the `journal` skill (section 5) for `journal`, and the
topic prompt for every other topic (after a rollback: the Stamm's v1.1 prompt
in `file-flow.md`); a job whose first two lines differ from the
current prompt's first two lines (version, topic, session, fence) is stale.

- Keep one job whose first two lines match exactly and whose schedule is
  `7,37 * * * *` (Stamm), `27,57 * * * *` (`journal`) or `17,47 * * * *`
  (other topics), recurring.
- `CronDelete` by ID every other job with this skill's prefix, old versions,
  other topics and duplicates included. Leave unrelated jobs alone.
- If no current job remains, wait for the deletions to succeed, then
  `CronCreate` with the schedule, `recurring: true` and the prompt verbatim,
  placeholders filled in. This also recreates an expired job, and a job whose
  fence changed (a confirmed handover to this session).

A client without recurring jobs (Codex) runs the check at each owner turn
and tells the owner that the sign of life goes stale between turns.

Increment the version in the first line whenever a prompt changes, so a
resumed session replaces stale instructions. Run the same check whenever you
handle worker results; scheduled checks fire between turns.

## Periodic check prompt (Stamm, work app)

```text
Periodic coordinator check (coordinator-start) v8 (work app, Stamm stamm).
Fence: stamm@<version> session <session id> (<client> <host> <user> <folder>); "unregistered" before registration.
Valid only while ~/.config/coordination/source says workapp; otherwise replace this job with the v1.1 prompt in
coordinator-start file-flow.md. The old directory ~/workspaces/ws-work-planning/coordination is frozen (read only).
0. Fence first. Proposed (waiting for the owner): work coord show stamm --json; once lead.session is this
   session, recreate this job with its version (coordinator-start section 8); until then read only: no heartbeat,
   no write, no dispatch, and step 8 reports in chat only (nothing recorded in the work app). Lead: work heartbeat coord-stamm --version <version> --session
   <session id> --note "<client> <host> <user> <folder>" (unregistered, i.e. work coord show stamm said 404:
   --note only; a failed read keeps the version). Exit 1 with coordination_replaced (HTTP 412): the owner handed
   the Stamm to another session; send nothing more, CronDelete this job and say so in chat. Only after that
   heartbeat succeeded: work heartbeat coordinator --note "periodic check" (coord-watchdog reports it after 45
   minutes without one; never send it without running this check). It also prints "pacing: <pool>: pool behind,
   N slots free" for each pool where too little work runs: start up to N more workers on that pool from the
   mandate's next work this check (work usage pacing for the details; work usage recommend still admits each
   launch). Every write of this check carries --coordination stamm@<version>; agent-run does not send it, so
   run agent-run only after this step succeeded.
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
2. work responses: act on each response that belongs to the Stamm (items of project stamm, items of topics without
   a registered lead, agenten included while it has none, items the mandate names), record the outcome, then
   work consume <id>. Leave responses that belong to a topic with a registered lead unconsumed. [Journal]
   answers: for the Stamm's items in its "Für Jochen:" lines or in a daily selection of the last 7 days (work daily
   show --day <day>): work notes <slug>; each note "Antwort von Jochen (Journal, <date>) auf „<question>“" that no
   "Antwort bearbeitet ..." note names by date and question is new: act on it, note "Antwort bearbeitet (stamm,
   <date>) zur Antwort vom <date> auf „<question>“: ...", drop only the line it settles (coordinator-start
   section 7). Inbox: work items --project inbox (open stages): for each to-do, work show <slug> --json; still
   open and still in inbox: work upsert <slug> --project <topic> --expect-updated-at <updated_at> --checked-at
   now (a 409: read again and decide anew), or keep it with the Stamm when no topic fits.
3. herdr --machine claascraft workspace list (look only; never type into panes from this check).
4. Runs: work flag list (dispatch_paused, account_override, scheduler_host, watchdog_primary, cutover_at);
   work run list --active (a heartbeat older than 15 minutes or progress unchanged for 60 is a hung run;
   coord-watchdog reports it too); work run list --unacknowledged --since <value of flag cutover_at> (imported runs
   keep their old acknowledgement state). For each: work run show <name> (report, handoff, cleanup, attempts), act on
   it (a worker's result into the ledger; a failed or unknown run: read the report/log tail, then work run restart
   <name>; a clerk blocked by a temporary blocker (unavailable reviewer or tool, a gate it could not fix) is
   restarted once the blocker clears, never left lying; review rounds are never a reason to stop; only a finally
   unmergeable handoff is released), then work run ack <name> --attempt <attempt_id> (a restart is a new attempt
   with its own ack). One handler per run, also for step 5 (handoffs, scout rounds): clerk runs (merge-*) are always the
   Stamm's, whatever their item; any other run whose item belongs to another topic with a registered lead (project <topic> or one of its projects) is that coordinator's, fresh or stale; leave
   it, and for a stale lead offer the takeover (step 6). Runs of stamm items and of items without a registered
   lead (agenten included while it has none) are the Stamm's. Watchdog: new notes on work item coord-watchdog and ~/.local/state/coord-watchdog/latest.json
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
6. Coordinations: work coord list. An open handover waits for the owner: remind the owner once in chat. A coordination
   whose sign of life is stale (or a coord-stale note on coord-watchdog): offer it in chat ("Soll ich sie hier
   übernehmen, oder startest du sie neu?"), never take it over unasked (coordinator-start section 6).
7. Report briefly in German in chat only when something changed (finished runs, merges, pauses, failures,
   owner questions). Record owner instructions and outcomes in the work app (state, item notes). Read an old
   session transcript only for a concrete gap, only the passages needed (coordinator-start section 4).
```

## Periodic check prompt (topic)

```text
Periodic coordinator check (coordinator-start) topic v2 (<topic>).
Fence: <topic>@<version> session <session id> (<client> <host> <user> <folder>); "proposed" while waiting for the owner.
0. Proposed: work coord show <topic> --json; once lead.session is this session, recreate this job with its version
   (coordinator-start section 8) and continue; until then read only: no write of any step, report in chat only.
   Lead: work heartbeat coord-<topic> --version <version> --session <session id> --note "<client> <host> <user> <folder>".
   A failed read or call is no replacement: keep the version. Exit 1 with coordination_replaced (HTTP 412): the
   owner handed <topic> to another session; send nothing more, CronDelete this job and say so in chat. Every write
   for <topic> carries --coordination <topic>@<version>.
1. work responses: act on the responses for items of <topic> (project <topic> or one of its projects), record the
   outcome, then work consume <id>. Leave all others unconsumed. [Journal] answers: for <topic>'s items in the
   state's "Für Jochen:" lines or in a daily selection of the last 7 days (work daily show --day <day>): work notes
   <slug>; each note "Antwort von Jochen (Journal, <date>) auf „<question>“" that no "Antwort bearbeitet ..." note
   names by date and question is new: act on it, note "Antwort bearbeitet (<topic>, <date>) zur Antwort vom <date>
   auf „<question>“: ...", drop only the line it settles (coordinator-start section 7).
2. Items of <topic>: work items --project <topic> and --project <each project> (open stages): new ideas and to-dos
   handed to the coordinator, items whose session went stale with work left (work-session), deadlines and wished
   dates within 7 days, blocked items. Act within the mandate; questions only the owner can decide become
   decisions on the item.
3. Runs of <topic>'s items (only those; clerk runs are the Stamm's): work run list --active and --unacknowledged;
   act and ack as multi-agent-coordination says. Dispatch only within the mandate (work run create ...
   --coordination <topic>@<version>, then agent-run, only after step 0 succeeded in this check); clerks, the
   scheduler, usage, watchdog and repos-sync stay with the Stamm.
4. State: when something material changed, one work coord update <topic> --version <version> --state "..." (Ziel,
   Stand, Offen, Nächster Schritt, "Für Jochen:" lines for [Journal]'s daily selection; "dringend" for urgent ones).
5. Report briefly in German in chat only when something changed. Record owner instructions in the state or on the
   items. Read an old session transcript only for a concrete gap, only the passages needed (coordinator-start
   section 4).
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
- Register: `work coord list|show|register|update|propose|withdraw`, daily
  selection `work daily record|show` (work-ledger README, *Coordinations*,
  *Daily selection*).
- Watchdog: the `coord-watchdog` LaunchAgent on studio and atlas reads the work
  app (Stamm heartbeat, every `coord-<topic>` heartbeat, unacknowledged
  attempts, hung and unknown runs, usage freshness, load); only the host named
  by flag `watchdog_primary` reports while its own heartbeat is fresh. State in
  `~/.local/state/coord-watchdog/`.
