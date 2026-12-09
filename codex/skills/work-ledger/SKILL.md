---
name: work-ledger
description: Use when coordinating multi-project agent work through the owner's work app (https://work.home.xn--wersdrfer-47a.de, repo github.com/ephes/work-ledger) - reading what is in flight or waiting on the owner, recording a stage change, asking the owner something, picking up the owner's answers, or reporting subscription usage. Provider-neutral; shared by Claude, Codex and Pi coordinators.
---

# Work Ledger

The work app at `https://work.home.xn--wersdrfer-47a.de` is the source of truth
for multi-project agent work. Chat history, worker reports and old dashboards
are not. Coordinators use it through the `work` CLI in `~/projects/work-ledger`
(a thin client for the token API under `/api/`). The repository `README.md`
documents the API; this skill is the working summary.

The YAML files in `ledger/items/` are frozen history (imported once); do not
edit them. `receipts/` holds campaign receipts that evidence links point to.

## Setup

The shared `coordinator` token and URL live in `~/.config/work/env` (mode 600).
Never print, copy or commit the token.

On the Studio, run the CLI through the `work` command on PATH
(`~/.local/bin/work`, managed by chezmoi). It loads the env file into its own
process without echoing it, runs `uv run --project ~/projects/work-ledger work`
with your arguments, works from any directory, and exits with a clear error if
the env file, the checkout or `uv` is missing:

```sh
git -C ~/projects/work-ledger pull --ff-only
work items
```

Fallback where the wrapper is not installed: load the env per command in a
subshell, never with `set -x` or `env`/`printenv` in the same command:

```sh
bash -c 'cd ~/projects/work-ledger && set -a && . ~/.config/work/env && set +a && uv run work items'
```

Name yourself so the history reads `api:<token>/<agent>` instead of only the
shared token: `export WORK_AGENT=<name>` (lowercase letters, digits, dashes,
max 40) or `--agent <name>` on any command, which overrides it.

## When to use

- **Read** (`work items`, `work show <slug>`) before choosing, resuming or
  reporting on cross-project work, and when the owner asks what is in flight or
  what waits on them.
  Match repository state with `work items --commit <prefix>` (4-40 hex
  characters, also matches stored abbreviated commits) or
  `work items --branch <name>` (exact branch name); these search the item's
  own fields, not notes, evidence or a request's CI target.
  `work items`, `work notes <slug>` and `work responses` fetch every page, so
  the list is complete; with `--json` the output carries `count`, `truncated`
  and `next_cursor: null`. Treat a stderr warning (`showing N of M`, or a
  server that does not report totals) or `truncated: true` as an incomplete
  read: run it again before concluding that an item or answer does not exist.
- **Check rejections** (`work rejected --search "<words>" [--project P]
  [--json]`) before creating an item or proposing work: the owner's *Not
  wanted* decisions, with date and reason (rule under **Planning and picking
  work**).
- **Update** (`work upsert <slug> ...`) when an item changes stage, owner or
  next action, becomes blocked, or new evidence (commit, receipt, install)
  exists.
- **Note progress** (`work note <slug> "<text>" [--link URL]`) to append to the
  item's history without touching its fields; `work notes <slug>` lists them.
- **Ask** (`work ask <slug> "<text>" --kind question|approval|acceptance`)
  rarely: only for C-class decisions (`multi-agent-coordination`,
  **Decision classes**) and the rare acceptance checks only the owner can do
  (**Rules**, *Acceptance requests are rare*). Unknown means
  investigate and decide, never ask and never park (owner 2026-12-09).
- **Pick up answers** (`work responses`) at the start of a coordination turn;
  act on each one, then `work consume <id>`.
- **Report usage** for the weekly windows only. On the Studio (from the
  coordination cutover also on atlas) the LaunchAgent
  `de.wersdoerfer.usage-collect` does it every 15 minutes for both Claude
  accounts and Codex. By hand, when that is stale or off the Studio:
  `agent-stuff/tools/claude-usage-read/bin/claude-usage-read [config dir]
  --report --pool claude|claude-katharina`, or per weekly window `work usage
  report --provider claude --pool claude --window "<window, e.g. Weekly · all models>" --used <pct> --resets-at <iso>
  --observed-at now --source "claude-desktop get_usage"`; `work usage
  collect-codex`. Stale usage is a coordinator bug.
  Check `work usage status [--max-age 3h] [--provider claude] [--json]`
  before relying on usage numbers: exit 0 means all weekly windows are fresh,
  2 means stale or no weekly readings, and 1 means the call failed. The default
  threshold comes from the server (6 h unless configured); `--max-age` accepts
  hours, minutes, days or seconds. Report fresh readings on exit 2.
- **Report checkouts** with `work checkouts report [--projects-dir DIR]
  [--no-fetch] [--host NAME] [--dry-run]` on the machine holding them. It scans
  direct git checkouts under `$WORK_PROJECTS_DIR` (default `~/projects`),
  fetches remotes and sends one snapshot per host of branches and counts
  (dirty, ahead/behind, unpushed, fetch/scan failures). `--no-fetch` uses the
  last fetch; `--dry-run` prints without sending and needs no token. No file
  names, contents, remote URLs or absolute paths are sent; nothing schedules it.
- Workers inside one project slice do not write to the app; their coordinator
  does, after verifying the report.

## Items

Slug: lowercase words with hyphens. Fields: `title`, `summary`, `decision`,
`project`, `stage`, `owner`, `next_action`, `checked_at` (required on every update), optional
`repo_url` (network URL, never a local path), `branch`, `commit`, `worktree`,
`blocked_reason` (required for `blocked`), `notes`, `evidence` (http(s) links;
`--evidence` replaces the list). Fields not given stay unchanged. The `notes`
field is the item's standing summary and `--notes` overwrites it; progress goes
in `work note`.

**Always set `summary` when creating an item** (`--summary`, at most 600
characters), and keep it true when the item changes materially: 1–3 plain
German sentences for the owner saying what the problem or change is, what will
happen (or happened), and the benefit. No file paths, slice ids, line numbers
or internal jargon. The owner decides from the tile; a title like "Codex:
archive slices from scout round 75" tells them nothing. Example:
`--summary "Im Archiv kann ein veralteter Admin-Stand neuere Transkripte
überschreiben. Es kommt eine Prüfung dazu, die das verhindert. Nutzen: keine
stillen Datenverluste."` Set `--decision "<one plain German question>"` (at
most 300 characters) only while the owner really has something to decide about
the item, e.g. "Soll m4a in Delve unterstützt werden, oder reicht mp3?"; clear
it with `--decision ""` once answered. Both show on the owner's tiles; the
decision is highlighted. A decision does not replace `work ask` for C-class
questions: ask, and mirror the question in `--decision`.

`owner` is who acts next: `claude`, `codex`, `herdr:<workspace label>`,
`jochen`.

## Planning and picking work

Who steers (owner decision 2026-11-16): the owner steers by talking to the
coordinator session. His chat instructions (assignments, priorities, stops,
a delegated mandate) are authoritative; the coordinator records each one in
the ledger (item fields or a `work note` "owner chat <date>: ...") and acts
without re-confirmation in the web app (`multi-agent-coordination`,
**Planning and dispatch order**). Until the coordination cutover the Codex
dispatch list is ws-work-planning `coordination/codex/queue.txt`, edited by the
coordinator and refilled by the Codex autoround; from the cutover it is the
queued runs in the work app (**Runs** below). Neither is a generated copy of
`/plan/`.

`/plan/`, `work next`, `work plan` and the `--horizon`/`--topics`/
`--expedite` upsert flags are live since 2026-11-08 and are an optional
overview, not a dispatch precondition: an item need not be in Now to be
dispatched. On `/plan/` the owner may rank Now / Next / Later (↑ ↓ ⤒ and
→ Now/Next/Later buttons), with an inbox of unplanned `idea`/`designed` items
and free topic slugs shown on each card; where he did, respect that order.
Stage describes execution progress; horizon describes the owner's plan.

The `campaign` field is live (`--campaign <slug>`, `work items --campaign
<slug>`). The `codex-burn` campaign (Codex burn-down, November 2026) is
finished history: read its items with `--campaign codex-burn`, never tag new
items with it, and never use it as a topic.

- Read `work plan` for the ordered plan, or `work plan --json` for structured
  data. The plan includes Now, Next, Later and Unplanned, with `--project P`,
  `--topic T` and `--campaign C` filters. Use
  `work next [--project P] [--topic T] [--campaign C] [--limit N]` to read available
  work from **Now**, in the same rank order: stage `designed` or `prototype`,
  no open owner request (including bulk acceptance), and owner exactly
  `jochen`, `claude`, `codex` or `pi` (the owner/coordinator pool identities).
  Named workers such as `herdr:<workspace>` and unknown owners are excluded;
  there is no live worker registry, so verify availability before dispatch.
  Blocked and parked items are excluded. `--limit` is positive, defaults to 1,
  and applies after filtering across all pages. `--json` includes the returned
  `count` and pre-limit `available_count`. Incomplete reads fail instead of
  appearing as an empty ready queue. The Now WIP warning above six items is a hint;
  `work next` still returns available work.
- A read does not claim an item. Re-read before dispatch, check that no worker
  already owns it, then claim with `--stage implementing --owner <worker>`
  and `--expect-updated-at` from `work show <slug> --json`.
- Agents create new items only at the **end of Next or Later**:
  `work upsert <slug> --title "..." --summary "..." --project P --stage idea
  --horizon next --topics security,infra --checked-at now`. Omit rank and neighbours; the
  server appends. `--topics` supplies at most five slug-validated free topics
  (no Topic table); `--topics ""` clears the list. Omitted fields stay unchanged.
  Reuse topic slugs already shown by `work plan` where they fit. Topics name
  themes (`infra`, `podcast`), never a campaign, queue or source: mark those
  with `--campaign <slug>` (one slug; `--campaign ""` clears it) and list them
  with `work items --campaign <slug>`.
- **Check the owner's rejections first.** Before creating an item or proposing
  work, run `work rejected --search "<key words of the title>"` (add
  `--project P` to narrow it). The owner marks unwanted ideas *Not wanted* in the
  app; a match means he already said no. Do not re-propose it unless something
  materially changed, and then say in the item's notes what changed since the
  rejection (date and reason are in the listing). `work upsert` also warns on
  stderr (`previously_rejected` in the API answer) when an item matches a
  rejection; the write has already happened, so act on it: if nothing material
  changed, retire a new item with `--stage dropped` and a `work note` naming
  the matched rejection; otherwise record what changed in its notes (`--notes`
  overwrites the summary, so use `--expect-updated-at` on an existing item).
  Only the owner rejects; tokens can only read rejections.
- **Agents do not reorder items or change horizons on their own initiative**,
  including within Next. Routine stage/owner updates omit horizon and rank.
  When the owner asks for a reorder or a horizon change in the coordinator
  chat, the coordinator applies it and notes the instruction; otherwise raise
  proposals in the chat summary, not as separate requests. Expedite is a
  boolean flag with at most one item; it does not grant permission to change
  order or horizon. `--expedite` / `--no-expedite` express booleans, but the
  token API rejects changes to this owner-only flag. Expedite does not
  override rank order.
- At each quota reset and weekly, summarize in chat what ran, what is blocked
  and the coordinator's next candidates, so the owner can re-steer.
- `work plan --format queue` prints the plan as a queue listing for reading
  or comparison; it never overwrites `coordination/codex/queue.txt`. The
  one-off `manage.py import_plan_queues` (2026-11-08) has run and is not
  rerun; see the work-ledger README if it is ever needed again.

## Runs (coordination state, from the cutover)

From the evening the coordinator runs agent-stuff `coordination/CUTOVER.md`
(plan `coord-state-work-app`; `cat ~/.config/coordination/source` prints
`workapp`), every worker, scout, implementation, clerk and weekly run is a
record in the work app's `runs` app instead of files in
`~/workspaces/ws-work-planning/coordination` (frozen, read only). Until then
the file flow in `multi-agent-coordination` applies unchanged. Contract:
work-ledger `docs/runs-api.md`. A run belongs to an item (`--item`); the
ledger rules above (stages, notes, owner requests) stay on the item.

```sh
work run create NAME --kind worker|scout|implement|clerk|weekly --item SLUG --brief-file F \
    --integrates|--no-integrates [--repo owner/name] [--parent RUN]
work run list [--state S] [--kind K] [--item SLUG] [--unacknowledged] [--active] [--since ISO] [--json]
work run show NAME [--json]            # report, attempts, handoff, cleanup
work run ack NAME --attempt UUID       # after handling a finished attempt (attempt-exact)
work run restart|cancel NAME           # coordinator; nothing restarts by itself
work run release NAME --reason "dropped <why>"
work run resolve-intent NAME --note TEXT
work flag list | set NAME VALUE --reason R [--expires-at ISO] | clear NAME
work heartbeat coordinator --note "periodic check"
work heartbeats
```

Starting, reporting and handoffs are `agent-run`'s job
(`~/projects/agent-stuff/tools/agent-run/bin/agent-run <name>`), not done by
hand with `work run start|finish`. Flags: `dispatch_paused` (no start
anywhere), `account_override` (pool for every kind except `implement`),
`scheduler_host`, `watchdog_primary`. Every text written to a run is redacted
by the server's secret check; still never put secrets in a brief.

## Stage ladder

Each stage is a distinct claim. Never write "done"; pick the strongest stage you
verified, not the one you expect.

| Stage | Verified by |
|-------|-------------|
| `idea` | noted only |
| `designed` | an accepted design or plan exists |
| `prototype` | throwaway or synthetic exploration exists, not production code |
| `implementing` | production work under way |
| `reviewed` | an independent review gate passed |
| `local` | commit exists only in a local checkout |
| `pushed` | `git ls-remote` shows the commit on a non-default branch |
| `merged` | the commit is on the remote default branch |
| `installed` | running on the target device or host (version observed there); the end state for internal fixes |
| `accepted` | the owner signed off via an acceptance request or directly in the UI; only the owner can sign off |
| `blocked` / `parked` / `dropped` | cannot move / paused or finished at a checkpoint / abandoned (only the owner reopens it) |

Agents never set `parked` to give up on a slice: review rounds run until the
last round is clean (`cross-agent-review-cycle`, **Review Until Clean**), and
an item that cannot move because of a real external blocker is `blocked` with
that reason (owner 2026-12-09: "es wird bitte nie geparkt"). `parked` stays for
the owner's own pauses and for items that already carry it.

Reviewed is not merged, merged is not installed, installed is not accepted.
Items with history cannot be deleted; retire them as `dropped`.

## Rules

- **Verify before writing.** Check git (`git ls-remote`, `merge-base
  --is-ancestor`, `status`), herdr, CI or device state yourself. Worker reports
  and receipts are claims; record what you observed, and say in `notes` what
  you could not verify.
- **`checked_at` is when the facts were checked** (`--checked-at now` only if
  you just re-verified them), not when you edited the item.
- **Owner requests** are only C-class decisions (`multi-agent-coordination`,
  **Decision classes**) and rare acceptance checks (below): merges,
  routine deploys, review rounds, disputed findings, design choices and
  planning proposals are never asked. Each request is one plain-language sentence saying what changes for
  the owner, plus a recommendation and the safe default if he does not answer
  (`Retire the Minecraft server? Nobody has played since June. I recommend
  retiring it; without an answer it keeps running.`). One decision per
  request, never bundled with others or hidden in notes. Check `work show
  <slug>` first and do not re-ask something already open or answered;
  withdraw requests that became moot (`work withdraw <id>`).
- **Owner responses are decisions, not commands to the app.** The app does not merge or deploy. Act on a response in your own session, within the permissions the
  owner gave, record the outcome on the item, then consume the response.
  When answers arrive seconds apart (e.g. more than 5 in a minute), treat
  C-class answers in that burst as unconfirmed: do not act on them, and re-ask
  each one separately.
- **Internal fixes close without the owner** (owner 2026-12-01). Internal
  fixes, robustness and maintenance work never get an acceptance request.
  Record the evidence and set the strongest verified stage: `installed` once
  rolled out and verified on the target (`merged` for merge-only work). That
  is the end state. Watch it for one quiet day; if it misbehaves, move it back
  and fix it, otherwise there is nothing more to record. Nothing in the owner's
  view waits on such items: the work app has no list of installed items to
  tick off.
- **Acceptance requests are rare.** The owner's acceptance queue is only the
  open acceptance requests (cards under *Waiting on you*), and he will hardly
  ever try anything himself. Ask only for really important things that only
  he can check: real hardware, his real data, a key visible feature. When in
  doubt, do not ask. The text is one or two plain German lines saying what to
  try, without technical detail (`Spiel auf dem iPhone im Flugmodus eine
  geladene Folge ab: Läuft sie?`). The server rejects acceptance texts
  over 300 characters. Do not pass `--context`; on an acceptance card it is
  folded away under *Details*, and the item's summary is not shown.
- **Only the owner signs off `accepted`.** For a few related items that need
  the same hands-on check, use `work ask <slug> "<what to try>" --kind acceptance --also slug2,slug3`.
  `--also` is repeatable and comma-separated, only for acceptance; API field
  `items`, up to 200 items total including `<slug>`. Requests and responses
  carry `items` (all covered slugs, `<slug>` first) and `accepted_items` (the
  slugs signed off; empty while open, after *problem* or withdrawal).
  The owner's *Tested OK* sets all ticked items in a bulk request to `accepted`
  directly: read `accepted_items`, act on the rest, then consume the response;
  no PUT to `accepted` is needed. Unticked items stay unchanged; fix them and
  ask again. The owner can still accept installed items directly with
  *Accept selected* on the Finished and item-list pages; he is not expected
  to. A single-item request keeps the existing flow: wait for
  *tested OK*, then set `--stage accepted`. The API checks the newest
  non-withdrawn acceptance request covering each item; missing, open,
  *problem* or unticked verdicts reject that transition with `400` and
  `details.stage`. Creating an item directly at `accepted` also fails.
  Treat the answer as single-use after a later owner stage decision: if the
  owner moves the item away from `accepted` in the UI or admin (for example,
  reopens it), the old *Tested OK* no longer unlocks `accepted`. The API
  returns `400` with `details.stage` saying to ask again; open a new acceptance
  request and wait for a new answer. An owner-controlled import that changes
  the stage also voids the answer. Re-sending `accepted` for an already
  accepted item is allowed; token stage changes do not void the answer.
- **Only the owner reopens `dropped`.** A token cannot move an item out of
  `dropped` (400). If a dropped item should come back, raise it in the weekly
  chat check (as a C-class ask only if it is one) and wait for the owner to
  reopen it in the UI; an approve answer does not reopen it. Tokens may still drop items and update
  other fields of a dropped item.
- **Avoid lost updates.** Many agents write the same items. Use `work note`
  for progress (notes never conflict and do not change `updated_at`). When
  changing fields an owner or another agent may have edited (`--notes`,
  `--evidence`, `--owner`, `--next-action`), pass the `updated_at` from
  `work show <slug> --json` as `--expect-updated-at <updated_at>`; on a
  conflict (HTTP 409, exit 1) re-read, merge and retry.
- **A failed read is not an empty ledger.** The CLI exits 1 with a one-line
  `work: ...` message when the app cannot be reached or something other than
  the API answers (`unexpected non-JSON response from <base> (HTTP <status>)`:
  a proxy, login or maintenance page). Check `WORK_API_URL` and the app's
  health, retry, and do not write items or report "nothing in flight" from a
  failed command.
- **Never record secrets**: no credentials, tokens, cookies, raw financial or
  résumé data, or raw terminal logs. Summarize and link a receipt instead.

## Worktrees and closeout

- Name a new worktree `ws-<item-slug>` under `~/workspaces` (for example
  `~/workspaces/ws-podcast-main-integration/podcast`) and record that path in the
  item's `worktree` field when you create or claim the item. The field is what
  keeps the checkout out of `workspace-gc`'s removable set while the item is
  active.
- When an item reaches `merged`, `accepted` or `dropped`, the coordinator
  removes that item's worktree (a merge agent removes it itself once the merge
  is verified on the remote). First verify that it is clean and pushed. Then
  run the guarded single-path removal, which refuses anything that is not class
  A (removable):

  ```sh
  ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove <path>          # dry run: class and reasons
  ~/projects/agent-stuff/tools/workspace-gc/bin/workspace-gc remove --apply <path>
  ```

  `git worktree remove <path>` without `--force` is the fallback. Never use
  `--force` and never `rm -rf` a checkout. If removal is refused (dirty,
  unpushed, stash, device backups, in use), leave the checkout and say why in
  the item's `notes`.
- Record the removal on the item: clear `worktree` (`--worktree ""`) and add
  `work note <slug> "worktree removed <date>"`.
- A daily job on the Studio (`workspace-gc report --apply`, 08:00) removes
  class A checkouts itself: clean, every commit on the network remote, idle for
  48 hours, not in use and not the `worktree` of an active item. It also
  removes top-level workspace directories that have been empty for 6 hours. It
  writes what it removed and what remains (B after a push, C needing the owner)
  to `~/.local/state/workspace-gc/latest.txt` and keeps the item
  `workspace-gc-report` current. It needs no approval and never touches classes
  B, C or D. So a checkout you still need must have its path in an active
  item's `worktree` field, or hold the unpushed or uncommitted work that makes
  it B or C.

- An hourly job on the Studio and on Atlas (`repos-autosync`, LaunchAgent
  `de.wersdoerfer.repos-autosync`, chezmoi-managed) runs `repos sync` and keeps
  `repos-sync-<host>` current: stage `blocked`, owner `claude`, with the
  repositories it could not sync (dirty, diverged, off-branch, ahead in a
  pull entry) in blocked reason and next action; `installed` when all are in
  sync. After 6 idle hours the same job starts a headless
  agent for every leftover (matters included); questions land on that item.
  Rules: `~/.config/repos/README.md` ("Scheduled sync").

## Example

```sh
work upsert podcast-main-integration \
  --stage merged --commit f26cc99 --next-action "Deploy (A-class) and record installed" \
  --evidence "Commit=https://github.com/ephes/podcast/commit/f26cc99" --checked-at now
```
