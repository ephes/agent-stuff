# coordinator-start changelog

## Unreleased

- Stamm v12 and topic v7. The Stamm restarts a Happy daemon that is down for 30 minutes without asking
  (`happy-agent-env reload`, owner 2026-12-28) and tells the owner afterwards. Runs are only assigned
  (`work run assign`); `agent-run deliver` starts them. A question already asked is no news.

- Section 8, Happy: ask in chat and end the turn, a question tool only with a time limit; no check results to
  the bot `chief_of_staff`. Claude Desktop: the full check comes every 50 minutes, also without a campaign, and
  names old items and questions once a week, which the coordination checks itself.

- Section 5 **Lage**: date, subscriptions and approvals reach every coordination by themselves
  (`tools/lage`); the Lage decides over a note, the owner's newer word is recorded with full dates. Stamm v11
  and topic v6 start work only on pools that the Lage shows as `ERLAUBT`, instead of naming one pool as disabled.

- Section 8: in Claude Desktop `tools/coord-check` replaces the cron job (owner 2026-12-27). A start
  deletes this skill's cron jobs and starts the loop as a background command; its end wakes the
  session. Every owner message checks with `coord-check status` whether an app restart ended it. Other
  clients keep their way. The prompts are unchanged and serve as the checklist.

- Happy can list and cancel scheduled messages (`list_scheduled_messages`, `cancel_scheduled_message`,
  checked in Happy 2026.12.5); section 8 said it could not. The chain now takes its pending link from that
  list and cancels doubled links and the old link after a handover or a new prompt, but only messages it
  knows by id as its own check (the list shows no text). Without the list the marker in the heartbeat note
  and the conversation decide as before. The prompts are unchanged.

- Coordination inboxes in Stamm v10, topic v5 and Journal v5. Reload all three
  after the work app and CLI update. Each lead checks marked notes and confirms
  results. The Stamm follows up on entries older than one hour.

- Journal v4 (see the `journal` skill, section 6) presents the morning bundle.
  Journal handles routing for new unclear intake items. The Stamm continues
  to clear legacy items in `inbox`. Replace the stored Journal v3 job.

- The reboot checklist records local coordination leads and queues the start for eligible Happy
  sessions. The Stamm relays the manual session-opening instructions to the owner. Section 2
  names the Happy agent id as the CUID2 `agent_me` returns (no `agt_` prefix).

- Mail to-dos (plan `mail-eingang-modell`, slice 4): section 7 gains **Mail to-dos** (campaign `mail`:
  look at them, nominate only where the owner must answer or decide, no draft or mail text until the
  owner asks, `work-session` section 0; close one daybook reports „laut Mail-Prüfung erledigt“ when no
  later mail, nothing else open and no agent's text as the only reply; move one of another topic, unclear
  to `journal`; only coordinations with a registered lead are targets; the owner's routing answer note is
  acted on whatever its age). Topic prompt v4 does this in step 2; the journal prompt (`journal` skill) becomes
  journal v3 with a step „Mail unklar“. Replace stored v3 topic and v2 journal jobs.

- Happy (owner 2026-12-17): section 2 says a Happy coordination runs as a task (or bot), never as a
  thread („Only a bot, a task, or another subtask can create a subtask“); one started in a thread tells
  the owner at once and proposes the move; the owner creates it with „neuer Task“ and names it then. The
  session id in Happy is the agent id from `agent_me`; no tool renames a Happy session. Section 8 gains
  the Happy way of the recurring check (for every prompt, journal included): a chain of
  `schedule_message` to itself on the same schedule, the pending link recorded as `next <slot> by <agent
  id>` in the fenced `coord-<topic>` heartbeat note before the message is planned, so a restart or a
  duplicate chain plans nothing while an own link is pending; a proposed session tracks its link in its
  conversation (own links: its own coordinator-check calls only); a stale firing does only chain
  maintenance (no `coordinator` heartbeat, no pacing); a failed heartbeat is retried once, then the chain
  goes on without it; the limits (no listing, owner-cancelled
  chains end silently) are stated. A session started in a thread registers nothing and waits for the
  task. Stamm prompt v9 and topic prompt v3: item to the checked stage, commit and
  next action before every ack (read first, guarded by that snapshot's `--expect-updated-at`, ack only
  after it succeeded); `work
  items --runs-ended` every check (stage the evidence shows, or moving again, or blocked with the
  verified blocker; note „Abgleich“; one acceptance request for the owner's checks); pool `claude-katharina` disabled by the owner, pacing for
  it ignored; Happy chain and „plan no next check“ instead of CronDelete. The journal prompt (`journal`
  skill) becomes journal v2 with the same Happy line. Step 0 of the Stamm prompt
  pointed at a step 8 that does not exist; it names step 7 now. Replace stored v8 Stamm, v2 topic and
  v1 journal jobs.

- [Journal] (owner 2026-12-17): `coordinator-start journal` starts the owner's daily session with the
  `journal` skill (its own check prompt journal v1, `27,57 * * * *`). The daily 0-5 points move from the
  Stamm to [Journal]: Stamm prompt v8 drops the daily selection step and, like the new topic prompt v2,
  reads the owner's answers that [Journal] notes („Antwort von Jochen (Journal, <date>) auf …“) on the
  items of its `Für Jochen:` lines and of the daily selections of the last 7 days, and marks each handled
  answer with a note „Antwort bearbeitet …“. The Stamm also sorts
  `inbox` to-dos to their topics. Replace stored v7 Stamm and v1 topic jobs.

- Session names (owner 2026-12-17): section 2 names the session at the start, the topic's name in
  square brackets without "Koordination" (`[Stamm]`, `[Büro-Haushalt]`, `[Auto]`, `[Podcast]`),
  in Claude Desktop with `mcp__ccd_session_mgmt__set_session_title` (loaded by ToolSearch), in
  Happy, Codex and Pi with a title tool where the client has one (Pi: `--name` at the start),
  otherwise at the start of the first status message. A topic without a name in the list takes
  its slug, capitalized, with umlauts restored.
- The topic table left the public skill (owner 2026-12-17: no client names in agent-stuff): the
  skill reads slug, title, session name and projects from the private, chezmoi-managed
  `~/.config/agent-stuff/topics.md` and from `work coord list`. Prompts unchanged.

- The Stamm has no subject topic (owner 2026-12-17): without a topic `coordinator-start` registers
  it under its own key `stamm` (title `Stamm`, no projects, heartbeat `coord-stamm`), no longer as
  `agenten`. `agenten` (Agenten & Steuerung) becomes a topic coordination of its own once enough
  work piles up; until then the Stamm covers it like every topic without a lead. Stamm prompt v7
  (`stamm@<version>`, `coord-stamm`; replace a stored v6 job). A fresh `coord-agenten` heartbeat of
  a session still on v6 counts as another Stamm before registering.

- `coordinator-start <topic>` (ops-meta `reviews/koordinationen-vorschlag-20261216.md`, section 10
  first; work-ledger `98a18ca`): every topic of the topic tree, in Claude Desktop or Happy on studio;
  without a topic the Stamm (`agenten`, `~/projects/matters`). Mandate and state come from the work
  app's register of coordinations; the session registers itself as lead of an unregistered topic or
  proposes a handover that only the owner confirms, keeps the version as its fence (412: replaced,
  stop) and sends `coord-<topic>` heartbeats with client, host, user and folder. Old transcripts may
  now be read for a concrete gap (only the passages needed, the result recorded), no longer never.
  Topic coordinators nominate candidates in their state (`Für Jochen:` lines); only the Stamm shows
  the owner 0-5 points a day and records them with `work daily record`. Stamm prompt v6 (also
  `coord-agenten`, coordinations, daily selection; replace a stored v5 job), new topic prompt v1
  (`17,47 * * * *`).

- Work-app prompt v5: `work heartbeat coordinator` now prints `pacing: <pool>: pool behind, N slots free`
  for pools that leave worker slots free (work-ledger, 2026-12-15); step 0 tells the coordinator to fill
  them from the mandate's next work. Replace a stored v4 job.
- The file-flow reference names `gpt-6.3-astra` at high for hard Codex work and records
  the legacy runner allowlist update needed before using that model after a rollback.
- A slice parked under the old round rule is re-dispatched with the current review rule in its
  brief (`cross-agent-review-cycle`, **Review Until Diminishing Returns**, owner 2026-12-10),
  no longer with "review until clean".
- Skill diet (2026-12-09): the work-app flow is the main text; the file-flow
  prompt (now v1.1: its main-account usage reading runs with
  `CLAUDE_CONFIG_DIR` unset, so a resumed session replaces a stored v1) and
  the runner reference moved to `file-flow.md` (read only after a
  rollback, window until about 2026-12-17). The work-app prompt is now v4:
  self-contained manual usage reporting for both Claude pools (`claude`,
  `claude-katharina`) and Codex. History in
  `docs/archive/rule-history/coordinator-start.md`.
- Nothing stays parked because of review rounds (owner 2026-12-09: "nie
  gefragt, nie geparkt"): the restart check re-dispatches slices an agent
  parked under the old round rule, with the review-until-clean rule in the
  brief, and never asks the owner whether to continue them. The work-app
  periodic check prompt is now v3: a clerk that ended blocked by a temporary
  blocker is restarted once the blocker clears instead of being left with a
  note.
- Cutover of plan coord-state-work-app: a v2 (work app) periodic check prompt and a
  work-app runner reference, valid once `~/.config/coordination/source` says `workapp`;
  the file-flow prompt v1 and reference stay, marked as valid until the cutover.
- Replace stale coordinator schedules on skill load, including unversioned
  prompts that could dispatch work already handled by repos-autosync.
