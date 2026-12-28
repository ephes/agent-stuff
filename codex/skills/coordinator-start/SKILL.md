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
the login; points still open then are taken up again every 10 minutes. It queues `coordinator-start <topic>` for eligible local Happy
leads and records the result for each registered local lead. Read
`~/.local/state/after-reboot/latest.txt` or `work notes reboot-resilience`.
The Stamm handles the infrastructure findings and runs that were skipped or
refused. Show the owner any coordination lines that ask them to open a session
and send `coordinator-start <topic>`.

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
session id, host (`hostname -s`), user (`id -un`), folder (the working
directory), and the session's link if you know one. The session id is
`$CLAUDE_CODE_SESSION_ID`; where it is empty (Happy, owner 2026-12-17), it is
the Happy agent id that `agent_me` returns (a CUID2: lowercase letters and
digits, as Happy's API requires; after-reboot sends only to such ids). Use that id everywhere
this skill says `<session id>` (register, proposal, heartbeat, fence line).
Not on studio, or not as `jochen`: say so to the owner and do not register,
propose or heartbeat until the owner confirms this place.

**Happy: a task, never a thread** (owner 2026-12-17). A coordination in Happy
runs as a Happy **task** (or a bot), never as an ordinary thread ("New
thread"): Happy creates sub-sessions (`create_subtask`) only from tasks,
bots and subtasks, and in a thread it fails with "Only a bot, a task, or
another subtask can create a subtask". A coordination started in a thread
tells the owner so at once, in its first message, and proposes the move:
„Diese Koordination läuft in einem Thread; Unter-Sitzungen gehen hier nicht.
Bitte lege sie als neuen Task an (Name gleich beim Anlegen: [<Topic>]) und sag
dort `coordinator-start <topic>`.“ A session in a thread then stops the
start there: it does not register, propose, send a heartbeat or plan a chain,
reports at most a read-only status (`work coord show <topic>`, the open
items) and waits for the task. How the owner starts one: in Happy „neuer Task“, the name (`[Podcast]`)
given right when creating it, then `coordinator-start <topic>` as the first
message. A coordination that opens a task itself (`create_task`) passes the
name there.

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
- Happy: no tool renames a session (owner 2026-12-17). The name is given
  when the task is created (by the owner, or in `create_task`), or the owner
  sets it by hand. A session without the right name says so in its first
  status message, which starts with the name, and asks the owner to set it.
- Codex, Pi: a title or rename tool the client offers; Pi takes a name only
  at its start (`pi --name "[Podcast]"`).
- No way to set it (no such tool, or the call fails): the first status
  message in chat starts with the name („[Podcast] Koordination läuft …"),
  so the owner can rename the session by hand.

The coordinator keeps this name while it works on single items itself
(`work-session` names only sessions without a coordination).

## 3. Register: read, then register, continue or propose

`work coord show <topic> --json` (exit 1 with HTTP 404: not registered).
`<id>` below is the session id of section 2 (in Happy the agent id).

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
`--version`. `agent-run` (`plan-round`) does not send the
fence yet: run it only after the check's fenced heartbeat succeeded, in the
same check, and create runs with `work run create ... --coordination
<topic>@<version>` first. Exit 1 with `coordination_replaced` (HTTP 412) means the owner
handed the topic to another session: stop writing for the topic, end the
recurring check (section 8) and tell the owner.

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
  `--project stamm`, `--project inbox` (legacy unsorted to-dos; it moves
  each to its topic. New unclear items go to [Journal]) and, the same way, every topic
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

In Happy the note ends with the chain's pending check, `next <slot> by
<agent id>` (section 8, Happy). Unversioned (`work heartbeat coord-<topic> --note
"<client> <host> <user> <folder>"`) only while `work coord show <topic>` answered 404 (not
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

### Lage: date, subscriptions and approvals

Every coordination gets the **Lage** without asking for it (owner 2026-12-27;
[`tools/lage`](../../../tools/lage/README.md)): weekday, date and time, and for each subscription
the usage with the age of its reading, the next weekly reset and what the
owner allowed, each with its full date. In Claude Desktop a hook adds it to
every owner message and `coord-check` prints it at every check; in Happy it is
the task folder's `AGENTS.md`, which Happy hands over with the next message (up to
5 minutes old: when an approval or a stop begins or ends today, run `lage show` before you start
new work on it).
Missing or marked `ACHTUNG`: run
`~/projects/agent-stuff/tools/lage/bin/lage show`, say so in chat, and repair
it or tell the Stamm.

- **The Lage decides, not a note.** Before you hold work back or start it
  because of a deadline or an approval, compare its full date with the
  Lage's date. A clock time without a date in a state, a note or a summary is
  no valid deadline (on Sunday 27.12.2026 work was held back over a "20 Uhr"
  that had been Thursday's).
- **The owner's newer word wins, and is recorded at once**, by the
  coordination that heard it, with the owner's words and full dates:

  ```sh
  work flag set approval.<pool> "erlaubt: <what for>" --reason "Jochen, <date>: „<words>“" \
    --starts-at 2026-12-23T09:00:00+01:00 --expires-at 2026-12-24T20:00:00+01:00
  ~/projects/agent-stuff/tools/lage/bin/lage refresh
  ```

  `gesperrt: <what>` records a stop, `approval.<pool>.<subject>` an approval
  for one matter only (`approval.claude-katharina.rekorder`), `--no-expiry` one
  whose end the owner did not name. "Bis zum Reset" is the reset's date from
  the Lage. Leave an ended approval in place: it then shows as expired.
- `UNBEKANNT` means that nothing is recorded: ask the owner once when it
  matters for the next step, never derive it from old notes.
- **Deadlines carry weekday and date** everywhere ("bis Do 24.12.2026,
  20:00"). `work coord update --state` refuses one without a date; in chat,
  notes and briefs you see to it yourself.

### Coordination inbox

On startup and every check, immediately after a successful fenced heartbeat,
read `work inbox --coordination <topic> --json` (including `stamm` and
`journal`). Group `entries` by item, even closed items. A failed or truncated
read needs another read before acting. A proposed or unregistered session
cannot acknowledge. Read `recent_transfers` in `work coord show <topic> --json`
for work that moved. Follow the current project.

The app delivers a named topic without a registered lead directly to the
`stamm` inbox. The Stamm handles and confirms those entries as its own.
A registered lead with a stale heartbeat keeps its inbox. New unclear
intake uses project `journal` and goes to Journal.

1. Read `work show <slug> --json` and `work notes <slug> --json`. Match
   `entry.note` to the note id on the source, then follow `merged_into`.
   Check the evidence first after an interruption. Never repeat an external
   action merely because its receipt is open. The owner's latest clear
   instruction within the mandate wins. Record unresolved conflicts and
   the next step on the item and leave the receipt open.
2. Immediately before a consequential action recheck the item, notes and
   `work inbox --item <slug> --json`. A stop suspends the action. The lead
   responsible for a running worker also stops it and verifies the outcome.
   Only the primary lead updates the shared item (`--expect-updated-at`,
   re-read on 409). An `additional` recipient checks only its own consequences.
   Leave a result reference. Update affected subjects with sources and check
   date, remove settled nominations in the single state update of this check.
3. Only after the changes succeeded, confirm each reviewed **entry id** with
   `work inbox ack <id> --coordination <topic>@<version> --result "<reference>"`.
   Use the version pinned at startup. On 412 stop as in section 3. On 409
   re-read the item and inbox. A project change can transfer a receipt.
   Never acknowledge a later correction by association. Keep `work consume`
   for app responses and `work run ack` for runs.

The Stamm also reads `work inbox --overdue --json` across all topics.
For entries older than 60 minutes, handle its own and remind each other lead
once per entry by reference. Check the notes for an earlier reminder and
record delivery with the entry id in a quiet note. If the delay continues,
report the failure even with a fresh heartbeat. Section 6 governs takeovers.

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
  `work daily record` (note „Tagesauswahl …“ or „Dringend …“). Journal also
  reads the morning bundle and asks routing questions in sections 3 and 5
  of its skill.
- Handle marked corrections and answers through the inbox (section 5),
  including free text and multiple answers on one day. Skip all marked
  notes in the legacy text check, even after acknowledgement. For older
  unmarked „Antwort von Jochen (Journal, <date>) auf „<question>“: …“
  notes, first check whether the result already exists. At every check each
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

### Mail to-dos (campaign `mail`)

daybook's mail check on atlas (and an interactive session, `work-session`
section 1, **Mail items**) puts each open mail thread as a to-do `mail-<8
hex>` with `--campaign mail` into the project of the coordination it belongs
to, owner the same key; only a coordination with a registered lead is a
target, and unclear ones (also a topic whose coordination has no lead) go to
`journal`, where [Journal] asks the owner (plan `mail-eingang-modell`, ops-meta
`reviews/mail-eingang-plan-20261217.md` 3.6). A topic coordination finds them
in its periodic check with its other items (`work items --project <topic>
--campaign mail --stage open,active,blocked`) and:

- **looks at each** new or changed one (`work show`, `work notes`: the
  summary, the next step, a deadline proposal, the notes of later mails) and
  nominates a `Für Jochen:` line (section 4) only where an answer, a
  deadline or a decision of the owner's is due; the rest waits on the item.
  An „Antwort von Jochen (Journal, …)“ note on a mail to-do (the answer that
  moved it here from `journal`, with what else the owner said) is handled
  under section 5 if marked, otherwise under section 7 regardless of age.
- **writes no draft and no mail text** until the owner asks for one in that
  matter, and sends nothing (`work-session` section 0: an agent's text is
  not an answer). A draft or reading the mail itself needs the interactive
  mail session on atlas, where Mail.app runs; the coordination starts it only
  on the owner's word;
- **closes one the mail check reports as done**: its next action, or the
  newest note from daybook, says „laut Mail-Prüfung erledigt“, no later
  note reports a new mail or action, nothing else on the item is open, and
  nothing on it shows that the only reply is an agent's text or draft. Then
  `work note <slug> "Ergebnis: laut Mail-Prüfung erledigt (<date>)"` and
  `work upsert <slug> --stage done --expect-updated-at <updated_at>
  --checked-at now` (fenced, like every write). daybook only reports it and
  never closes a mail to-do itself;
- **merges** an ordinary to-do of its own that names the same mail (date,
  counterparty; one [Journal] or a session made without the `Message-ID`)
  into the new mail to-do: `work merge <slug> --into <mail item>`;
- **moves one that belongs elsewhere** (only to a coordination with a
  registered lead, else to `journal`): `work upsert <slug> --project <other
  topic> --owner <other topic> --expect-updated-at <updated_at> --checked-at
  now` and a note why; unclear: `--project journal --owner journal`. A
  coordination that gets a new key or is split moves its open mail to-dos to
  the new key the same way, once.

## 8. Schedule exactly one recurring check

### Claude Desktop (`coord-check` as a background command)

No recurring job here: while a session has one (`CronCreate`, `/loop`),
Claude Desktop starts no new sessions out of it, which blocks the owner over
Remote Control (owner 2026-12-27). The check is
[`tools/coord-check`](../../../tools/coord-check/README.md), a background command that
sends the fenced heartbeat every 30 minutes, reads what needs this
coordination and **ends** when something is new; its end wakes the session.
`coord-check` below is `~/projects/agent-stuff/tools/coord-check/bin/coord-check`
(not on the PATH).

**Start** (at every load of this skill, also in a resumed session): `CronList`
and `CronDelete` every job whose prompt starts with `Periodic coordinator check
(coordinator-start)`; leave unrelated jobs alone. After the check of section 5,
unless `coord-check status <topic> --session <session id> --version <version>`
says `läuft`, start with the Bash tool,
`run_in_background: true` and `timeout: 7200000` (without it the tool stops the
command after 10 minutes), never detached with `nohup` or `&`:

```sh
~/projects/agent-stuff/tools/coord-check/bin/coord-check loop <topic> --version <version> \
  --session <session id> --place "<client> <host> <user> <folder>"
```

A proposed session leaves out `--version` (also at `status`) and `--place`:
nothing is sent, and the loop ends once the register names this session as
lead. Then start it with the version; the old lead's loop does not hold it up.

**When it ends**, read its output and act by its exit code; the app calls every
exit but 0 `failed`, which is no error here. "The prompt" is the
periodic check prompt below (Stamm, topic) or in the `journal` skill, read
from the skill at that moment, not stored anywhere. Its "this job" means this
loop: to delete the job is not to start the loop again, to recreate it is to
start it with the new version.

| Exit | Meaning | What the session does |
|------|---------|-----------------------|
| 0 | `Neu`: confirmed news | Step 0 of the prompt and the steps the listed lines concern, then start again |
| 4 | full check due (50 minutes after the last one), with everything still open | The whole prompt, then start again. It covers what the tool does not read: deadlines, new and mail to-dos, watchdog notes, supply, the morning bundle. `Alt` (once a week): check these items and questions live, close or move on the items, withdraw settled or moot questions; one that only the owner can still decide stays open. Never a list for the owner |
| 3 | `coordination_replaced` | Send and write nothing more for the topic, do not start again, tell the owner |
| 6 | this coordination's loop already runs on this host | Nothing |
| other | stopped, crashed or wrongly called | Start again; ends the same way twice: say so in chat and check at every owner message |

Handle the lines **before** starting again: a line counts as told once it was
reported and comes back only with the next full check. What arrives while the
session works is reported right after the start. A part that stays
unreadable is reported after three checks in a row; look for the cause.

**After a restart of the app** or of the session the command is gone and
nothing wakes the session. So on every owner message, before answering at
length, run `coord-check status` as above; on `läuft nicht` (exit 1) run step 0
of the prompt, start the loop, then go on with the owner's matter. Until then
the heartbeat goes stale and coord-watchdog reports it after 2 hours, as it
should: the tool ends with its session and never beats for a dead one.

### Other clients with CronCreate

Only where it is not proven that the end of a background command wakes the
session. Start with `CronList` on every load,
including when resuming a session. This skill's jobs are those whose prompt
starts with `Periodic coordinator check (coordinator-start)`, including the old
unversioned prompt. The current prompt is the Stamm prompt below for the Stamm,
the journal prompt in the `journal` skill (section 6) for `journal`, and the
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

### Happy (a chain of scheduled messages)

Happy has no `CronCreate`/`CronList` (owner 2026-12-17), and nothing shows that
the end of a background command wakes a Happy session, so `coord-check` is not
used here (checked 2026-12-27). The recurring check
is a chain of `schedule_message` calls to this session itself (`agent_id` =
the agent id of section 2): every check plans the next one, with the same
prompt verbatim (the current prompt as above, placeholders filled in) and
`at` the next slot of the same schedule (`7,37 * * * *` for the Stamm, `27,57`
for `journal`, `17,47` for other topics; the slot after this check's own, at
least 5 minutes ahead). The slot is known before the call, so it can be
recorded first. The prompt's first two lines decide what is current, as
above. Every prompt of this skill (the journal prompt included) names this
in its step 0, so a firing after a compaction still finds it.

An open question must not hold the chain: ask in chat, end the turn and go on
with everything else. Use a question tool that pauses the turn
(`request_user_input`) only with its time limit (`autoResolutionMs`). Results
of a check stay in this chat and the work app; send none to the bot
`chief_of_staff` (Jochen, 2026-12-22).

Happy lists and cancels scheduled messages (checked in Happy 2026.12.5; both
are deferred tools, so search for them by name when they are not loaded):

- `list_scheduled_messages` with `status: "pending"`: only what this session
  scheduled itself, soonest first, one line each: `<id> | to <agent id> |
  waiting to be delivered | due <UTC time>`. When the last line names a
  cursor, read on with it. The message text is not shown.
- `cancel_scheduled_message` with the `scheduleId` from the list. A message
  already delivered stays delivered.

The heartbeat note carries the chain's pending link, also for everyone outside
this session: in Happy the `coord-<topic>` note ends with `next <slot> by
<agent id>` (slot in UTC, ISO 8601). Only a marker naming this session's own
agent id counts here.

A listed line is a **link** of this chain (the prompts say "own link") only
when it goes to this session's own agent id and

- its id is that of a `schedule_message` result in this conversation whose
  message starts with `Periodic coordinator check (coordinator-start)` (a
  **known link**), or
- it is due exactly at the slot the own marker names.

Everything else may be a reminder, also one due at a check slot: it never
counts and is never cancelled. Cancel only known links; an unknown doubled one
ends at its next firing, because that finds a link pending.

**Lead** (the register names this session; also a topic not registered yet,
whose heartbeat goes without version, section 5): at the heartbeat step of
every check, and at every (re)start:

1. Read this coordination's last `coord-<topic>` heartbeat note (`work
   heartbeats`), list the pending messages and pick out the links. More than
   one: keep the earliest and cancel the other known links.
2. A link is pending: send the fenced heartbeat with its slot as marker and
   plan nothing.
3. None is pending: compute the next slot, send the fenced heartbeat with
   `next <slot> by <agent id>`, and only after it succeeded call
   `schedule_message` with `at` = that slot. A failure other than 412
   (network, 5xx): retry it once; still failing, plan the next check anyway so
   the chain does not break, and say in chat that the heartbeat and its marker
   are missing. The `schedule_message` call failed: say so in chat; the marker
   then points at a slot that never fires.

A 412 at the heartbeat, also on the retry, ends the chain (the prompt's
„CronDelete this job“): plan nothing, cancel the known links and send no
further marker.

**Proposed** (waiting for the owner's confirmation; no heartbeat allowed): at
the start and at every firing (after its read-only check) list first; a
pending link means plan nothing, otherwise plan exactly the next one. Once the
register names this session as lead, cancel the known link (its second line
carries no version) and plan the chain anew with the new fence.

**Stale firing**: a message whose first two lines are not the current
prompt's does only chain maintenance and ends: the fenced `coord-<topic>`
heartbeat with this session's pinned version and the planning as above (a
proposed session: the planning only). Nothing else of step 0: no
`coordinator` heartbeat, no pacing starts. It never sends its own old
fence. When this session itself loaded a new prompt version, it cancels the
known link and plans the new prompt, instead of waiting for the old one to
fire.

**When the list cannot be read** (the call fails, or an older Happy has no such
tool): a link counts as pending when the own marker or a known link that was
not cancelled in this conversation names a slot more than 2 minutes in the
future. Cancel nothing then.

Limits, said plainly: a chain the owner cancelled by hand, or one whose
message was lost, ends silently; the heartbeat then goes stale and
coord-watchdog reports `coord-stale` after 2 hours. So each owner turn also
lists the pending messages: no link pending and the last slot more than 10
minutes past, run the check and start a new chain. A proposed session whose
conversation was compacted knows neither a marker nor its link's id: it plans
one and says so in chat; the doubled chain ends once the owner confirms.

### Clients without schedules

A client without recurring jobs or scheduled messages (Codex) runs the check
at each owner turn and tells the owner that the sign of life goes stale
between turns.

Increment the version in the first line whenever a prompt changes, so a
resumed session replaces stale instructions. Run the same check whenever you
handle worker results; scheduled checks fire between turns.

## Periodic check prompt (Stamm, work app)

```text
Periodic coordinator check (coordinator-start) v12 (work app, Stamm stamm).
Fence: stamm@<version> session <session id> (<client> <host> <user> <folder>); "unregistered" before registration.
Valid only while ~/.config/coordination/source says workapp; otherwise replace this job with the v1.1 prompt in
coordinator-start file-flow.md. The old directory ~/workspaces/ws-work-planning/coordination is frozen (read only).
0. Fence first. Proposed (waiting for the owner): work coord show stamm --json; once lead.session is this
   session, recreate this job with its version (coordinator-start section 8); until then read only: no heartbeat,
   no write, no dispatch, and step 7 reports in chat only (nothing recorded in the work app). Lead: work heartbeat coord-stamm --version <version> --session
   <session id> --note "<client> <host> <user> <folder>" (unregistered, i.e. work coord show stamm said 404:
   --note only; a failed read keeps the version). Happy: no CronCreate; this job is a chain of schedule_message to
   this session: the note ends with " next <slot> by <agent id>", the heartbeat goes first, the next check is
   planned only when no own link is pending and only after the heartbeat succeeded (a non-412 failure: retry once,
   then plan anyway and say so; a 412 on either try ends the chain) (coordinator-start section 8, Happy). Exit 1 with coordination_replaced (HTTP 412): the owner handed
   the Stamm to another session; send nothing more, CronDelete this job (Happy: plan no next check) and say so in chat. Only after that
   heartbeat succeeded: work heartbeat coordinator --note "periodic check" (coord-watchdog reports it after 45
   minutes without one; never send it without running this check). It also prints "pacing: <pool>: pool behind,
   N slots free" for each pool where too little work runs: start up to N more workers on that pool from the
   mandate's next work this check (work usage pacing for the details; work usage recommend still admits each
   launch). Start only on pools whose approval in the Lage (coordinator-start section 5) says ERLAUBT
   for that work; GESPERRT, ABGELAUFEN or UNBEKANNT: ignore the pool's pacing lines. Every write of this check carries --coordination stamm@<version>; agent-run does not send it, so
   run agent-run only after this step succeeded.
   A failed heartbeat permits only schedule maintenance and read-only checks. On success, before any action,
   work inbox --coordination stamm --json (coordinator-start
   section 5). Read the exact notes and current items, including closed ones. Retry incomplete reads before acting.
   Recheck work inbox --item <slug> before acting. Respect stops, check prior effects and leave conflicts open.
   Handle only your part and prepare any nomination and state changes for this check.
   Your inbox includes named topics without a lead. Handle and acknowledge these as Stamm.
   Also work inbox --overdue --json across all topics. After 60 minutes remind other leads once per entry,
   record the reminder on the item, report continuing delays. Never acknowledge another lead's entries.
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
   show --day <day>): work notes <slug> --json. Skip marked notes and prior results.
   Each legacy note "Antwort von Jochen (Journal, <date>) auf „<question>“" that no
   "Antwort bearbeitet ..." note names by date and question is new: act on it, note "Antwort bearbeitet (stamm,
   <date>) zur Antwort vom <date> auf „<question>“: ...", drop only the line it settles (coordinator-start
   section 7). Legacy intake: work items --project inbox (open stages): for each to-do, work show <slug> --json; still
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
   unmergeable handoff is released). Before every ack bring the run's item to the state you checked: read it first
   (work show <slug> --json), weigh the run's evidence against the stage, commit and next action in that snapshot
   (an owner or clerk entry newer than the run wins unless the evidence disproves it), then work upsert <slug>
   --stage <what the evidence shows> --commit <sha, when there is one> --next-action "<next step>" [--blocked-reason
   "<blocker>" for blocked] --expect-updated-at <updated_at of that snapshot> --checked-at now (a 409: read again
   and decide anew). Ack only after that update succeeded: work run ack <name> --attempt <attempt_id> (a restart is a new
   attempt with its own ack). One handler per run, also for step 5 (handoffs, scout rounds): clerk runs (merge-*) are always the
   Stamm's, whatever their item; any other run whose item belongs to another topic with a registered lead (project <topic> or one of its projects) is that coordinator's, fresh or stale; leave
   it, and for a stale lead offer the takeover (step 6). Runs of stamm items and of items without a registered
   lead (agenten included while it has none) are the Stamm's. Watchdog: new notes on work item coord-watchdog and ~/.local/state/coord-watchdog/latest.json
   on the primary host (flag watchdog_primary, default studio). Repos: work show repos-sync-studio and
   work show repos-sync-atlas (hourly repos-autosync on each host; after 6 idle hours it starts its own agent for
   every leftover, matters included); relay open questions on them to the owner in chat with context; dispatch
   nothing for them unless an item stays blocked for a day without an agent.
   Every check: work items --runs-ended (items still at implementing..pushed although all their runs ended hours
   ago). It must stay empty for the Stamm's items (those whose runs are the Stamm's by the rule above). Check each
   such row (work run show of its last runs, the remote: is the commit on the default branch, deployed?) and
   resolve it: the stage the evidence shows, by the guarded upsert above; a row whose stage is right but which
   nothing moves (a handoff no clerk takes, a commit only on another branch) gets moving (restart or create its
   clerk, release a dead handoff) or goes to blocked with the verified blocker (--blocked-reason); never a stage the
   evidence does not show. Note each: work note <slug> "Abgleich (stamm, <date>): <what was found, evidence>". A
   row that is blocked with a fresh Abgleich note needs no new note. What only the owner can check goes
   into one acceptance request per check: work ask <first slug> "<what to check>" --kind acceptance --also <the
   other slugs>. Rows of another lead's items: leave them to that coordinator.
5. Delivery: Codex implementers with integration permission review via the runner relay, push the integration
   branch and verify the SHA; they deploy in the same run if their brief authorizes it. Check the SHA and deploy
   evidence from the report. A successful direct implementation ends with handoff_state none. For a sandbox-blocked
   gate, use the clone path, branch, SHA and exact checks in the report to brief an integrating worker with the
   required test environment. It fetches the local branch and verifies the SHA before continuing the gate and delivery.
   After verifying delivery, release the original run: work run release <job> --reason "merged <full sha>".
   An outstanding deploy goes to the coordinator. agent-run schedule (LaunchAgent, every minute on the host
   of flag scheduler_host) creates merge-<job> only for stored handoffs, including a verified unpublished Codex
   head after a reported push failure. It starts queued clerk and implement runs; the work app decides limits
   (6 implement, 4 clerks, one integration per repo) and quota in start. Verify: work run list --kind clerk --active,
   and that implement runs with handoff_state stored do not
   pile up (work run list --kind implement --json). Failed clerk runs whose handoff is still open (not merged, not
   released) get work run restart once their blocker clears, also after their ack. A clerk with an unresolved
   intent: work run show merge-<job>, check the remote, work run resolve-intent merge-<job> --note "<evidence>".
   A handoff that will not be merged: work run release <job> --reason "dropped <why>". Supply: when a scout run
   finished, ~/projects/agent-stuff/tools/agent-run/bin/agent-run plan-round <scout> --dry-run, then without
   --dry-run (one implement run per repo, skip list and open repos excluded); new scouts and workers:
   work run create <name> --kind scout|worker --item <slug> --brief-file <file> --no-integrates for read-only work;
   for a delivering worker use --kind worker --repo owner/name --integrates and a brief with brief-kind: code
   or brief-kind: deploy (authorized service, hosts, window and restrictions). Then only
   work run assign <name> --host studio|atlas (multi-agent-coordination, Coordination state).
   Keep implement runs queued before the Codex reset, within the owner's mandate. Stop all starts:
   work flag set dispatch_paused true --reason "<why>" (work flag clear dispatch_paused to resume).
6. Coordinations: work coord list. An open handover waits for the owner: remind the owner once in chat. A coordination
   whose sign of life is stale (or a coord-stale note on coord-watchdog): offer it in chat ("Soll ich sie hier
   übernehmen, oder startest du sie neu?"), never take it over unasked (coordinator-start section 6).
   Happy daemon on studio: ~/.local/bin/happy-agent-env check (exit 2: not running). Down for 30 minutes (last line of
   ~/.happy/agent/observation/agent.log): restart it without asking (Jochen, 2026-12-28), only with
   ~/.local/bin/happy-agent-env reload, never happy-agent reload/start; it also starts a stopped daemon. Over ssh it
   would lose the keychain: there run the same command as a one-off launchd job in gui/$(id -u). Verify with check
   (on failure ~/.happy/agent/reload.log), then tell Jochen.
   Update state and nominations once if needed (work coord update stamm --version <version> --state "...").
   After all affected updates succeed, work inbox ack <entry-id> --coordination stamm@<version>
   --result "<result reference>" for each reviewed entry only. Use the pinned version. Stop on 412.
7. Report briefly in German in chat only when something changed (finished runs, merges, pauses, failures,
   new owner questions; a question already asked is no news). Record owner instructions and outcomes in the work app (state,
   item notes). Read an old
   session transcript only for a concrete gap, only the passages needed (coordinator-start section 4).
```

## Periodic check prompt (topic)

```text
Periodic coordinator check (coordinator-start) topic v7 (<topic>).
Fence: <topic>@<version> session <session id> (<client> <host> <user> <folder>); "proposed" while waiting for the owner.
0. Proposed: work coord show <topic> --json; once lead.session is this session, recreate this job with its version
   (coordinator-start section 8) and continue; until then read only: no write of any step, report in chat only.
   Lead: work heartbeat coord-<topic> --version <version> --session <session id> --note "<client> <host> <user> <folder>".
   Happy: no CronCreate; this job is a chain of schedule_message to this session: the note ends with
   " next <slot> by <agent id>", the heartbeat goes first, the next check is planned only when no own link is
   pending and only after the heartbeat succeeded (a non-412 failure: retry once, then plan anyway and say so; a 412
   on either try ends the chain) (coordinator-start section 8, Happy). A failed read or call is no replacement: keep the version. Exit 1 with coordination_replaced
   (HTTP 412): the owner handed <topic> to another session; send nothing more, CronDelete this job (Happy: plan no
   next check) and say so in chat. Every write
   for <topic> carries --coordination <topic>@<version>.
   A failed heartbeat permits only schedule maintenance and read-only checks. On success, before any action,
   work inbox --coordination <topic> --json (coordinator-start
   section 5). Read the exact notes and current items, including closed ones. Retry incomplete reads before acting.
   Recheck work inbox --item <slug> before acting. Respect stops, check prior effects and leave conflicts open.
   Handle only your part and prepare any nomination and state changes for this check.
1. work responses: act on the responses for items of <topic> (project <topic> or one of its projects), record the
   outcome, then work consume <id>. Leave all others unconsumed. [Journal] answers: for <topic>'s items in the
   state's "Für Jochen:" lines or in a daily selection of the last 7 days (work daily show --day <day>): work notes
   <slug> --json. Skip marked notes and prior results.
   Each legacy note "Antwort von Jochen (Journal, <date>) auf „<question>“" that no "Antwort bearbeitet ..." note
   names by date and question is new: act on it, note "Antwort bearbeitet (<topic>, <date>) zur Antwort vom <date>
   auf „<question>“: ...", drop only the line it settles (coordinator-start section 7).
2. Items of <topic>: work items --project <topic> and --project <each project> (open stages): new ideas and to-dos
   handed to the coordinator, items whose session went stale with work left (work-session), deadlines and wished
   dates within 7 days, blocked items. Act within the mandate; questions only the owner can decide become
   decisions on the item. Mail to-dos (work items --project <topic> --campaign mail --stage open,active,blocked;
   coordinator-start section 7, Mail to-dos): look at new or changed ones and nominate a "Für Jochen:" line only
   where the owner must answer or decide. Marked answers use step 0, legacy answers use step 1,
   regardless of age. No draft and no mail text until the owner asks, never send (work-session
   section 0); one whose next action or newest daybook note says „laut Mail-Prüfung erledigt“, with no later new
   mail and nothing else open and no agent's text as the only reply: note "Ergebnis: laut Mail-Prüfung erledigt
   (<date>)", then work upsert <slug> --stage done --expect-updated-at <updated_at> --checked-at now; one of
   another topic: move it (--project and --owner <that topic> when it has a registered lead, else journal) with a
   note; an ordinary to-do of <topic> naming the same mail: work merge <slug> --into <mail item>.
3. Runs of <topic>'s items (only those; clerk runs are the Stamm's): work run list --active and --unacknowledged;
   act and ack as multi-agent-coordination says; before every ack bring the run's item to the state you checked
   (read it first with work show <slug> --json and weigh the run's evidence against that snapshot, an owner or clerk
   entry newer than the run winning unless the evidence disproves it; then work upsert <slug> --stage <what the
   evidence shows> --commit <sha, when there is one> --next-action "<next step>" [--blocked-reason "<blocker>"]
   --expect-updated-at <updated_at of that snapshot> --checked-at now; a 409: read again and decide anew) and ack
   only after it succeeded. Every check: work items --runs-ended must stay empty for <topic>'s
   items: check each such row (its last runs, the remote) and resolve it the same way (the stage the evidence
   shows; a right stage that nothing moves gets moving or goes to blocked with the verified blocker as
   --blocked-reason; never a stage
   the evidence does not show; a blocked row with a fresh Abgleich note needs no new one), note work note <slug>
   "Abgleich (<topic>, <date>): <what was found, evidence>", and put what only the owner can check into one
   acceptance request per check (work ask
   <first slug> "<what to check>" --kind acceptance --also <the other slugs>). Dispatch only within the mandate
   (work run create, then work run assign, both with --coordination <topic>@<version>, only after step 0 succeeded in
   this check; only on pools whose approval in the Lage says ERLAUBT for that work, coordinator-start section 5); clerks, the
   scheduler, usage, watchdog and repos-sync stay with the Stamm.
4. State: when something material changed, one work coord update <topic> --version <version> --state "..." (Ziel,
   Stand, Offen, Nächster Schritt, "Für Jochen:" lines for [Journal]'s daily selection; "dringend" for urgent ones).
   After all affected updates succeed, work inbox ack <entry-id> --coordination <topic>@<version>
   --result "<result reference>" for each reviewed entry only. Use the pinned version. Stop on 412.
5. Report briefly in German in chat only when something changed; a question already asked is no news. Record
   owner instructions in the state or on the items. Read an old session transcript only for a concrete gap, only the passages needed (coordinator-start
   section 4).
```

## Runner reference

- `agent-run` (agent-stuff `tools/agent-run`, README there) runs every kind of
  run (worker, scout, implement, clerk, weekly) on studio and atlas from its
  work-app record: the brief comes from the record, the report goes back with
  `finish`, and Codex implementers with `--integrates` deliver directly. A
  clerk takes over an implementation with a stored bundle. LaunchAgents
  `de.wersdoerfer.agent-run-deliver` (both hosts, every 5 minutes: spool
  delivery, dead attempts, runs assigned to the host) and
  `de.wersdoerfer.agent-run-schedule` (every minute, acts only on the
  `scheduler_host`). Local state `~/.local/state/agent-run/`; `agent-run
  status [name]` shows the local attempts.
- Run records: `work run list|show|create|assign|ack|restart|cancel|release|resolve-intent`,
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
