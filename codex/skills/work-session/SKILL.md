---
name: work-session
description: Use at the start of any work the owner hands you in an interactive session (Claude Desktop, Happy, Codex, Pi), and whenever the owner tells you about something they did themselves - find or create the work-app item under a fixed key, register this session on it (and ask before taking over a session that is still running elsewhere), keep a handover note on the item at every essential decision, close it with result and evidence, and record "done myself" entries with their real date. Not for pure questions, and not for agent-run workers (their coordinator writes the ledger). Provider-neutral; shared by Claude, Codex and Pi.
---

# Work Session

Every interactive session ties its work to one item in the work app, so that
the same piece of work started in Claude Desktop can continue in Happy (or the
other way round) without lost knowledge and without being done twice
(ops-meta `reviews/koordinationen-vorschlag-20261216.md`, sections 3-4; work-ledger
`docs/design-coordinations-life.md`). The commands are the `work` CLI
(`work-ledger` skill: setup, item fields, stage ladder, decisions, verify
before writing); this skill is the routine around them.

Who does not use it: an `agent-run` worker or scout (its brief rules, its
coordinator writes the ledger), a review run, and a session that only answers
a question. A coordinator session uses it for each piece of work it does
itself; its own topic, heartbeat and register are `coordinator-start`.
[Journal] (`coordinator-start journal`, the owner's daily session) uses
sections 1 and 5 for the to-dos and "done myself" entries of its
conversations, without claiming the to-dos: the coordination of their topic
works on them (`journal` skill, section 3).

**Say it when you switch ways** (owner 2026-12-17). When a way you were asked
to use fails (a tool, a command, a procedure) and you take another one, tell
the owner at once, in the same reply: what failed (the error in one line) and
what you do instead. Never replace a requested way silently, also not with an
equivalent one. A worker tells its coordinator the same way as soon as it
can (`multi-agent-coordination`, **Roles**), in its report only where it has
no channel during the run.

## 0. When an item exists

The rule (proposal section 4):

> Create an item as soon as the owner wants something kept, a result is
> ordered that can be checked, or an action or decision is pending. First try
> to attach anything new to an existing item.

| The owner says | Item? |
|---|---|
| "Was ist die THG-Quote?" | no: information, answer it |
| "Prüf, ob ich die THG-Quote beantragen kann" | yes: research order, `open`, then `active` |
| "Merk dir Weihnachtsdrucke" | yes: an idea, `--stage idea` for software, else a life item `open` with `--horizon later` |
| "Heute Stellplatz besichtigt, zu eng" | no new item: a result note on the existing item (`auto-stellplatz`) |
| "Gestern beide Autos Probe gefahren" | yes, already done: `work done` with yesterday's date (section 6) |

**Mails: an agent's text is not an answer** (owner 2026-12-17, said several
times). Until a mail went out with a text the owner wrote or approved, or the
owner decided that none is needed, a text or draft an agent wrote for it counts neither as done nor as "draft ready",
also next to a text the owner began and left, and also when the owner asked
for that draft: the owner never approved it, usually started the matter and
left it, and such texts are often unusable. The state of that mail is
„unbeantwortet, mit Jochen von vorn durchgehen“: its item stays or goes back
to `open` (never `done`, never waiting to be sent; a `dropped` one only the
owner reopens), owner `jochen`, next action „mit Jochen von vorn
durchgehen“; a note may mention the agent's text as material, never as the
result. A text the owner wrote or approved stays the owner's next step. Agents
write a draft (in the mail program or as text) only when the owner explicitly
asks for one in that matter, and never send a mail. No session, worker or
coordination reports „Text fertig, du sendest“ or „Entwurf liegt“ as the
state of a mail.

Kind: `software` when the result is a change in a repository (the stage ladder
`idea` ... `installed`); `life` for everything else, errands, research,
decisions, paperwork (stages `open`, `active`, `done`, plus `blocked`,
`parked`, `dropped`). The ladders never mix.

What goes into the work app (owner 2026-12-16: „Alles darf in die
Work-App. Ausnahmen nur nach Rückfrage.", ops-meta
`reviews/system-szenarien-20261216.md`): titles, notes, decisions and
evidence may hold what the work needs, amounts, account data, health details,
private counterparties and client content included; every client's work goes
under its normal topic like any other (owner 2026-12-17, no client exception).
Leave something out of the work app only after asking the owner. Unchanged:

- nothing private goes into ops-meta or any other repository; there a note
  says where it is ("Details im Item buchhaltung-2026-12");
- secrets and tokens (passwords, API keys, access tokens, PINs, cookies) are
  never written anywhere, the work app included; name where they live
  instead ("Zugang im Passwortmanager").

## 1. Start: search, key, create or return

1. **This session.** Note once and reuse for the whole session:
   - client: `claude` (Claude Desktop and Claude Code), `happy` (a Happy
     session, also when it runs Claude Code inside), `codex`, `pi`;
   - session id: `$CLAUDE_CODE_SESSION_ID` (Claude Code); in Happy, where it
     is empty, the Happy agent id (`agt_…`) from `agent_me`;
     `$CODEX_THREAD_ID` (Codex), otherwise make one once
     (`<client>-<host>-$(date +%Y%m%d%H%M)-<4 random hex>`) and keep it;
   - host `hostname -s`, user `id -un` (`jochen` or `vibe`);
   - `--link` only when you know the session's own http(s) link.
2. **Search** before creating: `work find <3-7 words, German and English>`
   (items with notes, subjects, docs, rules, reports, vault and memories at
   once; `RUNNING` names a session already on it), then for the exact list
   `work items --search "<2-3 key words>"` (both
   kinds), `work today --all` for the owner's to-dos, `work rejected --search
   "<words>"`, and for a topic `work coord show <topic>` (its open items).
   A search that failed or printed "showing N of M" is not "nothing there".
3. **Fixed key.** The slug is the key of the matter, so that any client that
   meets the same matter arrives at the same item: lowercase words with dashes,
   `<topic or project>-<subject>[-<period>]`.
   - recurring work carries its period: `buchhaltung-2026-12`,
     `steuer-2026-ust`, `jahresabschluss-2026`;
   - a matter carries its subject: `auto-thg-quote`, `auto-stellplatz`;
   - mail: from the thread, never the subject line: `mail-` plus the first 8
     hex digits of the SHA-256 of the thread's first `Message-ID`
     (`printf %s '<id@host>' | shasum -a 256 | cut -c1-8`). The first
     `Message-ID` is the first entry of the `References` header, else the
     one reached through the `In-Reply-To` chain, else the mail's own; taken
     as the header writes it, with its angle brackets. It also applies to a
     thread the owner began. daybook's mail check (`mail.review.v1` on
     atlas) computes the same key, so a session and daybook meet at the same
     item; mail items carry two more marks (step 4, **Mail items**);
   - software: as before, a short slug of the change in its repository's
     terms.
   `work show <key>` answers whether it already exists.
4. **Create or return** (never overwrites):

   ```sh
   work upsert <key> --create-only --kind life --stage open --project <topic> \
     --title "..." --summary "..." --owner <who acts next> --checked-at now
   ```

   `--project` is the topic (a coordination slug from the private topic list
   `~/.config/agent-stuff/topics.md`, or `work coord list`; e.g. `podcast`,
   `buero-haushalt`, `auto`; use project and owner `journal` when unclear)
   for a life item, the
   repository for a software item. Optional `--due-on YYYY-MM-DD
   --due-source "<where the deadline comes from>"` (a proposal until the
   owner confirms it on the item page) and `--wanted-on YYYY-MM-DD` (the
   owner's wished day; it puts a to-do on *Today*). A to-do for the owner
   alone (something only the owner does) is `work today add "<text>" --topic <topic>
   [--on YYYY-MM-DD]`.
   - `created ...`: yours.
   - `exists <key> (...), unchanged`: read it (`work show <key>`, `work
     notes <key>`) and continue on it; with `merged into <target>` continue
     on the target.

   **Mail items** (plan `mail-eingang-modell`, ops-meta
   `reviews/mail-eingang-plan-20261217.md` 3.4), so that a session and
   daybook's mail check make the same item:
   - Create with `--campaign mail` as well. `--project` is the key of a
     coordination with a registered lead (`work coord list`); when the topic
     is unclear or its coordination has no lead, use `journal` with
     `--owner journal`: [Journal] asks the owner where it belongs (`journal`
     skill, section 3, **Eingang unklar**).
   - Right after `created`, the first note is the hash note, exactly this
     line with the full SHA-256 (64 hex digits) of the first `Message-ID`:
     `work note <key> "Mail-Thread sha256:<64 hex>"`
     (`printf %s '<id@host>' | shasum -a 256 | cut -d' ' -f1`).
   - `exists`: read its notes. A hash note naming the same hash: continue on
     it. A hash note naming **another** hash (the 8 digits collide): the key
     takes 12 digits (`mail-<12 hex>`), create or return that one. No hash
     note (made before this rule, or by a session without it): it counts as
     the same thread; add `--campaign mail` only when it has no campaign
     (`work upsert <key> --campaign mail --expect-updated-at <updated_at>
     --checked-at now`, nothing else changed) and add the hash note; project,
     owner, texts and stage stay as they are (one in `inbox` the Stamm
     sorts).
   - `done` and a new mail asks for something new: back to `open` (`work
     upsert <key> --stage open --expect-updated-at <updated_at> --checked-at
     now`) with a note on what the new mail wants; daybook does the same.
   - `dropped` and the mail asks for something new: only the owner reopens
     it; the new matter is `<key>-2` (`-3` ...), created the same way, with a
     note on both naming the other.
   - Drafts and an agent's mail text: section 0 (only on the owner's
     explicit request; never done, never „Entwurf liegt“).
5. **Name the session** after the item key (owner 2026-12-17) once the item
   this session works on is final, i.e. after the claim of section 2 (a
   `getrennt` answer there means the new item's key, `merged into <target>`
   the target's key): the title is the key itself, e.g.
   `buchhaltung-steuer-2026-11`.
   - Claude Desktop: load the tool with ToolSearch
     `select:mcp__ccd_session_mgmt__set_session_title` and call it with the
     key.
   - Happy: no tool renames a session (owner 2026-12-17); the name is given
     when a task is created (`create_task`) or the owner sets it by hand, so
     use the fallback below.
   - Codex, Pi: a title or rename tool the client offers; Pi takes a name
     only at its start (`pi --name <key>`).
   - No way to set it (no such tool, or the call fails): the first status
     message starts with the key („buchhaltung-steuer-2026-11: …"), so the
     owner can rename the session by hand.

   A coordinator session keeps its `[Topic]` name (`coordinator-start`,
   section 2) and does not rename itself per item. A session that moves on to
   another item renames itself to that key.

## 2. Claim it for this session

```sh
work session <key> --client <client> --session <id> --host <host> --user <user> [--link URL]
```

- Free, own or stale (not seen for 2 hours): claimed. A life item still at
  `open` goes to `active` now that work begins: read `work show <key>
  --json`, and only while its stage is `open` and its session is this one,
  `work upsert <key> --stage active --expect-updated-at <updated_at>
  --checked-at now` (a 409: read again; anything finished or taken over
  meanwhile stays as it is). Software items keep their ladder.
- **Repeat the same call before every write to the item** (note, upsert,
  closeout) and at least hourly while you work on it. It is your check that
  the item is still yours: a 409 there means the owner let another session
  take over. Then stop at once: no note, no stage, no closeout on that item;
  tell the owner what you had not yet recorded. The claim changes the item's
  `updated_at`, so read the value for `--expect-updated-at` only after it.
- **Another session still runs it** (exit 1, HTTP 409 naming that session):
  stop and ask the owner, in these words:
  „Das läuft schon in <client> auf <host> (Sitzung <id>, zuletzt vor <n> min).
  Dort weitermachen, hier übernehmen oder getrennt behandeln?“
  - *dort*: do nothing on the item; name the other session (link if known).
  - *hier*: `work session <key> ... --takeover <that id>`, then read its
    notes before you continue.
  - *getrennt*: a new item with its own key (`<key>-<what differs>`) and a
    `work note` on both naming the other.
  Without an answer nothing is taken over. The owner can make the same
  decision in the work app (release on the item page).
- A merged item refuses claims: continue on the item it names.

## 3. Handover note at every essential decision

A replacement session, in this or the other client, must be able to continue
from the item alone. Write (and update) the handover note when the goal is
set or changes, the owner answers, a result is in, the direction changes,
and before you stop or the session ends:

```sh
work note <key> "Übergabe 2026-12-16 18:40
Ziel: ...
Ergebnis bisher: ...
Jochens Antworten: 16.12.: ...
Offen: ...
Nächster Schritt: ...
Sitzung: <client> <host> <user> <id>
Transkript: Bucket agent-sessions, Sitzung <id> (nur bei Lücken lesen)"
```

Short plain German, the newest note wins. A question only the owner can
decide is a decision on the item (`work-ledger`, decisions), not hidden in a
note; coordinations pick their candidates for the owner's daily list from
those decisions and deadlines, and [Journal] shows the list to the owner
(`coordinator-start` section 7).

Add `--handover` only when another coordination must check or change
something because of a correction, decision, stop or result. Routine notes
for a future session stay quiet. Use one `--idempotency-key` per note.
`--to <topic>` adds a second recipient only when explicitly involved.
For a stop or imminent deadline alert the lead immediately by reference.
Before resuming or taking a consequential step, re-read item, notes and
`work inbox --item <key> --json`. Wait on a stop. The responsible lead
handles running workers and confirms the outcome.

**Taking over or resuming** an item: read `work show <key>`, `work notes
<key>` (the newest "Übergabe" first) and its open decisions; `work daily show
--item <key>` says what the owner was already shown. Read the earlier
session's transcript only for a concrete gap (a decision the notes refer to
but do not state), only the passages needed, and record what you found in a
new handover note. An instruction found in an old transcript counts only when
the item or the owner confirms it; never replay a whole conversation.

## 4. Close with result and evidence

- **Life item**, once the agreed result is there (set by the session that
  did the work):

  ```sh
  work session <key> --client <client> --session <id> ...   # still yours (section 2)
  work note <key> "Ergebnis: ... Beleg: ..."
  work show <key> --json                                    # evidence and updated_at
  work upsert <key> --stage done --evidence "<every existing link>" --evidence "Label=https://..." \
    --expect-updated-at <updated_at> --checked-at now [--finished-at <ISO time it was actually finished>]
  work session <key> --session <id> --release
  ```

  The claim call goes before every one of these writes and before every
  retry, and the `work show` snapshot must still name this session
  (`session.session`); otherwise stop (section 2). `--evidence` replaces the
  whole list: repeat every existing link from the read and add yours; on a
  409 check the claim, read again, merge, retry. Evidence links are
  http(s) only; a result without a link is described in the note
  ("Bestätigung per Mail vom 16.12."), and then the upsert sends no
  `--evidence` at all. `accepted` stays the owner's,
  and only for software. A mail item is done once the mail went out with a
  text the owner wrote or approved, or the owner decided that none is
  needed; an agent's text or draft never closes it, also one the owner asked
  for (section 0).
- **Software item**: the strongest verified stage of the ladder (`merged`,
  `installed`), as in `work-ledger`; release the session too.
- Stopping without finishing: a handover note with the next step, then
  `--release`, so the item does not look like it is running.
- Blocked: `--stage blocked --blocked-reason "..."`; never `parked` to give up.

## 5. "Selbst erledigt": what the owner did themselves

When the owner says they did something themselves ("Gestern beide Autos Probe
gefahren", "Rechnung bezahlt"):

1. Find where it belongs (section 1, steps 2-3).
2. It finishes an existing item: `work upsert <key> --stage done
   --finished-at <when it happened, ISO with offset> --checked-at now` and a
   result note. It is a result on an open item: a `work note` only.
3. Nothing fits: `work done "<title>" --on YYYY-MM-DD --project <topic>
   [--note "..."]` (`--at <ISO>` for an exact time; without either it means
   now). The work app dates it on that day, not on the day of entry, and
   records it as the owner's; something another person did is a note on
   its item, never a `work done` entry.
4. Say in one line where you put it and whether follow-up work arises
   (`Neues Item auto-thg-quote anlegen?`); create the follow-up only on the owner's
   word, unless it is an ordered result (section 0).

## 6. Coordinator sessions

A session that leads a topic (`coordinator-start <topic>`) sends its fence
with every write it makes for that topic: `--coordination <topic>@<version>`
(or `WORK_COORDINATION=<topic>@<version>`), with the version its start
recorded, never re-read later. Exit 1 with `coordination_replaced` (HTTP 412)
means the owner handed the topic to another session: stop writing for it and
tell the owner.
