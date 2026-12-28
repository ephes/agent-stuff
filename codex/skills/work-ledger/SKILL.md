---
name: work-ledger
description: Use when coordinating multi-project agent work through the owner's work app (https://work.home.xn--wersdrfer-47a.de, repo github.com/ephes/work-ledger) - reading what is in flight or waiting on the owner, recording a stage change, asking the owner something, picking up the owner's answers, reporting subscription usage, or using life items, to-dos, the register of coordinations and the daily selection (the per-session routine is work-session). Provider-neutral; shared by Claude, Codex and Pi coordinators.
---

# Work Ledger

The work app at `https://work.home.xn--wersdrfer-47a.de` is the source of truth
for multi-project agent work; chat history, worker reports and old dashboards
are not. Coordinators use it through the `work` CLI in `~/projects/work-ledger`
(a thin client for the token API under `/api/`; the repository `README.md`
documents the API, this skill is the working summary). `ledger/items/` is
frozen history (imported once, not edited); `receipts/` holds the campaign
receipts that evidence links point to.

Coordination policy (roles, decision classes, dispatch) lives in
`multi-agent-coordination`; this skill is the data contract and how to write it.

## Setup

The `coordinator` token and URL live in `~/.config/work/env` (mode 600); the
token is never printed, copied or committed. On the Studio the `work` command
on PATH (`~/.local/bin/work`, chezmoi) loads that file into its own process
without echoing it, runs `uv run --project ~/projects/work-ledger work` from any
directory, and exits with a clear error if the env file, the checkout or `uv`
is missing:

```sh
git -C ~/projects/work-ledger pull --ff-only
work items
```

Without the wrapper, load the env per command in a subshell, never together
with `set -x`, `env` or `printenv`:

```sh
bash -c 'cd ~/projects/work-ledger && set -a && . ~/.config/work/env && set +a && uv run work items'
```

Name yourself so the history reads `api:<token>/<agent>`: `export
WORK_AGENT=<name>` (lowercase letters, digits, dashes, max 40) or `--agent
<name>` on any command, which overrides it.

## Commands

- **Read** (`work items`, `work show <slug>`) before choosing, resuming or
  reporting on cross-project work, and when the owner asks what is in flight
  or waits on them. `work items --commit <prefix>` (4-40 hex, also matches
  stored abbreviated commits) and `--branch <name>` (exact) search the item's
  own fields, not notes, evidence or a request's CI target. `work items`,
  `work notes`, `work inbox` and `work responses` fetch every page; `--json` carries
  `count`, `truncated` and `next_cursor: null`. A stderr warning (`showing N
  of M`, or a server without totals) or `truncated: true` is an incomplete
  read: read again before concluding that something does not exist.
- **Check rejections** (`work rejected --search "<words>" [--project P]
  [--json]`) and existing items (`work items --search "<words>"`, every word
  across the item fields) before creating an item or proposing work
  (**Planning**).
- **Follow changes** (`work events --after <id> [--json]`): one page of item
  events since `<id>`, oldest first; keep the printed `next_after` and call
  again while more follow.
- **Update** (`work upsert <slug> ...`) when stage, owner or next action
  changes, the item becomes blocked, or new evidence (commit, receipt,
  install) exists.
- **Note progress** (`work note <slug> "<text>" [--link URL]`, listed by
  `work notes <slug>`): appends history without touching fields. For `note`
  and `ask`, `--idempotency-key KEY` (e.g. `uuidgen`, one per intended write)
  makes a retry after a lost answer safe: repeat the exact command with the
  same key and nothing is added twice.
- **Hand over** a correction, decision, stop or result when another
  coordination must act or verify. Add `--handover` to `work note`, optionally
  `--reason correction|decision|stop|result`. The app routes by project.
  Named topics without a registered lead go to the `stamm` inbox. Stale
  leads keep their entries. Unclear new items use project `journal`.
  `--to <topic>` adds one explicit second recipient. The retry key covers
  both choices. Routine updates stay quiet. `work inbox --coordination
  <topic> --json` returns open `entries`. Match `note` to `work notes <slug>
  --json`, which also shows the receipts. After reconciling, use `work inbox
  ack <entry-id> --result "<reference>" --coordination <topic>@<version>`
  with the pinned version. A 412 ends the session's writes. See
  `coordinator-start` section 5 for conflicts and overdue entries.
- **Ask** (`work ask <slug> "<text>" --kind question|approval|acceptance`)
  only for C-class decisions (`multi-agent-coordination`, **Decision
  classes**) and the rare acceptance checks below. Unknown means investigate
  and decide, never ask and never park (owner 2026-12-09).
- **Pick up answers** (`work responses`) at the start of a coordination turn;
  act on each, then `work consume <id>`.
- **Usage**, weekly windows only. The LaunchAgent `de.wersdoerfer.usage-collect`
  reports every 15 minutes on the Studio and atlas (both Claude accounts, pools
  `claude` and `claude-katharina`, and Codex). By hand, when that is stale,
  from the coordinator's own session (never from an agent-run worker: its
  `claude` token shim answers for the worker's account whatever directory is
  named), one call per account, each directory under its own pool only:
  `env -u CLAUDE_CONFIG_DIR ~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read --report --pool claude`
  and `~/projects/agent-stuff/tools/claude-usage-read/bin/claude-usage-read ~/.claude-katharina --report --pool claude-katharina`;
  or per window `work usage report
  --provider claude --pool claude --window "<e.g. Weekly · all models>" --used
  <pct> --resets-at <iso> --observed-at now --source "claude-desktop
  get_usage"`; `work usage collect-codex`. Before relying on numbers run
  `work usage status [--max-age 3h] [--provider claude] [--json]`: exit 0 all
  weekly windows fresh, 2 stale or none (report fresh readings), 1 the call
  failed. The default threshold is the server's (6 h unless configured);
  `--max-age` takes hours, minutes, days or seconds. Stale usage is a
  coordinator bug.
- **Checkouts** (`work checkouts report [--projects-dir DIR] [--no-fetch]
  [--host NAME] [--dry-run]`, on the machine holding them): scans direct git
  checkouts under `$WORK_PROJECTS_DIR` (default `~/projects`), fetches, and
  sends one snapshot per host (branches; dirty, ahead/behind, unpushed,
  fetch/scan failures). `--no-fetch` uses the last fetch; `--dry-run` prints
  and needs no token. No file names, contents, remote URLs or absolute paths
  are sent; nothing schedules it.
- **Reconcile** (since work-ledger `98a18ca`, 2026-12-16; routine in
  `work-session`): `work upsert <slug> --create-only ...` creates the item or
  returns the existing one unchanged (`exists ..., unchanged`, with `merged
  into <target>` when it was merged); `work session <slug> --client
  claude|happy|codex|pi --session ID [--host H --user U --link URL]
  [--takeover ID | --release]` records the session working on it (409 while
  another session ran it within 2 hours; take over only after asking the
  owner); `work merge <slug> --into <target>` merges a duplicate with its
  history.
- **Life items and to-dos**: `--kind life` with stages `open`, `active`,
  `done` (plus `blocked`, `parked`, `dropped`), `project` = the topic;
  `--due-on`/`--due-source` (a proposal until the owner confirms it),
  `--wanted-on`, `--finished-at` (the real completion time);
  `work items --kind life --owner jochen`, `work today [--all]`, `work today
  add "<text>" --topic T [--on D]`, `work today done <slug>`, and `work done
  "<title>" [--on D | --at TS] [--project P] [--note T]` for what the owner
  did themselves. Everything the work needs may go in, private and client
  content included (owner 2026-12-16: „Alles darf in die Work-App. Ausnahmen
  nur nach Rückfrage."; no client exception, owner 2026-12-17); leave
  something out only after asking the owner. Nothing private in ops-meta or
  other repositories, never a secret or token anywhere (`work-session`,
  section 0).
- **Coordinations** (`coordinator-start`): `work coord list|show|register|
  update|propose|withdraw`, the heartbeat `work heartbeat coord-<topic>
  --version N --session ID --note "<client> <host> <user> <folder>"`, the
  fence `--coordination <topic>@<version>` on writes (412
  `coordination_replaced`: this session was replaced, stop), and the daily
  selection `work daily record FILE` / `work daily show [--day D] [--item S]`.
  The Stamm is registered under its own key `stamm` (`coord-stamm`, no
  projects), not under a subject topic such as `agenten`. The daily
  selection is recorded only by [Journal] (`coordinator-start journal`, skill
  `journal`; owner 2026-12-17), the owner's daily session, which also creates
  the to-dos from its conversations as life items of the responsible topic;
  the coordinations, the Stamm included, nominate in their state's `Für
  Jochen:` lines.
- **Subjects** (Themen, since work-ledger 2026-12-17): the binding place for
  the current state of a project, strategy, process, product or area. A
  subject has a kind, an optional parent subject, a leading coordination from
  the register, a short state (`--summary`), a next step, a last check and its
  sources (links or paths the state was taken from); items are assigned to
  subjects, one of them primary per item. `work subject list [--lead <coord>]
  [--kind K] [--status S|--all] [--parent P|-] [--item <slug>] [--search
  "<words>"] [--featured] [--json]`; a coordination sees the subjects it leads
  with `work subject list --lead <topic>` (also on its page in the app).
  `work subject show <slug> [--json]` prints the state with its items and
  children. `work subject add <slug> --title "..." --kind
  project|strategy|process|product|area [--parent P] [--lead <coord>]
  [--summary/--next-step/--goal "..."] [--source [LABEL=]REF ...]` creates or
  returns the existing one unchanged. `work subject set <slug> --version N
  [fields] [--checked]` changes it against the version `show` printed (409
  with the current subject when someone else changed it: read, merge, repeat);
  `--checked` records that the state was checked now. `work subject link
  <slug> <item>... [--primary]` and `work subject unlink <slug> <item>...`
  assign items (`--primary` makes this the items' primary subject).
  **Valid decisions stand first in the summary** (owner 2026-12-28), one line
  each: `Gilt seit 19.12.2026 (Jochen): <rule>. Ersetzt: <what it replaces>.`
  `(Jochen)` only for what the owner said, after it the state as
  `Stand <day>: ...`. The session that hears the decision writes it at once
  and rewrites the line it replaces, so there is one valid line per question.
  First on trial with ten subjects: `upgrades`, `ai-coding-strategie`,
  `kontingente-ausnutzen`, `agent-stuff`, `deploy-werkzeug`, `homepage`,
  `python-podcast-site`, `django-cast`, `delve`, `work-app`.
  The item API is unchanged by subjects. Subjects are not `--topics` (free
  theme tags on items) and not campaigns. The owner's Home shows the subjects
  the coordinations mark `--featured` and the ones the owner pins; the agents'
  filters (project, owner, campaign, running by stage, open mail to-dos) are
  on the app's agents view (`/agents/`).
- **Search** (`work find <3-7 words, German and English>`) looks through items with
  notes, subjects, repository docs, rules, reports, the vault and the Claude
  memories at once, private things included, and names a session running on a
  hit. Use it before recommending, planning, reporting a fault or asking.
- Workers inside a project slice do not write to the app; their coordinator
  does, after verifying the report.

## Items

Slug: lowercase words with hyphens. Fields: `title`, `summary`, `decision`,
`decision_options`, `decisions`, `project`, `stage`, `owner`, `next_action`, `checked_at` (required on every
update), optional `repo_url` (network URL, never a local path), `branch`,
`commit`, `worktree`, `blocked_reason` (required for `blocked`), `notes`,
`evidence` (http(s) links; `--evidence` replaces the list). Omitted fields stay
unchanged. `notes` is the standing summary (`--notes` overwrites it); progress
goes in `work note`.

Every new item gets a `--summary` (at most 600 characters), kept true when the
item changes materially: 1-3 plain German sentences for the owner on the
problem or change, what will happen (or happened) and the benefit, without
paths, slice ids, line numbers or jargon, because the owner decides from the
tile ("Codex: archive slices from scout round 75" tells them nothing).
Example: `--summary "Im Archiv kann ein veralteter Admin-Stand neuere
Transkripte überschreiben. Es kommt eine Prüfung dazu, die das verhindert.
Nutzen: keine stillen Datenverluste."` `--decision "<one plain German
question>"` (at most 300 characters) only while the owner really has something
to decide ("Soll m4a in Delve unterstützt werden, oder reicht mp3?"). Since
2026-12-11 every decision is itself an owner question (counts as *needs you*,
listed on Home): the tile, the list and the item page link each question to
its **decision page**, where the owner reads the brief and answers with an
option button or free text. Do not also `work ask` the same question.

**Give the owner a brief, not just a question** (owner 2026-12-11: "was sind
C, D, E und F? das weiss ich natürlich alles nicht"). The owner decides on the
phone without your context; the brief must let the owner answer without asking
back:

- One question per decision; several questions are several decisions (at most
  5 per item), answered one by one. Never bundle "A? B? C?" into one text.
- `context`: 2-6 short lines on what it is about, what is settled, what the
  choice changes; name every abbreviation the options use. `-` lines become a
  list.
- `options`: a short `label` (the button) plus `detail`, `pros`, `cons`, a
  `url` to look at (draft, artifact, PR) and `recommended: true` on yours.
- `recommendation`: what you would do and why, one or two sentences.
- `links`: drafts side by side, artifacts, screenshots (`image: true`).
- Keep it to about two phone screens: at most 6000 characters per brief
  (context 3000, recommendation 1000, option detail 500, 4 pros and 4 cons
  of 200 each, 6 links); the API refuses more.
- `key`: a stable name, so you can rephrase and the answer names it.

For one question: `--decision "…" --decision-option "…" (repeatable)
--decision-context "…" --decision-recommendation "…" --decision-link
"label=URL"`. For several, or options with explanations: `--decisions-file
decisions.yaml` (YAML/JSON list, `-` for stdin; replaces all of the item's
decisions; work-ledger README, *Writing a decision brief*, has the format and
an example):

```yaml
- key: landing-entwurf
  question: Welcher Entwurf aus Runde 2 wird die Startseite?
  context: |
    Runde 2 hat vier Entwürfe für die Startseite ergeben (C, D, E, F).
    - Muss auf dem Handy zuerst funktionieren
  options:
    - {label: C – ruhig, detail: "Ein Satz, drei Schritte", pros: [lesbar], cons: [nüchtern], url: "https://example.org/runde-2/c", recommended: true}
    - {label: D – verspielt, detail: Illustrationen oben, cons: [langsam auf dem Handy], url: "https://example.org/runde-2/d"}
    - {label: E – dunkel, detail: "Dunkler Hintergrund, große Schrift", cons: [schwer lesbar in der Sonne], url: "https://example.org/runde-2/e"}
    - {label: F – Liste, detail: Nur eine Liste der Folgen, pros: [schnell], cons: [kein Einstieg für Neue], url: "https://example.org/runde-2/f"}
  recommendation: C, weil er auf dem Handy am klarsten ist.
- key: verkaeufer
  question: Verkauft die UG oder Jochen privat?
  context: |
    UG = die Unternehmergesellschaft (haftungsbeschränkt) des Projekts.
    Der Verkäufer steht im Impressum und auf jeder Rechnung.
    - Die UG hat schon ein Geschäftskonto, privat bräuchte eine Gewerbeanmeldung
  options:
    - {label: Die UG, pros: [Konto und Steuer schon da], recommended: true}
    - {label: Jochen privat, cons: [Gewerbeanmeldung nötig]}
  recommendation: Die UG, weil Konto und Buchhaltung schon laufen.
```

The answer arrives in `work responses` marked `decision:` or `decision
[key]:` (JSON `"decision": true`, `decision_key`): act on it, record the
outcome, `work consume` it, then clear or replace that decision: read `work
show <slug> --json`; the decision whose `request` is the response's `request`
is the one answered (none matches: it was re-asked meanwhile, leave it). Send
the remaining `decisions` with `--decisions-file`, or `--decision ""` when
none remain, always with `--expect-updated-at` from that same read (both
replace the whole list, so a decision added or changed meanwhile would
otherwise be withdrawn; on a conflict read again and check again). `work show
<slug>` lists each decision with its state and answer; `work show --json`
returns `decisions` in the shape `--decisions-file` takes. Re-sending the same
decisions changes nothing; a changed one (by `key`, else by question) asks
again, a left-out one is withdrawn, the others keep their answers.
`--decision-option` alone changes the options of the item's one decision;
`--decision ""` withdraws every unanswered one.

`owner` is who acts next: `claude`, `codex`, `herdr:<workspace label>`,
`jochen`.

## Planning

The owner steers by talking to the coordinator session (decision 2026-11-16):
chat instructions (assignments, priorities, stops, a delegated mandate) are
authoritative. The coordinator records each one (item fields or `work note`
"owner chat <date>: ...") and acts without re-confirmation in the web app
(`multi-agent-coordination`, **Planning and dispatch order**). The Codex
dispatch list is the queued runs in the work app (**Runs**); neither it nor the
rollback file flow's `coordination/codex/queue.txt` is a generated copy of
`/plan/`.

`/plan/`, `work next`, `work plan` and the upsert flags `--horizon`, `--topics`
and `--expedite` (live since 2026-11-08) are an optional overview, not a
dispatch precondition: an item need not be in Now to be dispatched. Where the
owner ranked Now / Next / Later on `/plan/` (an inbox of unplanned
`idea`/`designed` items, topic slugs on each card), respect that order. Stage
is execution progress; horizon is the owner's plan.

- `work plan [--json] [--project P] [--topic T] [--campaign C]` shows Now,
  Next, Later and Unplanned in order. `work next [--project P] [--topic T]
  [--campaign C] [--limit N]` returns available Now work in rank order: stage
  `designed` or `prototype`, no open owner request (bulk acceptance included),
  owner exactly `jochen`, `claude`, `codex` or `pi`; named workers
  (`herdr:<workspace>`), unknown owners, blocked and parked items are
  excluded. There is no live worker registry, so verify availability before
  dispatch. `--limit` (positive, default 1) applies after filtering across
  all pages; `--json` gives `count` and the pre-limit `available_count`. An
  incomplete read fails rather than look like an empty queue. The Now WIP
  warning above six items is a hint only.
- A read does not claim. Re-read before dispatch, check no worker owns the
  item, then claim with `--stage implementing --owner <worker>` and
  `--expect-updated-at` from `work show <slug> --json`.
- Agents create items only at the end of Next or Later: `work upsert <slug>
  --title "..." --summary "..." --project P --stage idea --horizon next
  --topics security,infra --checked-at now` (no rank or neighbours; the server
  appends). `--topics` takes at most five slug-validated free topics (`""`
  clears); reuse slugs `work plan` shows. Topics name themes (`infra`,
  `podcast`), never a campaign, queue or source: those go in `--campaign
  <slug>` (one slug, `""` clears; `work items --campaign <slug>`). `mail`
  marks the to-dos of mail threads (`mail-<8 hex>`, `work-session` section 1,
  **Mail items**; `coordinator-start` section 7, **Mail to-dos**). The
  `codex-burn` campaign (November 2026) is finished history: read it with
  `--campaign codex-burn`, never tag new items with it or use it as a topic.
- Check the owner's rejections first: `work rejected --search "<key words of
  the title>" [--project P]`. A match means the owner already said no
  (*Not wanted*, with date and reason); re-propose only if something materially
  changed, and say in the notes what. `work upsert` also warns on stderr
  (`previously_rejected` in the API answer) after the write: with nothing
  material changed, retire a new item with `--stage dropped` and a `work
  note` naming the rejection; otherwise record the change in its notes
  (`--expect-updated-at` on an existing item, since `--notes` overwrites).
  Only the owner rejects; tokens only read rejections.
- Agents do not reorder items or change horizons on their own, also not within
  Next; routine updates omit horizon and rank. An owner instruction in the
  chat to reorder or move is applied and noted; otherwise proposals go in the
  chat summary, not as requests. Expedite (at most one item) is owner-only:
  the token API rejects `--expedite` / `--no-expedite` changes, and it neither
  overrides rank order nor permits reordering.
- At each quota reset and weekly, summarize in chat what ran, what is blocked
  and the next candidates, so the owner can re-steer.
- `work plan --format queue` prints the plan as a queue listing for reading;
  it never writes `queue.txt`. The one-off `manage.py import_plan_queues`
  (2026-11-08) has run and is not rerun (work-ledger README if ever needed).

## Runs

Since the cutover of 2026-12-03 (`cat ~/.config/coordination/source` prints
`workapp`), every worker, scout, implementation, clerk and weekly run is a
record in the work app's `runs` app; `~/workspaces/ws-work-planning/coordination`
is frozen and read only. Only after a rollback within the two-week window
(agent-stuff `coordination/CUTOVER.md`) does the file flow apply again
(`multi-agent-coordination/file-flow.md`). Contract: work-ledger
`docs/runs-api.md`. A run belongs to an item (`--item`); stages, notes and
owner requests stay on the item.

```sh
work run create NAME --kind worker|scout|implement|clerk|weekly --item SLUG --brief-file F \
    --integrates|--no-integrates [--repo owner/name] [--parent RUN]
work run list [--state S] [--kind K] [--item SLUG] [--unacknowledged] [--active] [--since ISO] [--json]
work run show NAME [--json]            # report, attempts, handoff, cleanup
work run assign NAME --host studio|atlas  # starts it (worker, scout): that host's agent-run deliver
work run ack NAME --attempt UUID       # after handling a finished attempt (attempt-exact)
work run restart|cancel NAME           # coordinator; nothing restarts by itself, except runs a shutdown, reboot or logout killed (agent-run after-boot; not cancelled or acknowledged ones)
work run release NAME --reason "dropped <why>"
work run resolve-intent NAME --note TEXT
work flag list | set NAME VALUE --reason R [--starts-at ISO] [--expires-at ISO | --no-expiry] | clear NAME   # approval.<pool>: coordinator-start, Lage
work heartbeat coordinator --note "periodic check"
work heartbeats
work hosts [--json]                    # per host: heartbeat age, load, heavy slots, placement pressure
```

Each run has an owner-only, read-only page `/runs/<name>/` (brief, attempts
with host, pool, model, exit code and report, parent and child runs, merge
SHA); item pages and the System page link to it.

Starting, reporting and handoffs are `agent-run`'s job after `work run
assign` (`multi-agent-coordination`), not `work run start|finish` by hand.
Flags: `dispatch_paused` (no start anywhere),
`account_override` (pool for new worker, scout, implement and clerk attempts), `scheduler_host`,
`watchdog_primary`. The server redacts every text written to a run with its
secret check; briefs still carry no secrets.

## Stage ladder

Each stage is a distinct claim: record the strongest stage you verified, not
the one you expect, and never "done".

| Stage | Verified by |
|-------|-------------|
| `idea` | noted only |
| `designed` | an accepted design or plan exists |
| `prototype` | throwaway or synthetic exploration, not production code |
| `implementing` | production work under way |
| `reviewed` | an independent review gate passed |
| `local` | commit exists only in a local checkout |
| `pushed` | `git ls-remote` shows the commit on a non-default branch |
| `merged` | the commit is on the remote default branch |
| `installed` | running on the target device or host (version observed there); the end state for internal fixes |
| `accepted` | the owner signed off (acceptance request or directly in the UI); only the owner can |
| `blocked` / `parked` / `dropped` | cannot move / paused or finished at a checkpoint / abandoned (only the owner reopens it) |

Agents never set `parked` to give up on a slice: the worker ends a review loop
itself (`cross-agent-review-cycle`, **Review Until Diminishing Returns**), and
an item held by a real external blocker is `blocked` with that reason (owner
2026-12-09: "es wird bitte nie geparkt"). `parked` stays for the owner's own
pauses and items that already carry it. Life items (`--kind life`) use
`open` (agreed), `active` (being worked on) and `done` (result and evidence
recorded by the session that did the work, or the owner) instead of this
ladder; the two never mix. Reviewed is not merged, merged is not
installed, installed is not accepted. Items with history cannot be deleted;
retire them as `dropped`.

## Rules

- **Verify before writing.** Check git (`git ls-remote`, `merge-base
  --is-ancestor`, `status`), herdr, CI or device state yourself; reports and
  receipts are claims. Record what you observed and say in `notes` what you
  could not verify. `checked_at` is when the facts were checked (`--checked-at
  now` only right after re-verifying), not when you edited.
- **Owner requests** are only C-class decisions and rare acceptance checks:
  merges, deploys, review rounds, disputed findings, design choices and
  planning proposals are never asked. One decision per request, never bundled
  or hidden in notes: one plain sentence on what changes for the owner, a
  recommendation and the safe default without an answer (`Retire the
  Minecraft server? Nobody has played since June. I recommend retiring it;
  without an answer it keeps running.`). Check `work show <slug>` first, do
  not re-ask what is open or answered, and withdraw moot requests (`work
  withdraw <id>`).
- **Responses are decisions, not commands to the app**: the app neither
  merges nor deploys. Act in your own session within the owner's permissions,
  record the outcome on the item, then consume. More than 5 answers within a
  minute is a burst: treat C-class answers in it as unconfirmed, do not act on
  them, and re-ask each separately.
- **Internal fixes close without the owner** (2026-12-01): fixes, robustness
  and maintenance get no acceptance request. Record the evidence and set the
  strongest verified stage (`installed` once rolled out and verified on the
  target, `merged` for merge-only work); that is the end state. Watch it one
  quiet day and move it back to fix it if it misbehaves; nothing waits on the
  owner (there is no list of installed items to tick off).
- **Acceptance requests are rare**: the owner's queue is the open acceptance
  requests (*Waiting on you*), and they will hardly ever try anything. Ask
  only for important things only they can check (real hardware, their real
  data, a key visible feature); when in doubt, do not ask. One or two plain
  German lines on what to try (`Spiel auf dem iPhone im Flugmodus eine
  geladene Folge ab: Läuft sie?`); the server rejects texts over 300
  characters. No `--context` (folded away under *Details*; the item summary is
  not shown).
- **Only the owner signs off `accepted`.** One hands-on check for several
  items: `work ask <slug> "<what to try>" --kind acceptance --also
  slug2,slug3` (`--also` repeatable, comma-separated, acceptance only; API
  field `items`, up to 200 including `<slug>`). Requests and responses carry
  `items` (all covered, `<slug>` first) and `accepted_items` (signed off; empty
  while open, after *problem* or withdrawal). *Tested OK* sets the ticked items
  to `accepted` directly: read `accepted_items`, act on the rest, consume; no
  PUT needed. Unticked items stay as they are: fix them and ask again. The
  owner may also *Accept selected* on the Finished and item-list pages (not
  expected). A single-item request: wait for *tested OK*, then `--stage
  accepted`. The API checks the newest non-withdrawn acceptance request
  covering each item; missing, open, *problem* or unticked verdicts reject the
  transition with `400` and `details.stage`, and creating an item at
  `accepted` fails. A *Tested OK* is single-use after a later owner stage
  decision: if the owner moves the item away from `accepted` (UI, admin, or an
  owner-controlled import), ask again (`400`, `details.stage` says so).
  Re-sending `accepted` for an accepted item is allowed; token stage changes do
  not void the answer.
- **A mail an agent wrote is not done** (owner 2026-12-17; `work-session`,
  section 0): until a mail went out with a text the owner wrote or approved
  (or the owner decided that none is needed), an agent's text or draft for it is material only, also next to a text the
  owner began and also when the owner asked for it. Its item is never `done`
  and never waits on sending on such a text: it stays or goes back to `open`
  (a `dropped` one stays dropped, below), owner `jochen`, next action „mit
  Jochen von vorn durchgehen“; its summary, notes and next action never say
  „Entwurf liegt“ or „Text fertig, du sendest“.
- **Only the owner reopens `dropped`**: a token gets 400 moving out of it, and
  an approve answer does not reopen it. Raise it in the weekly chat check (as a
  C-class ask only if it is one). Tokens may still drop items and edit other
  fields of dropped items.
- **Avoid lost updates.** Progress goes in `work note` (never conflicts, does
  not change `updated_at`). For fields others may have edited (`--notes`,
  `--evidence`, `--owner`, `--next-action`) pass `--expect-updated-at
  <updated_at>` from `work show <slug> --json`; on HTTP 409 (exit 1) re-read,
  merge, retry.
- **A failed read is not an empty ledger.** The CLI exits 1 with a one-line
  `work: ...` when the app is unreachable or something else answers
  (`unexpected non-JSON response from <base> (HTTP <status>)`: proxy, login or
  maintenance page). Check `WORK_API_URL` and the app's health and retry;
  never write items or report "nothing in flight" from a failed command.
- **No secrets in the ledger**: no credentials, tokens or cookies. Prefer a
  summary and a link to a receipt over a raw terminal log; a log excerpt the
  work needs may go in once it is checked for secrets. Private and client
  content is allowed (owner 2026-12-16, see life items above).

## Worktrees and closeout

- Name a new worktree `ws-<item-slug>` under `~/workspaces` (e.g.
  `~/workspaces/ws-podcast-main-integration/podcast`) and record the path in
  the item's `worktree` field when creating or claiming the item; that field
  keeps the checkout out of `workspace-gc`'s removable set while the item is
  active.
- When an item reaches `merged`, `accepted` or `dropped`, the coordinator
  removes its worktree (a merge agent removes its own once the merge is
  verified on the remote): verify it is clean and pushed, then use the guarded
  single-path removal, which refuses anything not class A:

  ```sh
  ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove <path>          # dry run: class and reasons
  ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply <path>
  ```

  Fallback: `git worktree remove <path>` without `--force`. Never `--force`,
  never `rm -rf` a checkout. If removal is refused (dirty, unpushed, stash,
  device backups, in use), leave it and say why in `notes`. Afterwards clear
  the field (`--worktree ""`) and `work note <slug> "worktree removed <date>"`.
- A daily Studio job (`workspace-gc report --apply`, 08:00) removes class A
  checkouts itself (clean, every commit on the network remote, idle 48 hours,
  not in use, not the `worktree` of an active item) and top-level workspace
  directories empty for 6 hours, writes what it removed and what remains (B
  after a push, C needing the owner) to
  `~/.local/state/workspace-gc/latest.txt`, and keeps the item
  `workspace-gc-report` current. It needs no approval and never touches B, C
  or D. A checkout you still need must therefore be an active item's
  `worktree` or hold the unpushed or uncommitted work that makes it B or C.
- An hourly job on the Studio and atlas (`repos-autosync`, LaunchAgent
  `de.wersdoerfer.repos-autosync`, chezmoi) runs `repos sync` and keeps
  `repos-sync-<host>` current: `blocked`, owner `claude`, listing the
  repositories it could not sync (dirty, diverged, off-branch, ahead in a pull
  entry) in blocked reason and next action; `installed` when all are in sync.
  After 6 idle hours it starts a headless agent per leftover (matters
  included); questions land on that item. Rules: `~/.config/repos/README.md`
  ("Scheduled sync").

## Example

```sh
work upsert podcast-main-integration \
  --stage merged --commit f26cc99 --next-action "Deploy (A-class) and record installed" \
  --evidence "Commit=https://github.com/ephes/podcast/commit/f26cc99" --checked-at now
```
